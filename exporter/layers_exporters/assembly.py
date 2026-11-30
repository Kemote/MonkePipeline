import os

from pxr import Sdf, Usd, UsdGeom, UsdSkel
from exporter.layers_exporters.common import (
    relative_asset_path,
    sanitize_name,
    set_stage_metrics,
    skel_root_path,
)
from exporter.layers_exporters.geometry_plan import COLLISION, PROXY, RENDER, GeometryPlan
from exporter.layers_exporters.prototypes import role_prototype_path
from exporter.monke_logging import get_logger


logger = get_logger(__name__)
INSTANCE_NAMES = {RENDER: "RenderGeo", PROXY: "ProxyGeo", COLLISION: "CollisionGeo"}


class AssemblyLayerExporter:
    """
    writes the geom layer: the asset's prim hierarchy, an Xform per collection, and in each mesh group
    an instance prim per role:
    - RenderGeo: a payload to the render prototype, so the heavy meshes can stay unloaded while the rest
      of the asset (proxies, collisions, physics) is loaded
    - ProxyGeo: referenced from the proxy layer, purpose proxy
    - CollisionGeo: referenced from the collision layer, purpose guide
    The proxy and collision layers are sublayers of this one, so they're in the asset's layer stack and
    the physics layer can author collision APIs on their prototypes.
    The instances are instanceable, so every placement of the asset shares the prototypes' meshes.
    Skinned assets are the exception: each placement deforms its own meshes.
    Variant sets are authored on the asset root, so the world selects them where it places the asset
    """
    def __init__(self, plan: GeometryPlan, prototype_layers, material_sets, meter_per_unit, up_axis=UsdGeom.Tokens.z, skeleton_plan=None):
        """
        prototype_layers: {role: path of its written prototype layer}
        material_sets: {role: {prototype name: material variant set names on that prototype}}
        """
        self.plan = plan
        self.prototype_layers = prototype_layers
        self.material_sets = material_sets
        self.meter_per_unit = meter_per_unit
        self.up_axis = up_axis
        self.skeleton_plan = skeleton_plan
        self.instanceable = not plan.has_skeleton
        # the render layer's path relative to the assembly, set by export()
        self.render_layer_path = None
        # material variant set name -> instance prims whose prototype has that set
        self._forwarded_sets = {}

    def export(self, output_path):
        # payloads stay unloaded while authoring, there's no need to read the render meshes back
        stage = Usd.Stage.CreateNew(output_path, load=Usd.Stage.LoadNone)
        set_stage_metrics(stage, self.meter_per_unit, self.up_axis)
        output_dir = os.path.dirname(output_path)
        if RENDER in self.prototype_layers:
            self.render_layer_path = relative_asset_path(self.prototype_layers[RENDER], output_dir)
        # set before the instances are authored, so their internal references resolve while authoring
        stage.GetRootLayer().subLayerPaths = [
            relative_asset_path(self.prototype_layers[role], output_dir)
            for role in (PROXY, COLLISION) if role in self.prototype_layers
        ]

        asset_name = self.plan.asset_item.name
        asset_prim = UsdGeom.Xform.Define(stage, f"/{sanitize_name(asset_name)}").GetPrim()
        stage.SetDefaultPrim(asset_prim)
        if self.plan.has_skeleton:
            UsdSkel.Root.Define(stage, skel_root_path(asset_name))
        UsdGeom.Scope.Define(stage, self.plan.geom_path)

        self._author_node(stage, asset_prim, self.plan.root)
        self._forward_material_variants(stage, asset_prim)
        return stage

    def _author_node(self, stage, asset_prim, plan_node):
        for group in plan_node.groups.values():
            self._author_group(stage, group)

        for set_name, variants in plan_node.variant_sets.items():
            # nested variant sets are authored inside the outer variant, on the same asset root
            variant_set = asset_prim.GetVariantSets().AddVariantSet(set_name)
            for variant_name, child in variants.items():
                variant_set.AddVariant(variant_name)
                variant_set.SetVariantSelection(variant_name)
                with variant_set.GetVariantEditContext():
                    self._author_node(stage, asset_prim, child)
            variant_set.SetVariantSelection(next(iter(variants)))

    def _author_group(self, stage, group):
        self._define_xforms(stage, group.prim_path)
        instances = {}
        for role in group.roles:
            instance_path = group.prim_path.AppendChild(INSTANCE_NAMES[role])
            instance = UsdGeom.Xform.Define(stage, instance_path)
            prim = instance.GetPrim()
            prim.SetInstanceable(self.instanceable)
            source = role_prototype_path(role, group.prototype_name)
            if role == RENDER:
                prim.GetPayloads().AddPayload(self.render_layer_path, source)
            else:
                prim.GetReferences().AddInternalReference(source)
            instances[role] = instance

            self._bind_skeleton(stage, instance_path, role, group)
            for set_name in self.material_sets.get(role, {}).get(group.prototype_name, ()):
                self._forwarded_sets.setdefault(set_name, set()).add(instance_path)
        self._set_purposes(instances)

    @staticmethod
    def _set_purposes(instances):
        """
        a render mesh is only hidden in proxy views when it has a proxy: without one, its group keeps
        the default purpose and draws in every view. proxyPrim tells renderers which prim stands in for it
        """
        render, proxy, collision = (instances.get(role) for role in (RENDER, PROXY, COLLISION))
        if proxy:
            proxy.CreatePurposeAttr(UsdGeom.Tokens.proxy)
            if render:
                render.CreatePurposeAttr(UsdGeom.Tokens.render)
                render.CreateProxyPrimRel().SetTargets([proxy.GetPath()])
        if collision:
            collision.CreatePurposeAttr(UsdGeom.Tokens.guide)

    def _define_xforms(self, stage, group_path):
        """collection prims are Xforms: a rigid body has to be Xformable, and PhysX writes its pose there"""
        for prefix in group_path.GetPrefixes():
            if prefix.HasPrefix(self.plan.geom_path) and prefix != self.plan.geom_path:
                UsdGeom.Xform.Define(stage, prefix)

    def _bind_skeleton(self, stage, instance_path, role, group):
        """
        skel:skeleton targets the skeleton outside the prototype, so it's authored here as an over on
        each skinned mesh. That works because skinned assets aren't instanced
        """
        if self.skeleton_plan is None or role == COLLISION:
            return
        for outliner_path, mesh_name in group.meshes[role].items():
            binding = self.skeleton_plan.mesh_bindings.get(outliner_path)
            if binding is None:
                continue
            skeleton_path, _ = binding
            mesh_over = stage.OverridePrim(instance_path.AppendChild(mesh_name))
            UsdSkel.BindingAPI.Apply(mesh_over).CreateSkeletonRel().SetTargets([Sdf.Path(skeleton_path)])

    def _forward_material_variants(self, stage, asset_prim):
        """
        each prototype carries its own material variant set, so the asset gets one with the same name
        whose variants set the selection on every instance prim that has it
        """
        material_variants = self.plan.asset_item.material_variants
        for set_name, instance_paths in self._forwarded_sets.items():
            variants = material_variants[set_name]
            variant_set = asset_prim.GetVariantSets().AddVariantSet(set_name)
            for variant_name in variants:
                variant_set.AddVariant(variant_name)
                variant_set.SetVariantSelection(variant_name)
                with variant_set.GetVariantEditContext():
                    for instance_path in sorted(instance_paths):
                        stage.OverridePrim(instance_path).GetVariantSets().SetSelection(set_name, variant_name)
            variant_set.SetVariantSelection(next(iter(variants)))
