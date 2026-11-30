# Asset structure

How an exported asset is split into files, and why. The layout targets apps
that compose USD with the OpenUSD library (Isaac Sim, Omniverse, usdview,
Unreal), and was checked with `pxr` 0.26.3 and in Isaac Sim 6.2.

## Files

```
assets/MonkeArmBot/
├── MonkeArmBot.usda                     interface
└── layers/
    ├── MonkeArmBot_payload.usda         payload layer
    ├── MonkeArmBot_geom_v003.usda       assembly
    ├── MonkeArmBot_render_v003.usda     render prototypes
    ├── MonkeArmBot_proxy_v003.usda      proxy prototypes
    ├── MonkeArmBot_collision_v003.usda  collision prototypes
    ├── MonkeArmBot_look_v002.usda       materials
    ├── MonkeArmBot_rig_v001.usda        skeleton
    └── MonkeArmBot_physics_v003.usda    rigid bodies, joints, collision APIs
```

| File | Holds | Written |
|---|---|---|
| interface | the `component` prim, `assetInfo`, the asset collection's custom properties (`userProperties:*`), `extentsHint`, and a payload to the payload layer | every export |
| payload layer | sublayers the newest version of geom, look, rig and physics | every export |
| assembly (geom) | an Xform per collection, the instance prims, the variant sets. Sublayers its proxy and collision layers and payloads its render layer, all of the same version | with Geometry |
| render, proxy, collision | `class "Prototypes"`, one prototype per collection and role, with the meshes | with Geometry |
| look | `Looks` (full materials) and `ProxyLooks` (plain proxy materials) | with Materials |
| physics | rigid bodies and joints on the assembly prims, collision APIs and physics materials on the collision prototypes | with Physics |

The world file references the interface. How the pieces compose:

```
world placement ──reference──▶ interface /MonkeArmBot
                                 └─payload─▶ payload layer
                                              ├─ geom ─┬─ proxy      (sublayer)
                                              │        ├─ collision  (sublayer)
                                              │        └─ render     (payload, per instance prim)
                                              ├─ look
                                              ├─ rig
                                              └─ physics
```

## Inside the asset

```
/MonkeArmBot                        kind = component
    Geom
        base_link                   Xform, rigid body
            visuals
                RenderGeo           instanceable, payload → /Prototypes/Render/base_link_visuals
                                    purpose render, proxyPrim → ProxyGeo
                ProxyGeo            instanceable, reference → /Prototypes/Proxy/base_link_visuals
                                    purpose proxy
            collisions
                CollisionGeo        instanceable, reference → /Prototypes/Collision/base_link_collisions
                                    purpose guide
    Joints                          joints and the root joint
    Looks, ProxyLooks               materials (look layer)
    PhysicsMaterials                physics materials (physics layer)
```

Every collection that holds meshes gets one instance prim per role it has:

- **RenderGeo**: the collection's render meshes. Purpose `render` when the
  collection also has proxies, otherwise `default`, so it draws in every view.
- **ProxyGeo**: the decimated proxies, purpose `proxy`.
- **CollisionGeo**: the collision meshes, purpose `guide`. A rigid body mesh
  outside a `collisions*` collection is both drawn and collided with: it gets
  an Xform of its own, which holds the rigid body, a RenderGeo and a
  CollisionGeo with a copy of the mesh.

## Why it's built this way

**The asset is a payload.** A scene opened without payloads loads only the
interfaces: it can list the assets, read their metadata and draw their
`extentsHint` boxes without reading any geometry.

**The render geometry is a payload of its own.** Render meshes are the heavy
part. Loading an asset without its descendants' payloads gives the proxies,
colliders and physics but no render meshes. That's enough to lay out a scene,
or to simulate headless:

```python
stage = Usd.Stage.Open("scene.usda", Usd.Stage.LoadNone)
for path in stage.FindLoadable():
    if path.name != "RenderGeo":
        stage.Load(path, Usd.LoadWithoutDescendants)
```

**Geometry is instanced, bodies aren't.** Every placement of the robot shares
one copy of each prototype's meshes. Links stay outside the instances: PhysX
writes each body's pose back to its prim, and prims inside an instance can't
be edited. Skinned assets aren't instanced at all, since each placement
deforms its own meshes.

**Each prototype has its own material stubs.** A relationship inside a
referenced prototype can only target prims inside it: USD drops a
`material:binding` to `/MonkeArmBot/Looks/...` with "refers to a path outside
the scope of the reference". So each prototype gets `Looks/<material>` stubs,
and each stub inherits the asset's material. The inherit is resolved in the
asset's layer stack, so the stubs pick up the newest look layer even though
the prototypes were written with the geometry. That keeps exporting Materials
on its own working, and it works through the render payload too.

**Collision APIs go on the prototype meshes.** PhysX only reads
`PhysicsCollisionAPI` on a mesh (on an Xform it reports an unknown gprim
type), and opinions on prims inside an instance are ignored. The physics layer
is in the same layer stack as the collision prototypes, so it authors the
collision API, the approximation and the physics material binding on the
prototype itself, and every instance gets them.

**Prototypes are classes.** `/Prototypes` is a `class`, so a prototype layer
opened on its own draws nothing, and the prototypes never show up on the
stage except through the instances. Layers that author under `/Prototypes`
declare it as a class first: defining a prim below an over-only ancestor would
turn that ancestor into a `def`.

**Variants live on the asset root.** Mesh variants (`<set>_VAR_<variant>`
collections) switch which instance prims the assembly defines, with a
prototype per variant. Material variants are variant sets on the prototypes,
because their bindings are inside them, and a variant set with the same name
on the asset root sets the selection on every instance. Either way, the world
selects variants on the placement.

**Versions.** The assembly pins the render, proxy and collision layers it was
written with, since they're always written together. The payload layer points
at the newest version of every step, through `monkeDisc://…:latest` with the
MonkeResolver or relative paths with the Default resolver.

## Notes

- Export as `.usdc` for big assets: a `.usda` file is parsed completely when
  it opens, a `.usdc` file reads its data as it's needed.
- Isaac Sim logs `Ill-formed SdfPath <>` once when it opens a stage with
  instanceable prims, even a stage with a single one. It comes from Kit, not
  from the exported files: the robot scene simulates the same with and
  without instanced geometry.
