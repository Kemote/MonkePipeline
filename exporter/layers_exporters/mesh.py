from pxr import UsdGeom, UsdSkel, Sdf, Gf
from exporter.layers_exporters.common import (
    DEFORM_MODIFIER_TYPES,
    MAX_JOINT_INFLUENCES,
    scaled_matrix_to_gf,
)
from exporter.monke_logging import get_logger


logger = get_logger(__name__)

# Blender Subdivision Surface modifier settings -> UsdGeom.Mesh subdivision tokens.
# The boundary and UV tables follow the OpenSubdiv options Blender itself passes for each setting
SUBDIVISION_SCHEMES = {
    "CATMULL_CLARK": UsdGeom.Tokens.catmullClark,
    "SIMPLE": UsdGeom.Tokens.bilinear,
}
INTERPOLATE_BOUNDARY = {
    # "All" smooths boundaries and corners, "Keep Corners" keeps corners sharp
    "ALL": UsdGeom.Tokens.edgeOnly,
    "PRESERVE_CORNERS": UsdGeom.Tokens.edgeAndCorner,
}
FACE_VARYING_INTERPOLATION = {
    "NONE": UsdGeom.Tokens.all,
    "PRESERVE_CORNERS": UsdGeom.Tokens.cornersOnly,
    "PRESERVE_CORNERS_AND_JUNCTIONS": UsdGeom.Tokens.cornersPlus1,
    "PRESERVE_CORNERS_JUNCTIONS_AND_CONCAVE": UsdGeom.Tokens.cornersPlus2,
    "PRESERVE_BOUNDARIES": UsdGeom.Tokens.boundaries,
    "SMOOTH_ALL": UsdGeom.Tokens.none,
}


class MeshWriter:
    """
    writes one Blender mesh object as a UsdGeom.Mesh: faces, points, UVs, subdivision and skin weights.
    The mesh keeps its world matrix, the prims above it carry no transform.
    Purposes, materials and the skeleton binding are authored around the mesh, by the prototype
    and assembly layers
    """
    def __init__(self, mesh_scale=1.0):
        self.mesh_scale = mesh_scale

    def write(self, stage, prim_path, mesh_obj, skeleton_binding=None, with_uvs=True):
        """skeleton_binding: (skeleton path, bone names) from SkeletonBindingPlan, or None"""
        usd_mesh = UsdGeom.Mesh.Define(stage, prim_path)
        mesh_data = mesh_obj.data

        scale = self.mesh_scale
        points = [Gf.Vec3f(v.co.x * scale, v.co.y * scale, v.co.z * scale) for v in mesh_data.vertices]
        usd_mesh.CreateFaceVertexCountsAttr([len(p.vertices) for p in mesh_data.polygons])
        usd_mesh.CreateFaceVertexIndicesAttr([idx for p in mesh_data.polygons for idx in p.vertices])
        usd_mesh.CreatePointsAttr(points)
        # renderers and bounding box queries read the extent instead of walking every point
        usd_mesh.CreateExtentAttr(UsdGeom.PointBased.ComputeExtent(points))
        usd_mesh.AddTransformOp().Set(scaled_matrix_to_gf(mesh_obj.matrix_world, scale))

        if with_uvs and mesh_data.uv_layers.active:
            uv_attr = UsdGeom.PrimvarsAPI(usd_mesh).CreatePrimvar(
                "st", Sdf.ValueTypeNames.TexCoord2fArray, UsdGeom.Tokens.faceVarying
            )
            uv_attr.Set([Gf.Vec2f(uv.uv.x, uv.uv.y) for uv in mesh_data.uv_layers.active.data])

        self._write_subdivision(usd_mesh, mesh_obj)

        if skeleton_binding:
            self._write_skin_weights(usd_mesh, mesh_obj, skeleton_binding)
        return usd_mesh

    @staticmethod
    def _write_subdivision(usd_mesh, mesh_obj):
        """
        subdivisionScheme falls back to catmullClark, so a mesh without a Subdivision Surface modifier
        has to say "none", or renderers that refine meshes round off hard-surface parts. The modifier
        isn't applied (points come from mesh_obj.data): the receiving app subdivides the cage
        """
        subsurf = MeshWriter._subsurf_modifier(mesh_obj)
        if subsurf is None:
            usd_mesh.CreateSubdivisionSchemeAttr().Set(UsdGeom.Tokens.none)
            return
        usd_mesh.CreateSubdivisionSchemeAttr().Set(SUBDIVISION_SCHEMES[subsurf.subdivision_type])
        usd_mesh.CreateInterpolateBoundaryAttr().Set(INTERPOLATE_BOUNDARY[subsurf.boundary_smooth])
        usd_mesh.CreateFaceVaryingLinearInterpolationAttr().Set(FACE_VARYING_INTERPOLATION[subsurf.uv_smooth])

    @staticmethod
    def _subsurf_modifier(mesh_obj):
        """
        the last render-enabled Subdivision Surface modifier, or None. Deform modifiers after it are
        fine, USD skinning moves the cage before it's subdivided. Other modifiers aren't exported
        """
        enabled = [modifier for modifier in mesh_obj.modifiers if modifier.show_render]
        skipped = [modifier.type for modifier in enabled if modifier.type not in DEFORM_MODIFIER_TYPES | {"SUBSURF"}]
        if skipped:
            logger.warning(f"Mesh '{mesh_obj.name}': {', '.join(skipped)} modifiers aren't applied, it's exported without them")
        return next((modifier for modifier in reversed(enabled) if modifier.type == "SUBSURF"), None)

    def _write_skin_weights(self, usd_mesh, mesh_obj, skeleton_binding):
        """
        joint influences and the bind transform. The skel:skeleton relationship isn't authored here:
        inside a prototype it could only target prims of the prototype, so the assembly authors it
        """
        _, bone_names = skeleton_binding
        bone_index = {name: index for index, name in enumerate(bone_names)}

        binding_api = UsdSkel.BindingAPI.Apply(usd_mesh.GetPrim())
        indices, weights = self._per_vertex_weights(mesh_obj, bone_index)
        binding_api.CreateJointIndicesPrimvar(constant=False, elementSize=MAX_JOINT_INFLUENCES).Set(indices)
        binding_api.CreateJointWeightsPrimvar(constant=False, elementSize=MAX_JOINT_INFLUENCES).Set(weights)
        binding_api.CreateGeomBindTransformAttr().Set(scaled_matrix_to_gf(mesh_obj.matrix_world, self.mesh_scale))

    @staticmethod
    def _per_vertex_weights(mesh_obj, bone_index):
        indices = []
        weights = []
        for vertex in mesh_obj.data.vertices:
            influences = sorted(
                (
                    (bone_index[mesh_obj.vertex_groups[group.group].name], group.weight)
                    for group in vertex.groups
                    if mesh_obj.vertex_groups[group.group].name in bone_index
                ),
                key=lambda pair: pair[1],
                reverse=True,
            )[:MAX_JOINT_INFLUENCES]

            total_weight = sum(weight for _, weight in influences) or 1.0
            pad = MAX_JOINT_INFLUENCES - len(influences)

            indices.extend([index for index, _ in influences] + [0] * pad)
            weights.extend([weight / total_weight for _, weight in influences] + [0.0] * pad)

        return indices, weights
