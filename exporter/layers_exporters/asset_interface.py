import os

from pxr import Kind, Sdf, Usd, UsdGeom
from exporter.layers_exporters.common import (
    relative_asset_path,
    sanitize_name,
    set_stage_fps,
    set_stage_metrics,
    set_user_metadata,
)
from exporter.monke_logging import get_logger


logger = get_logger(__name__)
USER_PROPERTIES_NAMESPACE = "userProperties"
# Python type of a Blender custom property -> USD value type. Looked up by exact type, so a bool
# isn't taken for an int
USER_PROPERTY_TYPES = {
    bool: Sdf.ValueTypeNames.Bool,
    int: Sdf.ValueTypeNames.Int,
    float: Sdf.ValueTypeNames.Double,
    str: Sdf.ValueTypeNames.String,
}


def open_cleared_stage(path, load=Usd.Stage.LoadNone):
    """
    a stage on an empty root layer at path. A file rewritten on every export may still be open in this
    Blender session, and Sdf.Layer.CreateNew fails for a layer that's open, so it's cleared instead
    """
    layer = Sdf.Layer.FindOrOpen(path) if os.path.exists(path) else None
    if layer is None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        layer = Sdf.Layer.CreateNew(path)
    layer.Clear()
    return Usd.Stage.Open(layer, load=load)


class AssetInterfaceExporter:
    """
    writes the two unversioned files of an asset, rewritten on every export:
    - the payload layer (layers/<name>_payload): sublayers the newest version of each step
    - the interface (<name>.<ext>), the file the world references: a component prim whose payload is
      the payload layer. What it holds can be read without loading the asset: the kind, assetInfo,
      the asset collection's custom properties and extentsHint, the box viewers draw while it's unloaded
    """
    def __init__(self, meter_per_unit, up_axis=UsdGeom.Tokens.z):
        self.meter_per_unit = meter_per_unit
        self.up_axis = up_axis

    def export(self, interface_path, payload_path, asset_item, sublayer_paths):
        self._write_payload(payload_path, asset_item, sublayer_paths)
        self._write_interface(interface_path, payload_path, asset_item)
        return interface_path

    def _write_payload(self, payload_path, asset_item, sublayer_paths):
        stage = self._new_stage(payload_path)
        root_layer = stage.GetRootLayer()
        root_layer.subLayerPaths = sublayer_paths
        # the interface's payload names no prim, so it loads the default prim
        root_layer.defaultPrim = sanitize_name(asset_item.name)
        root_layer.Save()

    def _write_interface(self, interface_path, payload_path, asset_item):
        stage = self._new_stage(interface_path)
        asset_prim = UsdGeom.Xform.Define(stage, f"/{sanitize_name(asset_item.name)}").GetPrim()
        stage.SetDefaultPrim(asset_prim)
        model_api = Usd.ModelAPI(asset_prim)
        model_api.SetKind(Kind.Tokens.component)
        model_api.SetAssetName(asset_item.name)
        asset_prim.GetPayloads().AddPayload(relative_asset_path(payload_path, os.path.dirname(interface_path)))
        self._write_user_properties(asset_prim, asset_item)
        self._write_extents_hint(stage, asset_prim)
        stage.GetRootLayer().Save()

    def _new_stage(self, path):
        stage = open_cleared_stage(path)
        set_stage_metrics(stage, self.meter_per_unit, self.up_axis)
        set_stage_fps(stage)
        set_user_metadata(stage)
        return stage

    @staticmethod
    def _write_user_properties(asset_prim, asset_item):
        """the asset collection's custom properties, in the userProperties namespace like Blender's USD exporter"""
        for name, value in asset_item.properties.items():
            value_type = USER_PROPERTY_TYPES.get(type(value))
            if value_type is None:
                logger.debug(f"Custom property '{name}' of asset '{asset_item.name}' isn't a number or text, skipped")
                continue
            attr_name = f"{USER_PROPERTIES_NAMESPACE}:{sanitize_name(name)}"
            asset_prim.CreateAttribute(attr_name, value_type, custom=True).Set(value)

    @staticmethod
    def _write_extents_hint(stage, asset_prim):
        """
        loads the payload once to measure the asset per purpose. The geometry layers written by this
        export are still open, so they aren't read from disk again
        """
        stage.Load(asset_prim.GetPath())
        model_api = UsdGeom.ModelAPI(asset_prim)
        bbox_cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), UsdGeom.Imageable.GetOrderedPurposeTokens())
        extents = model_api.ComputeExtentsHint(bbox_cache)
        if extents:
            model_api.SetExtentsHint(extents)
