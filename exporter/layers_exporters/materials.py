import os
import shutil
import bpy

from pxr import UsdGeom, UsdShade, Sdf, Gf, Usd
from exporter.layers_exporters.common import (
    find_principled_bsdf,
    first_socket,
    looks_scope_path,
    material_prim_name,
    proxy_looks_scope_path,
    sanitize_name,
    set_stage_metrics,
)
from exporter.layers_exporters.proxy_materials import ProxyMaterialWriter
from exporter.monke_logging import get_logger


logger = get_logger(__name__)
COLOR_INPUTS = {
    "diffuseColor": ("Base Color",),
}
SCALAR_INPUTS = {
    "metallic": ("Metallic",),
    "roughness": ("Roughness",),
    "ior": ("IOR",),
    "opacity": ("Alpha",),
    "clearcoat": ("Coat Weight", "Clearcoat"),
    "clearcoatRoughness": ("Coat Roughness", "Clearcoat Roughness"),
}
EMISSION_COLOR_NAMES = ("Emission Color", "Emission")
EMISSION_STRENGTH_NAMES = ("Emission Strength",)
# Image Texture node Extension -> UsdUVTexture wrap mode. Without one, wrapS/wrapT fall back to
# "useMetadata", and image files rarely carry wrap metadata, so UVs outside 0-1 render black
WRAP_MODES = {
    "REPEAT": "repeat",
    "EXTEND": "clamp",
    "CLIP": "black",
    "MIRROR": "mirror",
}


class MaterialsLayerExporter:
    """
    the look layer: the asset's materials as UsdPreviewSurface shaders under Looks, and a plain
    version of each under ProxyLooks for the proxy meshes. The render and proxy prototypes inherit them.
    Currently supports basic Principled BSDF inputs (textures and scalar values).
    Advanced material networks are not yet supported.
    """

    def __init__(self, textures_dir, meter_per_unit, up_axis=UsdGeom.Tokens.z):
        self.textures_dir = textures_dir
        self.meter_per_unit = meter_per_unit
        self.up_axis = up_axis
        self.proxy_writer = ProxyMaterialWriter()
        # image names already warned about, so a missing file is reported once per export
        self._missing_images = set()

    def export(self, output_path, asset_item):
        if not asset_item.has_materials:
            return None
        logger.debug("Exporting materials...")
        stage = Usd.Stage.CreateNew(output_path)
        set_stage_metrics(stage, self.meter_per_unit, self.up_axis)
        has_skeleton = bool(asset_item.armature_objects)
        looks_path = Sdf.Path(looks_scope_path(asset_item.name, has_skeleton))
        proxy_looks_path = Sdf.Path(proxy_looks_scope_path(asset_item.name, has_skeleton))
        UsdGeom.Scope.Define(stage, looks_path)
        # written for every material, not only the ones proxies use: the look layer can be exported
        # without the geometry, and then it doesn't know which meshes have proxies
        UsdGeom.Scope.Define(stage, proxy_looks_path)

        materials = list(asset_item.materials.values())
        for variants in asset_item.material_variants.values():
            materials.extend(variants.values())
        for material in materials:
            prim_name = material_prim_name(material.name)
            self._write_material(stage, str(looks_path.AppendChild(prim_name)), material)
            self.proxy_writer.write(stage, proxy_looks_path.AppendChild(prim_name), material)
        return stage
    
    def _write_material(self, stage, material_path, material):
        usd_material = UsdShade.Material.Define(stage, material_path)
        shader = UsdShade.Shader.Define(stage, f"{material_path}/PreviewSurface")
        shader.CreateIdAttr("UsdPreviewSurface")

        bsdf = find_principled_bsdf(material)
        if bsdf is None:
            # no principled BSDF to read from, fall back to a flat magenta
            shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(1.0, 0.0, 0.7))
        else:
            for usd_input, names in COLOR_INPUTS.items():
                socket = first_socket(bsdf, names)
                if socket:
                    self._write_color_input(stage, material_path, shader, socket, usd_input)

            for usd_input, names in SCALAR_INPUTS.items():
                socket = first_socket(bsdf, names)
                if socket:
                    self._write_scalar_input(stage, material_path, shader, socket, usd_input)

            self._write_emission(stage, material_path, shader, bsdf)
            self._write_normal(stage, material_path, shader, bsdf)

        usd_material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")

    def _write_color_input(self, stage, material_path, shader, socket, usd_input):
        tex_node = self._resolve_texture(socket)
        if tex_node:
            self._connect_texture(stage, material_path, shader, usd_input, tex_node, Sdf.ValueTypeNames.Color3f, "rgb")
            return
        value = socket.default_value
        shader.CreateInput(usd_input, Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(value[0], value[1], value[2]))

    def _write_scalar_input(self, stage, material_path, shader, socket, usd_input):
        tex_node = self._resolve_texture(socket)
        if tex_node:
            # follow the node link: the texture's Alpha output reads the alpha channel
            channel = "a" if socket.links[0].from_socket.name == "Alpha" else "r"
            self._connect_texture(stage, material_path, shader, usd_input, tex_node, Sdf.ValueTypeNames.Float, channel)
            return
        shader.CreateInput(usd_input, Sdf.ValueTypeNames.Float).Set(float(socket.default_value))

    def _write_emission(self, stage, material_path, shader, bsdf):
        color_socket = first_socket(bsdf, EMISSION_COLOR_NAMES)
        if color_socket is None:
            return

        tex_node = self._resolve_texture(color_socket)
        if tex_node:
            self._connect_texture(stage, material_path, shader, "emissiveColor", tex_node, Sdf.ValueTypeNames.Color3f, "rgb")
            return

        strength_socket = first_socket(bsdf, EMISSION_STRENGTH_NAMES)
        strength = float(strength_socket.default_value) if strength_socket else 1.0
        color = color_socket.default_value
        shader.CreateInput("emissiveColor", Sdf.ValueTypeNames.Color3f).Set(
            Gf.Vec3f(color[0] * strength, color[1] * strength, color[2] * strength)
        )

    def _write_normal(self, stage, material_path, shader, bsdf):
        normal_socket = bsdf.inputs.get("Normal")
        if normal_socket is None or not normal_socket.is_linked:
            return

        node = normal_socket.links[0].from_node
        if node.type == "NORMAL_MAP":
            color_input = node.inputs.get("Color")
            tex_node = self._resolve_texture(color_input) if color_input else None
        elif node.type == "TEX_IMAGE":
            tex_node = self._texture_node(node)
        else:
            tex_node = None

        if not tex_node:
            return

        self._connect_texture(
            stage, material_path, shader, "normal", tex_node, Sdf.ValueTypeNames.Normal3f, "rgb", scale_bias=True
        )

    def _resolve_texture(self, socket):
        """the Image Texture node feeding `socket`, if any (and its image has a file on disk)"""
        if socket is None or not socket.is_linked:
            return None
        node = socket.links[0].from_node
        if node.type == "TEX_IMAGE":
            return self._texture_node(node)
        return None

    def _texture_node(self, node):
        """`node` if its image file exists; a missing file falls back to the socket's value instead of failing the export"""
        image = node.image
        if not image or not image.filepath:
            return None
        source_path = bpy.path.abspath(image.filepath)
        if os.path.isfile(source_path):
            return node
        if image.name not in self._missing_images:
            self._missing_images.add(image.name)
            logger.warning(
                f"Texture '{image.name}' not found at {source_path}, exporting the socket's value instead. "
                "Relink it in Blender (File > External Data > Find Missing Files)."
            )
        return None

    def _connect_texture(self, stage, material_path, shader, usd_input, tex_node, value_type, output_channel, scale_bias=False):
        image = tex_node.image
        texture_asset_path = self._copy_texture(image)

        texture_shader = UsdShade.Shader.Define(stage, f"{material_path}/{sanitize_name(image.name)}_Texture")
        texture_shader.CreateIdAttr("UsdUVTexture")
        texture_shader.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(texture_asset_path)

        uv_reader = self._get_uv_reader(stage, material_path)
        texture_shader.CreateInput("st", Sdf.ValueTypeNames.Float2).ConnectToSource(uv_reader.ConnectableAPI(), "result")

        wrap = WRAP_MODES.get(tex_node.extension, "repeat")
        texture_shader.CreateInput("wrapS", Sdf.ValueTypeNames.Token).Set(wrap)
        texture_shader.CreateInput("wrapT", Sdf.ValueTypeNames.Token).Set(wrap)

        # same decoding as Blender: sRGB images are decoded, everything else (Non-Color, linear) is read as is
        source_color_space = "sRGB" if image.colorspace_settings.name == "sRGB" else "raw"
        texture_shader.CreateInput("sourceColorSpace", Sdf.ValueTypeNames.Token).Set(source_color_space)

        if scale_bias:
            texture_shader.CreateInput("scale", Sdf.ValueTypeNames.Float4).Set(Gf.Vec4f(2, 2, 2, 1))
            texture_shader.CreateInput("bias", Sdf.ValueTypeNames.Float4).Set(Gf.Vec4f(-1, -1, -1, 0))

        if output_channel == "rgb":
            texture_output = texture_shader.CreateOutput("rgb", Sdf.ValueTypeNames.Float3)
        else:
            texture_output = texture_shader.CreateOutput(output_channel, Sdf.ValueTypeNames.Float)

        shader.CreateInput(usd_input, value_type).ConnectToSource(texture_output)

    def _copy_texture(self, image):
        source_path = bpy.path.abspath(image.filepath)
        basename = os.path.basename(source_path)
        # created here so the folder only exists when it holds a texture
        os.makedirs(self.textures_dir, exist_ok=True)
        shutil.copy2(source_path, os.path.join(self.textures_dir, basename))
        return os.path.join("../textures", basename)

    @staticmethod
    def _get_uv_reader(stage, material_path):
        reader = UsdShade.Shader.Define(stage, f"{material_path}/uvReader_st")
        reader.CreateIdAttr("UsdPrimvarReader_float2")
        # the UsdPrimvarReader spec declares varname as a string; some renderers ignore a token
        reader.CreateInput("varname", Sdf.ValueTypeNames.String).Set("st")
        reader.CreateOutput("result", Sdf.ValueTypeNames.Float2)
        return reader
