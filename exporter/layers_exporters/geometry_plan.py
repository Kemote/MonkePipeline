from pxr import Sdf
from exporter.collectors import collector_assets
from exporter.layers_exporters.common import (
    PROXY_POST_FIX,
    geom_scope_path,
    is_collisions_collection_name,
    is_lod_set,
    sanitize_name,
    split_variant,
)
from exporter.monke_logging import get_logger


logger = get_logger(__name__)

RENDER = "render"
PROXY = "proxy"
COLLISION = "collision"
ROLES = (RENDER, PROXY, COLLISION)
# the lod set's variants are roles, not variants
LOD_ROLES = {"render": RENDER, "proxy": PROXY}


class MeshGroup:
    """
    the meshes of one Blender collection, by role. The assembly gets an Xform at prim_path with an
    instance prim for each role, and each role's meshes become one prototype called prototype_name.
    meshes: {role: {outliner path: mesh prim name in the prototype}}
    body_path: the rigid body prim the group's collision meshes belong to
    """
    def __init__(self, prim_path, prototype_name):
        self.prim_path = prim_path
        self.prototype_name = prototype_name
        self.meshes = {role: {} for role in ROLES}
        self.body_path = None

    @property
    def roles(self):
        return [role for role in ROLES if self.meshes[role]]

    def add(self, role, outliner_path, name):
        """names stay unique in the prototype, two Blender names can sanitize to the same prim name"""
        taken = set(self.meshes[role].values())
        unique, index = name, 1
        while unique in taken:
            unique = f"{name}_{index}"
            index += 1
        self.meshes[role][outliner_path] = unique


class PlanNode:
    """
    one variant level, like collector_assets.VariantNode.
    groups: {assembly prim path: MeshGroup}, variant_sets: {set name: {variant name: PlanNode}}
    """
    def __init__(self):
        self.groups = {}
        self.variant_sets = {}


class GeometryPlan:
    """
    sorts an asset's meshes into mesh groups and roles, following the scene conventions:
    - collision: the mesh, or one of its collections, is named "collisions*"
    - proxy: a generated proxy, or a mesh in "lod_VAR_proxy"
    - render: every other mesh
    A rigid body mesh outside "collisions*" collections is both render and collision geometry, and it
    gets a group of its own. Its rigid body can't go on the mesh, which sits inside an instanced
    prototype, so it goes on the group prim, which holds both copies.
    The lod set isn't a variant set: its render and proxy variants become roles of the same groups.
    """
    def __init__(self, asset_item: collector_assets.CollectedAssetItem):
        self.asset_item = asset_item
        self.has_skeleton = bool(asset_item.armature_objects)
        self.geom_path = Sdf.Path(geom_scope_path(asset_item.name, self.has_skeleton))
        self.root = PlanNode()
        self._prototype_names = set()
        self._generated_proxies = set(asset_item.proxy_paths.values())
        self._add_node(asset_item.variant_root, self.root, (), None)

    def groups(self, node=None, variant_path=()):
        """yields (variant path, MeshGroup) for every group; a variant path is ((set, variant), ...)"""
        node = node or self.root
        for group in node.groups.values():
            yield variant_path, group
        for set_name, variants in node.variant_sets.items():
            for variant_name, child in variants.items():
                yield from self.groups(child, variant_path + ((set_name, variant_name),))

    def has_role(self, role):
        return any(group.meshes[role] for _, group in self.groups())

    @staticmethod
    def mesh_name(outliner_path):
        """the mesh's prim name inside its prototype, without the lod proxy suffix"""
        return sanitize_name(outliner_path.rsplit("/", 1)[-1].replace(PROXY_POST_FIX, ""))

    def _add_node(self, variant_node, plan_node, variant_path, lod_role):
        for outliner_path in variant_node.outliner_paths:
            self._add_mesh(outliner_path, plan_node, variant_path, lod_role)

        for set_name, variants in variant_node.variant_sets.items():
            for variant_name, child in variants.items():
                if is_lod_set(set_name):
                    self._add_node(child, plan_node, variant_path, self._lod_role(variant_name))
                    continue
                child_plan = plan_node.variant_sets.setdefault(set_name, {}).setdefault(variant_name, PlanNode())
                self._add_node(child, child_plan, variant_path + ((set_name, variant_name),), lod_role)

    def _add_mesh(self, outliner_path, plan_node, variant_path, lod_role):
        mesh_obj = self.asset_item.mesh_objects[outliner_path]
        collections = self._collection_names(outliner_path)
        mesh_name = self.mesh_name(outliner_path)
        group_parts = [sanitize_name(name) for name in collections]

        collision_index = next((i for i, name in enumerate(collections) if is_collisions_collection_name(name)), None)
        if collision_index is not None or is_collisions_collection_name(mesh_name):
            # the body is the link above the "collisions*" collection, e.g. base_link/collisions/base_link_collisions,
            # so the link's visuals move with it. A mesh named "collisions*" belongs to its own collection
            body_parts = group_parts[:collision_index] if collision_index is not None else group_parts
            if mesh_obj.rigid_body and not body_parts:
                logger.warning(
                    f"Collision mesh '{mesh_obj.name}' has no link collection above it, so its rigid body "
                    "only moves the collision mesh"
                )
                group_parts = body_parts = group_parts + [mesh_name]
            group = self._group(plan_node, group_parts, variant_path)
            group.add(COLLISION, outliner_path, mesh_name)
            group.body_path = self._prim_path(body_parts)
            return

        is_generated_proxy = outliner_path in self._generated_proxies or mesh_obj.get(collector_assets.GENERATED_PROXY_PROPERTY)
        if lod_role == PROXY or is_generated_proxy:
            self._group(plan_node, group_parts, variant_path).add(PROXY, outliner_path, mesh_name)
            return

        if mesh_obj.rigid_body:
            group = self._group(plan_node, group_parts + [mesh_name], variant_path)
            group.add(RENDER, outliner_path, mesh_name)
            group.add(COLLISION, outliner_path, mesh_name)
            group.body_path = group.prim_path
            return

        self._group(plan_node, group_parts, variant_path).add(RENDER, outliner_path, mesh_name)

    def _collection_names(self, outliner_path):
        """the mesh's collections below the asset, without variant collections and lod proxy suffixes"""
        relative = outliner_path[len(self.asset_item.path):].strip("/").split("/")[:-1]
        names = []
        for part in relative:
            part = part.replace(PROXY_POST_FIX, "")
            set_name, _ = split_variant(part)
            if set_name is None:
                names.append(part)
        return names

    def _group(self, plan_node, parts, variant_path):
        prim_path = self._prim_path(parts)
        group = plan_node.groups.get(prim_path)
        if group is None:
            group = plan_node.groups[prim_path] = MeshGroup(prim_path, self._prototype_name(parts, variant_path))
        return group

    def _prim_path(self, parts):
        path = self.geom_path
        for part in parts:
            path = path.AppendChild(part)
        return path

    def _prototype_name(self, parts, variant_path):
        """unique in the asset, built from the variant and the group path, e.g. color_red_base_link_visuals"""
        segments = [sanitize_name(name) for pair in variant_path for name in pair] + list(parts)
        base = "_".join(segments) or "root"
        name, index = base, 1
        while name in self._prototype_names:
            name = f"{base}_{index}"
            index += 1
        self._prototype_names.add(name)
        return name

    @staticmethod
    def _lod_role(variant_name):
        role = LOD_ROLES.get(variant_name.lower())
        if role is None:
            logger.warning(f"lod variant '{variant_name}' is neither render nor proxy, its meshes are exported as render")
            return RENDER
        return role
