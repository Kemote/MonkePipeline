# Physics materials

Blender materials have no physics settings, so the exporter reads them from
custom properties on the material. A collision mesh whose material has at
least one of the properties below gets a physics material, bound with
`material:binding:physics`. PhysX (Isaac Sim, Omniverse) uses it for friction
and bounce at every contact of that collider.

Only collision meshes get one: a rigid body mesh in a `collisions*`
collection, or a rigid body prop's collision copy. Render and proxy meshes
aren't simulated, so they never get a physics binding.

## Setting one up

1. Select the collision mesh and give it a material, e.g. `rubber`. A
   collision mesh is drawn as a guide, so the material's look doesn't matter.
2. In **Material Properties → Custom Properties**, click **New** for each
   setting, then edit its name, type and value (gear icon). Use the names and
   types from the table below.
3. Export with **Physics** ticked.

The exporter logs each physics material it writes, and warns about a
`physics_…` or `physx_…` property it doesn't know, so a misspelled name
doesn't go unnoticed.

## Properties

| Custom property | Type | USD attribute | Values |
|---|---|---|---|
| `physics_friction` | Float | `physics:staticFriction` and `physics:dynamicFriction` | ≥ 0, sets both at once like Blender's single Friction |
| `physics_static_friction` | Float | `physics:staticFriction` | ≥ 0, friction before the contact starts sliding |
| `physics_dynamic_friction` | Float | `physics:dynamicFriction` | ≥ 0, friction while sliding, usually ≤ static |
| `physics_restitution` | Float | `physics:restitution` | 0 (no bounce) to 1 (fully elastic) |
| `physx_friction_combine_mode` | String | `physxMaterial:frictionCombineMode` | `average`, `min`, `multiply` or `max` |
| `physx_restitution_combine_mode` | String | `physxMaterial:restitutionCombineMode` | `average`, `min`, `multiply` or `max` |
| `physx_damping_combine_mode` | String | `physxMaterial:dampingCombineMode` | `average`, `min`, `multiply` or `max` |
| `physx_compliant_contact_stiffness` | Float | `physxMaterial:compliantContactStiffness` | ≥ 0, N/m. Above 0 the contact becomes a spring |
| `physx_compliant_contact_damping` | Float | `physxMaterial:compliantContactDamping` | ≥ 0, N·s/m, damps the spring |

`physics_static_friction` and `physics_dynamic_friction` win over
`physics_friction` when both are set.

## How the values combine

- **Unset values** get PhysX's default material: static and dynamic friction
  0.5, restitution 0. That's what a collider without a physics material uses,
  and Blender's own rigid body defaults. The exporter writes them because the
  USD attributes fall back to 0, and a material that only set a restitution
  would otherwise make the collider frictionless.
- **Two colliders touching**: PhysX combines their two values with the combine
  mode, `average` by default. When the two materials have different modes,
  the higher one in `average` < `min` < `multiply` < `max` wins. A gripper
  pad with friction 1.2 and mode `max` keeps 1.2 against any object.
- **Compliant contacts**: with a stiffness above 0, the contact behaves like a
  spring and damper instead of a rigid contact, which helps soft pads hold
  objects without jitter. Restitution has no effect on such a contact.
  Stiffness and damping don't depend on the stage's metres per unit.
- **One material per collider**: PhysX gives a convex collider a single
  material. If a collision mesh's faces use several materials with physics
  properties, the first one is bound and the exporter warns.

Not exported:

- `physics:density`. The exporter writes Blender's mass on every rigid body,
  and an authored mass always wins over density.
- The rigid body's own **Friction** and **Bounciness** in Blender's Physics
  tab. They belong to the object, while a physics material is shared by every
  mesh that uses the material. Use the material properties instead.

## Example: gripper pads

A `pad_rubber` material on both finger collision meshes. The values are a
starting point, tune them against real grasps in Isaac Sim:

| Custom property | Value |
|---|---|
| `physics_static_friction` | 1.2 |
| `physics_dynamic_friction` | 1.0 |
| `physx_friction_combine_mode` | `max` |
| `physx_compliant_contact_stiffness` | 20000 |
| `physx_compliant_contact_damping` | 50 |

## What ends up in USD

The physics layer writes the material once under the asset, and a stub in each
collision prototype that uses it:

```usda
def Material "pad_rubber" (                 # /MonkeArmBot/PhysicsMaterials/pad_rubber
    prepend apiSchemas = ["PhysicsMaterialAPI", "PhysxMaterialAPI"]
)
{
    float physics:dynamicFriction = 1
    float physics:restitution = 0
    float physics:staticFriction = 1.2
    uniform token physxMaterial:frictionCombineMode = "max"
    float physxMaterial:compliantContactStiffness = 20000
    float physxMaterial:compliantContactDamping = 50
}
```

The collider sits inside an instanced prototype, where a binding can only
target prims of that prototype. So the prototype gets a stub,
`PhysicsMaterials/pad_rubber`, that inherits the asset's material, and the
collider binds to the stub. See [asset_structure.md](asset_structure.md).
