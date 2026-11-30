from pxr import Sdf, Usd, UsdGeom, UsdShade
from exporter.layers_exporters.common import (
    base_material_name,
    material_prim_name,
    sanitize_name,
    used_materials,
)
from exporter.monke_logging import get_logger


logger = get_logger(__name__)
LOOKS_SCOPE_NAME = "Looks"


class PrototypeMaterialBinder:
    """
    binds the meshes of a prototype to the asset's materials.
    A binding inside a referenced prototype can only target prims inside it, USD drops targets outside
    the referenced prim. So every prototype gets a Looks scope with a stub per material, and the stub
    inherits the asset's material (library_path/<material>). The inherit is resolved in the asset's
    layer stack, so the stubs follow the newest look layer even though the prototype layer was written
    with the geometry.
    Material variants (<base>_VAR_<variant>) become variant sets on the prototype root, the assembly
    forwards the asset's selection to them.
    """
    def __init__(self, asset_item, library_path):
        self.asset_item = asset_item
        self.library_path = Sdf.Path(library_path)
        # material prim name -> stub path in the prototype being bound
        self._stubs = {}

    def bind(self, stage, prototype_path, meshes):
        """
        meshes: [(mesh prim path, Blender object)] inside prototype_path.
        Returns the names of the material variant sets authored on the prototype
        """
        self._stubs = {}
        # base material name -> prim paths (meshes or face subsets) bound through its variant set
        variant_bindings = {}
        for mesh_path, mesh_obj in meshes:
            materials = used_materials(mesh_obj)
            if not materials:
                continue
            mesh_prim = stage.GetPrimAtPath(mesh_path)
            binding_api = UsdShade.MaterialBindingAPI.Apply(mesh_prim)
            if len(materials) == 1:
                _, material = materials[0]
                self._add_binding(stage, prototype_path, mesh_prim, material, variant_bindings)
            else:
                self._bind_subsets(stage, prototype_path, binding_api, mesh_obj, materials, variant_bindings)

        return self._author_variant_bindings(stage, prototype_path, variant_bindings)

    def _bind_subsets(self, stage, prototype_path, binding_api, mesh_obj, materials, variant_bindings):
        for material_index, material in materials:
            face_indices = [
                i for i, polygon in enumerate(mesh_obj.data.polygons)
                if polygon.material_index == material_index
            ]
            if not face_indices:
                continue

            # the subset is named after the base material
            subset = binding_api.CreateMaterialBindSubset(
                sanitize_name(base_material_name(material.name)), face_indices, elementType="face"
            )
            UsdShade.MaterialBindingAPI.Apply(subset.GetPrim())
            self._add_binding(stage, prototype_path, subset.GetPrim(), material, variant_bindings)

        binding_api.SetMaterialBindSubsetsFamilyType(UsdGeom.Tokens.partition)

    def _add_binding(self, stage, prototype_path, prim, material, variant_bindings):
        base_name = base_material_name(material.name)
        if base_name != material.name:
            variant_bindings.setdefault(base_name, []).append(prim.GetPath())
        else:
            self._bind(stage, prototype_path, prim, material)

    def _author_variant_bindings(self, stage, prototype_path, variant_bindings):
        prototype_prim = stage.GetPrimAtPath(prototype_path)
        authored = []
        for base_name, prim_paths in variant_bindings.items():
            variants = self.asset_item.material_variants.get(base_name)
            if not variants:
                continue

            variant_set = prototype_prim.GetVariantSets().AddVariantSet(base_name)
            for variant_name, material in variants.items():
                variant_set.AddVariant(variant_name)
                variant_set.SetVariantSelection(variant_name)
                with variant_set.GetVariantEditContext():
                    for prim_path in prim_paths:
                        self._bind(stage, prototype_path, stage.GetPrimAtPath(prim_path), material)

            variant_set.SetVariantSelection(next(iter(variants)))
            authored.append(base_name)
        return authored

    def _bind(self, stage, prototype_path, prim, material):
        stub_path = self._stub(stage, prototype_path, material)
        prim.CreateRelationship("material:binding", custom=False).SetTargets([stub_path])

    def _stub(self, stage, prototype_path, material):
        """the prototype's stand-in for the asset's material, defined once per prototype"""
        name = material_prim_name(material.name)
        stub_path = prototype_path.AppendChild(LOOKS_SCOPE_NAME).AppendChild(name)
        if name not in self._stubs:
            # stubs are defined outside any variant: a stub authored inside a variant edit context would
            # only exist while that variant is selected
            with Usd.EditContext(stage, Usd.EditTarget(stage.GetRootLayer())):
                UsdGeom.Scope.Define(stage, stub_path.GetParentPath())
                stub = UsdShade.Material.Define(stage, stub_path)
                stub.GetPrim().GetInherits().AddInherit(self.library_path.AppendChild(name))
            self._stubs[name] = stub_path
        return stub_path
