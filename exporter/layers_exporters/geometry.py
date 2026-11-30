import os

from pxr import UsdGeom
from exporter.layers_exporters.armature import SkeletonBindingPlan
from exporter.layers_exporters.assembly import AssemblyLayerExporter
from exporter.layers_exporters.common import set_stage_fps
from exporter.layers_exporters.geometry_plan import COLLISION, ROLES, GeometryPlan
from exporter.layers_exporters.prototypes import PrototypeLayerExporter, role_prototype_path
from exporter.monke_logging import get_logger


logger = get_logger(__name__)
GEOM_STEP = "geom"


class GeometryExporter:
    """
    the geom step of an asset: a prototype layer per role (render, proxy, collision) and the assembly
    layer that instances them. The prototype layers are written first, so the assembly's payloads and
    sublayers point at files that exist. Collision meshes of rigid bodies are handed to the physics
    exporter, which authors their collision APIs on the prototypes
    """
    def __init__(self, layer_paths, meter_per_unit, mesh_scale=1.0, up_axis=UsdGeom.Tokens.z, physics_exporter=None):
        """layer_paths: {"geom": assembly path, role: prototype layer path}, the new versions to write"""
        self.layer_paths = layer_paths
        self.meter_per_unit = meter_per_unit
        self.mesh_scale = mesh_scale
        self.up_axis = up_axis
        self.physics_exporter = physics_exporter
        # the written stages, kept open so the layers aren't read back from disk later in the export
        self.stages = []

    def export(self, asset_item):
        """writes the layers and returns the assembly path, or None when nothing was written"""
        plan = GeometryPlan(asset_item)
        skeleton_plan = SkeletonBindingPlan(asset_item) if plan.has_skeleton else None

        prototype_layers, material_sets = {}, {}
        for role in ROLES:
            layer_exporter = PrototypeLayerExporter(
                role, plan, self.meter_per_unit, self.mesh_scale, self.up_axis, skeleton_plan
            )
            output_path = self.layer_paths[role]
            os.makedirs(os.path.dirname(output_path), exist_ok=True)
            stage = layer_exporter.export(output_path)
            if stage is None:
                continue
            self._save(stage)
            prototype_layers[role] = output_path
            material_sets[role] = layer_exporter.material_sets
            logger.info(f"Exported {role} prototypes of {asset_item.name} to {output_path}")

        if not prototype_layers:
            return None

        assembly_path = self.layer_paths[GEOM_STEP]
        assembly = AssemblyLayerExporter(
            plan, prototype_layers, material_sets, self.meter_per_unit, self.up_axis, skeleton_plan
        ).export(assembly_path)
        self._save(assembly)
        self._add_colliders(plan)
        return assembly_path

    def _save(self, stage):
        set_stage_fps(stage)
        stage.GetRootLayer().Save()
        self.stages.append(stage)

    def _add_colliders(self, plan):
        if self.physics_exporter is None:
            return
        for _, group in plan.groups():
            for outliner_path, mesh_name in group.meshes[COLLISION].items():
                mesh_obj = plan.asset_item.mesh_objects[outliner_path]
                if not mesh_obj.rigid_body:
                    continue
                collider_path = role_prototype_path(COLLISION, group.prototype_name).AppendChild(mesh_name)
                self.physics_exporter.add_collider(mesh_obj, collider_path, group.body_path)
