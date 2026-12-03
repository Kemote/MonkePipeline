# usd_plugins

This folder holds the `monke` USD schema plugin: `monkeMacAddressAPI` and `monkeSignalAPI`. The exporter applies these schemas in `exporter/layers_exporters/physics.py`.

The files here are generated, so git ignores them. They are built in the separate OpenUsdPlugins project and copied here by its `build.sh`:

```bash
/home/monke/Dev/OpenUsdPlugins/build.sh
```

| File | Purpose |
|---|---|
| `plugInfo.json` | Registers the plugin and its schema names with USD |
| `generatedSchema.usda` | Defines the schemas' properties (`monke:macAddress`, `monke:device`, ...) |

USD finds the plugin through `PXR_PLUGINPATH_NAME`, which `run_blender.py` sets from `pipeline.env`. USD reads plugins only once, at startup, so restart Blender after rebuilding.

## Problem: `Empty typeName` when setting a schema attribute

The export failed with:

```
File ".../exporter/layers_exporters/physics.py", line 396, in __init__
    scope_prim.GetAttribute("monke:macAddress").Set("00:00:00:00:00:00")
pxr.Tf.ErrorException:
    ... 'Empty typeName for </MonkeArmBot/Joints.monke:macAddress>'
```

### Cause

The schema is codeless (`skipCodeGeneration = true`), so `usdGenSchema` writes only `plugInfo.json` and `generatedSchema.usda`. Its `plugInfo.json` contains placeholders:

```json
"LibraryPath": "@PLUG_INFO_LIBRARY_PATH@",
"ResourcePath": "@PLUG_INFO_RESOURCE_PATH@",
"Root": "@PLUG_INFO_ROOT@",
```

In a compiled schema, CMake replaces these at build time. A codeless schema has no CMake step, so they were copied here unchanged. USD then treated them as real folder names and looked for the schema definition at:

```
usd_plugins/@PLUG_INFO_ROOT@/@PLUG_INFO_RESOURCE_PATH@/generatedSchema.usda
```

That file doesn't exist, so the schema was only half registered:

- **`plugInfo.json` loaded**, so USD knew the schema names and `ApplyAPI("monkeMacAddressAPI")` returned `True`.
- **`generatedSchema.usda` didn't load**, so USD didn't know the schema's properties. `monke:macAddress` had no type, and `.Set()` failed.

USD only logs a warning about this when the plugin loads. The error appears later, at the first `.Set()`.

### Fix

OpenUsdPlugins' `build.sh` now fills in the placeholders after generating:

```bash
sed -i -e 's|"@PLUG_INFO_ROOT@"|"."|' \
       -e 's|"@PLUG_INFO_RESOURCE_PATH@"|"."|' \
       -e '/@PLUG_INFO_LIBRARY_PATH@/d' ./out/plugInfo.json
```

- `Root` and `ResourcePath` become `.`: this folder.
- `LibraryPath` is removed, because a codeless plugin has no shared library (`"Type": "resource"`).

### Checking the plugin

```python
import os
os.environ["PXR_PLUGINPATH_NAME"] = "/home/monke/Dev/MonkePipeline/usd_plugins"  # before importing pxr
from pxr import Usd

stage = Usd.Stage.CreateInMemory()
prim = stage.DefinePrim("/Test")
prim.ApplyAPI("monkeMacAddressAPI")
print(prim.GetAttribute("monke:macAddress").GetTypeName())  # 'string' is correct; '' means the plugin is broken
```

Also check that `plugInfo.json` here contains no `@PLUG_INFO_` text.
