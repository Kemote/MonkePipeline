from pxr import Usd, UsdGeom
from exporter.layers_exporters.common import (
    define_prototype_classes,
    looks_scope_path,
    prototype_path,
    proxy_looks_scope_path,
    set_stage_metrics,
)
from exporter.layers_exporters.geometry_plan import COLLISION, PROXY, RENDER, GeometryPlan
from exporter.layers_exporters.material_binding import PrototypeMaterialBinder
from exporter.layers_exporters.mesh import MeshWriter
from exporter.monke_logging import get_logger


logger = get_logger(__name__)
ROLE_SCOPES = {RENDER: "Render", PROXY: "Proxy", COLLISION: "Collision"}


def role_prototype_path(role, prototype_name):
    return prototype_path(ROLE_SCOPES[role], prototype_name)


class PrototypeLayerExporter:
    """
    writes the prototypes of one role into a layer of their own: for each mesh group, an Xform at
    /Prototypes/<Role>/<prototype name> holding the group's meshes of that role.
    /Prototypes and /Prototypes/<Role> are classes, so the layer draws nothing when it's opened on its
    own, the meshes only show up where the assembly instances them.
    Render prototypes are bound to the asset's materials and proxy prototypes to the plain proxy
    materials. Collision prototypes are geometry only, without UVs: the physics layer adds their
    collision APIs
    """
    def __init__(self, role, plan: GeometryPlan, meter_per_unit, mesh_scale=1.0, up_axis=UsdGeom.Tokens.z, skeleton_plan=None):
        self.role = role
        self.plan = plan
        self.meter_per_unit = meter_per_unit
        self.up_axis = up_axis
        self.skeleton_plan = skeleton_plan
        self.mesh_writer = MeshWriter(mesh_scale)
        # prototype name -> material variant set names authored on that prototype
        self.material_sets = {}

    def export(self, output_path):
        """returns the stage, or None when the asset has no meshes of this role"""
        if not self.plan.has_role(self.role):
            return None
        logger.debug(f"Exporting {self.role} prototypes...")
        stage = Usd.Stage.CreateNew(output_path)
        set_stage_metrics(stage, self.meter_per_unit, self.up_axis)
        define_prototype_classes(stage, ROLE_SCOPES[self.role])
        binder = self._material_binder()

        for _, group in self.plan.groups():
            mesh_names = group.meshes[self.role]
            if not mesh_names:
                continue
            proto_path = role_prototype_path(self.role, group.prototype_name)
            UsdGeom.Xform.Define(stage, proto_path)
            meshes = []
            for outliner_path, mesh_name in mesh_names.items():
                mesh_obj = self.plan.asset_item.mesh_objects[outliner_path]
                mesh_path = proto_path.AppendChild(mesh_name)
                self.mesh_writer.write(
                    stage, mesh_path, mesh_obj, self._skeleton_binding(outliner_path), with_uvs=self.role != COLLISION
                )
                meshes.append((mesh_path, mesh_obj))
            if binder:
                self.material_sets[group.prototype_name] = binder.bind(stage, proto_path, meshes)
        return stage

    def _material_binder(self):
        asset_item = self.plan.asset_item
        if self.role == RENDER:
            return PrototypeMaterialBinder(asset_item, looks_scope_path(asset_item.name, self.plan.has_skeleton))
        if self.role == PROXY:
            return PrototypeMaterialBinder(asset_item, proxy_looks_scope_path(asset_item.name, self.plan.has_skeleton))
        return None

    def _skeleton_binding(self, outliner_path):
        # collision meshes aren't skinned: physics engines don't deform colliders
        if self.skeleton_plan is None or self.role == COLLISION:
            return None
        return self.skeleton_plan.mesh_bindings.get(outliner_path)
