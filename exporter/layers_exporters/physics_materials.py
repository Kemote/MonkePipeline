from pxr import Sdf, UsdGeom, UsdPhysics, UsdShade
from exporter.layers_exporters.common import (
    material_prim_name,
    physics_materials_scope_path,
    used_materials,
)
from exporter.monke_logging import get_logger


logger = get_logger(__name__)
PHYSICS_MATERIALS_SCOPE_NAME = "PhysicsMaterials"
# physics engines read the material bound for this purpose, material:binding:physics. Neither UsdShade
# nor UsdPhysics has a token for it
PHYSICS_MATERIAL_PURPOSE = "physics"
PROPERTY_PREFIXES = ("physics_", "physx_")
# Blender materials have no physics settings, so they're read from custom properties on the material.
# Blender custom property -> USD attribute. See docs/physics_materials.md
FRICTION_PROPERTY = "physics_friction"
FRICTION_ATTRIBUTES = ("physics:staticFriction", "physics:dynamicFriction")
SCALAR_PROPERTIES = {
    "physics_static_friction": "physics:staticFriction",
    "physics_dynamic_friction": "physics:dynamicFriction",
    "physics_restitution": "physics:restitution",
    "physx_compliant_contact_stiffness": "physxMaterial:compliantContactStiffness",
    "physx_compliant_contact_damping": "physxMaterial:compliantContactDamping",
}
COMBINE_MODE_PROPERTIES = {
    "physx_friction_combine_mode": "physxMaterial:frictionCombineMode",
    "physx_restitution_combine_mode": "physxMaterial:restitutionCombineMode",
    "physx_damping_combine_mode": "physxMaterial:dampingCombineMode",
}
COMBINE_MODES = ("average", "min", "multiply", "max")
# UsdPhysics material attributes fall back to 0, so a material that only sets restitution would make
# the collider frictionless. Unset values get PhysX's default material instead, which is what a collider
# without a physics material uses (and Blender's rigid body defaults)
DEFAULT_VALUES = {
    "physics:staticFriction": 0.5,
    "physics:dynamicFriction": 0.5,
    "physics:restitution": 0.0,
}
KNOWN_PROPERTIES = {FRICTION_PROPERTY} | set(SCALAR_PROPERTIES) | set(COMBINE_MODE_PROPERTIES)


def read_physics_values(material):
    """{USD attribute: value} from a Blender material's physics custom properties, empty without any"""
    values = {}
    friction = _non_negative(material, FRICTION_PROPERTY)
    if friction is not None:
        values.update(dict.fromkeys(FRICTION_ATTRIBUTES, friction))
    # the separate frictions win over physics_friction
    for prop_name, attr_name in SCALAR_PROPERTIES.items():
        value = _non_negative(material, prop_name)
        if value is not None:
            values[attr_name] = value
    for prop_name, attr_name in COMBINE_MODE_PROPERTIES.items():
        if prop_name not in material:
            continue
        mode = str(material[prop_name]).lower()
        if mode in COMBINE_MODES:
            values[attr_name] = mode
        else:
            logger.warning(f"Material '{material.name}': {prop_name} must be one of {', '.join(COMBINE_MODES)}, not '{mode}'")

    unknown = [name for name in material.keys() if name.startswith(PROPERTY_PREFIXES) and name not in KNOWN_PROPERTIES]
    if unknown:
        logger.warning(f"Material '{material.name}': unknown physics properties {', '.join(unknown)} aren't exported")
    return values


def _non_negative(material, prop_name):
    if prop_name not in material:
        return None
    try:
        value = float(material[prop_name])
    except (TypeError, ValueError):
        logger.warning(f"Material '{material.name}': {prop_name} must be a number, not {material[prop_name]!r}")
        return None
    if value < 0.0:
        logger.warning(f"Material '{material.name}': {prop_name} can't be negative, it isn't exported")
        return None
    return value


class PhysicsMaterialExporter:
    """
    authors a physics material for every Blender material with physics custom properties, under
    /<asset>/PhysicsMaterials, and binds colliders to it with material:binding:physics.
    Only collision meshes get one: render and proxy meshes aren't simulated.
    A collider sits in an instanced collision prototype, where a binding can only target prims of the
    prototype. So the prototype gets a stub that inherits the asset's physics material, the way render
    prototypes bind their Looks
    """
    def __init__(self, stage, asset_name):
        self.stage = stage
        self.library_path = Sdf.Path(physics_materials_scope_path(asset_name))
        # Blender material name -> {USD attribute: value}, read once per material
        self._values = {}

    def bind(self, collider_path, blender_obj):
        """binds the collider to its mesh's physics material, if it has one. Returns the material name"""
        material = self._physics_material(blender_obj)
        if material is None:
            return None
        library_path = self._library_material(material)
        stub = self._stub(collider_path.GetParentPath(), library_path)
        collider_prim = self.stage.OverridePrim(collider_path)
        UsdShade.MaterialBindingAPI.Apply(collider_prim).Bind(
            stub, UsdShade.Tokens.weakerThanDescendants, PHYSICS_MATERIAL_PURPOSE
        )
        return material.name

    def _physics_material(self, blender_obj):
        """the first material of the mesh's faces with physics values. PhysX takes one per convex collider"""
        physical = [material for _, material in used_materials(blender_obj) if self._material_values(material)]
        if not physical:
            return None
        if len({material.name for material in physical}) > 1:
            logger.warning(
                f"Collision mesh '{blender_obj.name}' uses several physics materials, "
                f"only '{physical[0].name}' is bound"
            )
        return physical[0]

    def _material_values(self, material):
        if material.name not in self._values:
            self._values[material.name] = read_physics_values(material)
        return self._values[material.name]

    def _library_material(self, material):
        path = self.library_path.AppendChild(material_prim_name(material.name))
        if self.stage.GetPrimAtPath(path):
            return path
        UsdGeom.Scope.Define(self.stage, self.library_path)
        prim = UsdShade.Material.Define(self.stage, path).GetPrim()
        values = dict(DEFAULT_VALUES, **self._material_values(material))
        material_api = UsdPhysics.MaterialAPI.Apply(prim)
        material_api.CreateStaticFrictionAttr(values["physics:staticFriction"])
        material_api.CreateDynamicFrictionAttr(values["physics:dynamicFriction"])
        material_api.CreateRestitutionAttr(values["physics:restitution"])

        physx_values = {name: value for name, value in values.items() if name.startswith("physxMaterial:")}
        if physx_values:
            # authored by name, Blender's pxr has no PhysxSchema
            prim.AddAppliedSchema("PhysxMaterialAPI")
            for attr_name, value in physx_values.items():
                if isinstance(value, str):
                    prim.CreateAttribute(attr_name, Sdf.ValueTypeNames.Token, False, Sdf.VariabilityUniform).Set(value)
                else:
                    prim.CreateAttribute(attr_name, Sdf.ValueTypeNames.Float, False).Set(value)
        logger.info(f"Physics material '{material.name}': {values}")
        return path

    def _stub(self, prototype_path, library_path):
        stub_path = prototype_path.AppendChild(PHYSICS_MATERIALS_SCOPE_NAME).AppendChild(library_path.name)
        stub = UsdShade.Material(self.stage.GetPrimAtPath(stub_path))
        if not stub:
            UsdGeom.Scope.Define(self.stage, stub_path.GetParentPath())
            stub = UsdShade.Material.Define(self.stage, stub_path)
            stub.GetPrim().GetInherits().AddInherit(library_path)
        return stub
