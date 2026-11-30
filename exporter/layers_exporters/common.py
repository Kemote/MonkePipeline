import os

from pxr import Gf, Kind, Sdf, UsdGeom
from exporter.collectors.collector_assets import VARIANT_SEPARATOR


FPS = 30
DEFORM_MODIFIER_TYPES = {"ARMATURE", "CLOTH", "SOFT_BODY", "SURFACE_DEFORM"}
MAX_JOINT_INFLUENCES = 4
LOD_VARIANT_SET = "lod"
COLLISIONS_COLLECTION_PREFIX = "collisions"
PROXY_POST_FIX = "_&&_proxy"
SKEL_ROOT_NAME = "SkelRoot"
WORLD_ROOT_PATH = "/World"
# root of the prototype classes in the render, proxy and collision layers. A class isn't traversed
# or drawn, so a prototype only shows up where the assembly instances it
PROTOTYPES_ROOT = "/Prototypes"


def sanitize_name(name):
    sanitized = "".join(char if char.isalnum() or char == "_" else "_" for char in name)
    if sanitized[:1].isdigit():
        sanitized = f"_{sanitized}"
    return sanitized


def set_stage_metrics(stage, meter_per_unit, up_axis):
    """
    every output file gets both values: USD only reads them from the root layer and never
    rescales or rotates data that comes from a layer with different values, so a file
    without them is read with the fallbacks (Y up, centimetres) when it's opened on its own
    """
    UsdGeom.SetStageMetersPerUnit(stage, meter_per_unit)
    UsdGeom.SetStageUpAxis(stage, up_axis)


def set_stage_fps(stage):
    stage.SetFramesPerSecond(FPS)
    stage.SetTimeCodesPerSecond(FPS)


def set_user_metadata(stage):
    root_layer = stage.GetRootLayer()
    layer_data = root_layer.customLayerData
    layer_data["userName"] = os.environ.get("MONKENAME", "unknown")
    root_layer.customLayerData = layer_data


def relative_asset_path(path, from_dir):
    """path relative to from_dir, starting with './' or '../' so USD resolves it next to the layer"""
    rel_path = os.path.relpath(path, from_dir).replace(os.sep, "/")
    return rel_path if rel_path.startswith(".") else f"./{rel_path}"


def define_world_groups(stage, collection_path):
    """
    defines /World/<collection path> as group Xforms and returns the last path.
    Instanced assets are components, and a component can't contain models,
    so every prim above them is a group to keep the model hierarchy valid
    """
    group_path = Sdf.Path(WORLD_ROOT_PATH)
    for part in filter(None, collection_path.split("/")):
        group_path = group_path.AppendChild(sanitize_name(part))
        if not stage.GetPrimAtPath(group_path):
            UsdGeom.Xform.Define(stage, group_path).GetPrim().SetKind(Kind.Tokens.group)
    return group_path


def unique_child_path(stage, parent_path, name):
    path = parent_path.AppendChild(name)
    index = 1
    while stage.GetPrimAtPath(path):
        path = parent_path.AppendChild(f"{name}_{index:03d}")
        index += 1
    return path


def split_variant(name):
    """splits "set{VARIANT_SEPARATOR}variant" into (set_name, variant_name); (None, name) otherwise"""
    parts = name.split(VARIANT_SEPARATOR)
    if len(parts) > 1:
        return parts[0], parts[-1]
    return None, name


def is_lod_set(variant_set_name):
    return variant_set_name.lower() == LOD_VARIANT_SET


def is_collisions_collection_name(name):
    return name.lower().startswith(COLLISIONS_COLLECTION_PREFIX)


def skel_root_path(asset_name):
    return f"/{sanitize_name(asset_name)}/{SKEL_ROOT_NAME}"


def asset_root_path(asset_name, has_skeleton=False):
    if has_skeleton:
        root = skel_root_path(asset_name)
    else:
        root = f"/{sanitize_name(asset_name)}"
    return root


def geom_scope_path(asset_name, has_skeleton=False):
    return f"{asset_root_path(asset_name, has_skeleton)}/Geom"


def looks_scope_path(asset_name, has_skeleton=False):
    return f"{asset_root_path(asset_name, has_skeleton)}/Looks"


def proxy_looks_scope_path(asset_name, has_skeleton=False):
    return f"{asset_root_path(asset_name, has_skeleton)}/ProxyLooks"


def physics_materials_scope_path(asset_name):
    return f"/{sanitize_name(asset_name)}/PhysicsMaterials"


def armature_scope_path(asset_name, has_skeleton=False):
    return f"{asset_root_path(asset_name, has_skeleton)}/Rig"


def joints_scope_path(asset_name):
    return f"/{sanitize_name(asset_name)}/Joints"


def prototype_path(role_scope, prototype_name):
    """/Prototypes/<Render|Proxy|Collision>/<prototype name>"""
    return Sdf.Path(PROTOTYPES_ROOT).AppendChild(role_scope).AppendChild(prototype_name)


def define_prototype_classes(stage, role_scope):
    """
    authors /Prototypes/<role scope> as classes. Any layer that writes under them does this first:
    defining a prim below an over-only ancestor would author that ancestor as def, and a def'd
    /Prototypes would draw every prototype at the asset's origin
    """
    stage.CreateClassPrim(PROTOTYPES_ROOT)
    stage.CreateClassPrim(Sdf.Path(PROTOTYPES_ROOT).AppendChild(role_scope))


def base_material_name(material_name):
    return material_name.split(VARIANT_SEPARATOR)[0]


def material_prim_name(material_name):
    set_name, variant_name = split_variant(material_name)
    if set_name is None:
        return sanitize_name(material_name)
    return f"{sanitize_name(set_name)}_{sanitize_name(variant_name)}"


def matrix_to_gf(matrix_world):
    transposed = matrix_world.transposed()
    return Gf.Matrix4d(*[component for row in transposed for component in row])


def scaled_matrix_to_gf(matrix_world, scale):
    """
    matrix_to_gf, but with the translation scaled - the linear (rotation/scale) part is left
    untouched so applying `scale` here matches scaling point positions directly in local space
    """
    matrix = matrix_to_gf(matrix_world)
    matrix.SetTranslateOnly(matrix.ExtractTranslation() * scale)
    return matrix


def bone_ancestors(bone):
    ancestors = []
    current = bone.parent
    while current is not None:
        ancestors.append(current)
        current = current.parent
    return ancestors


def find_principled_bsdf(material):
    if not material.use_nodes or not material.node_tree:
        return None
    for node in material.node_tree.nodes:
        if node.type == "BSDF_PRINCIPLED":
            return node
    return None


def first_socket(bsdf, names):
    """the first input socket found by name, Blender renamed some between versions"""
    for name in names:
        socket = bsdf.inputs.get(name)
        if socket is not None:
            return socket
    return None


def used_materials(mesh_obj):
    """[(slot index, material)] for the material slots that at least one face uses"""
    used_indices = sorted({polygon.material_index for polygon in mesh_obj.data.polygons})
    materials = []
    for index in used_indices:
        if index < len(mesh_obj.material_slots) and mesh_obj.material_slots[index].material:
            materials.append((index, mesh_obj.material_slots[index].material))
    return materials


def find_armature_modifier(mesh_obj, armature_objects):
    for modifier in mesh_obj.modifiers:
        if modifier.type == "ARMATURE" and modifier.object in armature_objects:
            return modifier
    return None
