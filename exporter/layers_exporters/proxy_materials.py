from pxr import Gf, Sdf, UsdShade
from exporter.layers_exporters.common import find_principled_bsdf, first_socket


BASE_COLOR_NAMES = ("Base Color",)
ROUGHNESS_NAMES = ("Roughness",)
METALLIC_NAMES = ("Metallic",)
ALPHA_NAMES = ("Alpha",)


class ProxyMaterialWriter:
    """
    plain UsdPreviewSurface materials for proxy meshes: a constant colour, roughness and metallic, plus
    opacity for see-through materials. No textures, so a viewport draws proxies without loading images.
    A Principled BSDF input with a constant value is used as is. An input driven by a texture or other
    nodes has no single value, so it falls back to the material's Viewport Display settings, which is
    also what Blender's Solid view draws
    """
    def write(self, stage, material_path, material):
        usd_material = UsdShade.Material.Define(stage, material_path)
        shader = UsdShade.Shader.Define(stage, material_path.AppendChild("PreviewSurface"))
        shader.CreateIdAttr("UsdPreviewSurface")
        bsdf = find_principled_bsdf(material)

        color = self._constant(bsdf, BASE_COLOR_NAMES, material.diffuse_color)
        shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(color[0], color[1], color[2]))
        roughness = self._constant(bsdf, ROUGHNESS_NAMES, material.roughness)
        shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(float(roughness))
        metallic = self._constant(bsdf, METALLIC_NAMES, material.metallic)
        shader.CreateInput("metallic", Sdf.ValueTypeNames.Float).Set(float(metallic))
        opacity = float(self._constant(bsdf, ALPHA_NAMES, material.diffuse_color[3]))
        if opacity < 1.0:
            shader.CreateInput("opacity", Sdf.ValueTypeNames.Float).Set(opacity)

        usd_material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")

    @staticmethod
    def _constant(bsdf, socket_names, viewport_value):
        socket = first_socket(bsdf, socket_names) if bsdf else None
        if socket is None or socket.is_linked:
            return viewport_value
        return socket.default_value
