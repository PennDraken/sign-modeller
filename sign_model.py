"""Geometry helpers for sign outlines and Open3D previews."""
import math
import os

import numpy as np
from PIL import Image

MODEL_WIDTH_MM = 1000.0
MM_PER_3D_UNIT = 1000.0
POLE_BOLT_TEXTURE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "pole_bolt.png")
_POLE_BOLT_TEXTURE = None


def extract_outline(image, max_nodes=160):
    """Return the largest external alpha contour as normalized image coordinates."""
    from skimage.measure import approximate_polygon, find_contours

    rgba = image.convert("RGBA")
    alpha = np.asarray(rgba.getchannel("A"))
    mask = np.pad(alpha > 24, 1, constant_values=False).astype(np.uint8)
    contours = find_contours(mask, 0.5, fully_connected="high")
    if not contours:
        return []

    def contour_area(contour):
        x, y = contour[:, 1], contour[:, 0]
        return abs(float(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1)))) / 2

    contour = max(contours, key=contour_area)
    perimeter = float(np.linalg.norm(np.diff(contour, axis=0), axis=1).sum())
    epsilon = max(0.75, perimeter * 0.0015)
    outline = approximate_polygon(contour, tolerance=epsilon)
    while len(outline) > max_nodes:
        epsilon *= 1.35
        outline = approximate_polygon(contour, tolerance=epsilon)

    width, height = rgba.size
    points = outline[:, ::-1].astype(float)
    points -= 1
    if len(points) > 1 and np.allclose(points[0], points[-1]):
        points = points[:-1]
    if len(points) < 3:
        return []
    return [[float(x / max(width - 1, 1)), float(y / max(height - 1, 1))] for x, y in points]


def dominant_color(image):
    """Return the most representative opaque RGB color, ignoring transparent pixels."""
    rgba = image.convert("RGBA")
    rgba.thumbnail((64, 64))
    pixels = np.asarray(rgba)
    visible = pixels[pixels[:, :, 3] > 24][:, :3]
    if not len(visible):
        return 128, 128, 128
    sample = Image.fromarray(visible.reshape(1, -1, 3).astype(np.uint8), mode="RGB")
    quantized = sample.quantize(colors=32, method=Image.Quantize.FASTOCTREE)
    colors = quantized.getcolors(maxcolors=4096) or []
    if not colors:
        return tuple(int(channel) for channel in visible[0])
    _, index = max(colors)
    palette = quantized.getpalette()
    return tuple(palette[index * 3:index * 3 + 3])


def _texture_rgb_with_nearest_color(image):
    rgba = np.asarray(image.convert("RGBA"), dtype=np.uint8)
    rgb = rgba[:, :, :3].astype(np.float32)
    alpha = rgba[:, :, 3:4].astype(np.float32) / 255.0
    opaque = rgba[:, :, 3] == 255
    if not np.any(opaque):
        opaque = rgba[:, :, 3] > 0
    if np.any(opaque):
        from scipy.ndimage import distance_transform_edt

        nearest = distance_transform_edt(~opaque, return_distances=False, return_indices=True)
        matte = rgb[tuple(nearest)]
    else:
        matte = np.full_like(rgb, 255)
    composited = rgb * alpha + matte * (1 - alpha)
    return np.ascontiguousarray(np.uint8(np.rint(np.clip(composited, 0, 255))))


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _signed_area(points):
    return sum(points[i][0] * points[(i + 1) % len(points)][1]
               - points[(i + 1) % len(points)][0] * points[i][1]
               for i in range(len(points))) / 2


def _inside_triangle(point, a, b, c, winding):
    epsilon = 1e-10
    return (_cross(a, b, point) * winding >= -epsilon
            and _cross(b, c, point) * winding >= -epsilon
            and _cross(c, a, point) * winding >= -epsilon)


def _triangulate(points):
    """Ear-clip a simple, hole-free polygon and return CCW triangle indices."""
    winding = 1 if _signed_area(points) > 0 else -1
    remaining = list(range(len(points)))
    triangles = []
    while len(remaining) > 3:
        ear_found = False
        for offset, current in enumerate(remaining):
            previous = remaining[offset - 1]
            following = remaining[(offset + 1) % len(remaining)]
            if _cross(points[previous], points[current], points[following]) * winding <= 1e-10:
                continue
            if any(_inside_triangle(points[index], points[previous], points[current], points[following], winding)
                   for index in remaining if index not in (previous, current, following)):
                continue
            triangle = (previous, current, following)
            triangles.append(triangle if winding > 0 else triangle[::-1])
            del remaining[offset]
            ear_found = True
            break
        if not ear_found:
            raise ValueError("The edited outline is self-intersecting or too detailed to triangulate.")
    triangle = tuple(remaining)
    triangles.append(triangle if winding > 0 else triangle[::-1])
    return triangles


def create_extruded_meshes(image, outline, depth=10.0, width_mm=450.0, height_mm=None):
    """Build sign meshes in meters from millimeter dimensions, with a UV-textured front."""
    import open3d as o3d

    if len(outline) < 3:
        raise ValueError("The sign outline needs at least three nodes.")

    rgba = image.convert("RGBA")
    width, height = rgba.size
    outline_array = np.asarray(outline, dtype=np.float64)
    min_u, min_v = outline_array.min(axis=0)
    max_u, max_v = outline_array.max(axis=0)
    outline_width = max_u - min_u
    outline_height = max_v - min_v
    if outline_width <= 0 or outline_height <= 0:
        raise ValueError("The sign outline must have nonzero width and height.")
    if height_mm is None:
        height_mm = width_mm * outline_height / outline_width
    points = [((float(u) - min_u) / outline_width - 0.5) * width_mm
              for u, _ in outline]
    heights = [(0.5 - (float(v) - min_v) / outline_height) * height_mm
               for _, v in outline]
    points = list(zip(points, heights))
    if abs(_signed_area(points)) < 1e-10:
        raise ValueError("The sign outline has no area.")

    cap_faces = _triangulate(points)
    half_depth = depth / 2
    side_color = np.ones(3, dtype=np.float64)
    cap_vertices = [(x, -half_depth, y) for x, y in points]
    cap_vertices.extend((x, half_depth, y) for x, y in points)
    uv_points = [(float(u), 1.0 - float(v)) for u, v in outline]
    cap_uvs = [uv_points[index] for face in cap_faces for index in face]

    texture = o3d.geometry.Image(_texture_rgb_with_nearest_color(rgba))

    front = o3d.geometry.TriangleMesh()
    front.vertices = o3d.utility.Vector3dVector(np.asarray(cap_vertices[:len(points)], dtype=np.float64))
    front.triangles = o3d.utility.Vector3iVector(np.asarray(cap_faces, dtype=np.int32))
    front.triangle_uvs = o3d.utility.Vector2dVector(np.asarray(cap_uvs, dtype=np.float64))
    front.textures = [texture]
    front.compute_vertex_normals()

    back = o3d.geometry.TriangleMesh()
    back.vertices = o3d.utility.Vector3dVector(np.asarray(cap_vertices[len(points):], dtype=np.float64))
    back.triangles = o3d.utility.Vector3iVector(
        np.asarray([tuple(reversed(face)) for face in cap_faces], dtype=np.int32))
    back.vertex_colors = o3d.utility.Vector3dVector(np.tile(side_color, (len(points), 1)))
    back.compute_vertex_normals()

    side_vertices = []
    side_triangles = []
    area = _signed_area(points)
    for index, (x, y) in enumerate(points):
        next_x, next_y = points[(index + 1) % len(points)]
        base = len(side_vertices)
        front_a = (x, -half_depth, y)
        front_b = (next_x, -half_depth, next_y)
        back_a = (x, half_depth, y)
        back_b = (next_x, half_depth, next_y)
        if area > 0:
            side_vertices.extend((front_a, back_a, back_b, front_b))
        else:
            side_vertices.extend((front_a, front_b, back_b, back_a))
        side_triangles.extend(((base, base + 1, base + 2), (base, base + 2, base + 3)))

    sides = o3d.geometry.TriangleMesh()
    sides.vertices = o3d.utility.Vector3dVector(np.asarray(side_vertices, dtype=np.float64))
    sides.triangles = o3d.utility.Vector3iVector(np.asarray(side_triangles, dtype=np.int32))
    sides.vertex_colors = o3d.utility.Vector3dVector(
        np.tile(side_color, (len(side_vertices), 1)))
    sides.compute_vertex_normals()
    for mesh in (front, back, sides):
        mesh.scale(1.0 / MM_PER_3D_UNIT, center=(0.0, 0.0, 0.0))
    return front, back, sides, texture


def create_pole_bolts(width_mm, height_mm, depth, bolt_size_mm=20.0, edge_offset_mm=50.0):
    """Create bolt meshes in meters, centered 50 mm from the sign ends."""
    import open3d as o3d

    global _POLE_BOLT_TEXTURE
    if _POLE_BOLT_TEXTURE is None:
        with Image.open(POLE_BOLT_TEXTURE_PATH) as image:
            _POLE_BOLT_TEXTURE = o3d.geometry.Image(
                np.ascontiguousarray(np.asarray(image.convert("RGBA"))))

    half_size = bolt_size_mm / 2
    offset = min(edge_offset_mm, max((height_mm - bolt_size_mm) / 2, 0.0))
    center_zs = (height_mm / 2 - offset, -height_mm / 2 + offset)
    vertices = []
    triangles = []
    uvs = []
    uv = ((0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0))
    front_y = -depth / 2 - 0.05

    for center_z in center_zs:
        base = len(vertices)
        vertices.extend(((-half_size, front_y, center_z - half_size),
                         (half_size, front_y, center_z - half_size),
                         (half_size, front_y, center_z + half_size),
                         (-half_size, front_y, center_z + half_size)))
        triangles.extend(((base, base + 1, base + 2), (base, base + 2, base + 3)))
        uvs.extend((uv[0], uv[1], uv[2], uv[0], uv[2], uv[3]))

    bolts = o3d.geometry.TriangleMesh()
    bolts.vertices = o3d.utility.Vector3dVector(np.asarray(vertices, dtype=np.float64))
    bolts.triangles = o3d.utility.Vector3iVector(np.asarray(triangles, dtype=np.int32))
    bolts.triangle_uvs = o3d.utility.Vector2dVector(np.asarray(uvs, dtype=np.float64))
    bolts.textures = [_POLE_BOLT_TEXTURE]
    bolts.compute_vertex_normals()
    bolts.scale(1.0 / MM_PER_3D_UNIT, center=(0.0, 0.0, 0.0))
    return bolts, _POLE_BOLT_TEXTURE


def _to_trimesh(mesh, name, texture=None, alpha_mode="OPAQUE"):
    import trimesh

    faces = np.asarray(mesh.triangles, dtype=np.int64)
    if texture is not None:
        uv = np.asarray(mesh.triangle_uvs, dtype=np.float64).reshape(-1, 2)
        vertices = np.asarray(mesh.vertices, dtype=np.float64)[faces].reshape(-1, 3)
        split_faces = np.arange(len(vertices), dtype=np.int64).reshape(-1, 3)
        material = trimesh.visual.material.PBRMaterial(
            name=name,
            baseColorTexture=Image.fromarray(np.asarray(texture)),
            metallicFactor=0.05,
            roughnessFactor=0.3,
            alphaMode=alpha_mode,
        )
        visual = trimesh.visual.texture.TextureVisuals(uv=uv, material=material)
        return trimesh.Trimesh(vertices=vertices, faces=split_faces, visual=visual, process=False)

    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    colors = np.asarray(mesh.vertex_colors, dtype=np.float64)
    visual = trimesh.visual.ColorVisuals(vertex_colors=np.column_stack((
        np.uint8(np.clip(colors * 255, 0, 255)),
        np.full(len(colors), 255, dtype=np.uint8))))
    return trimesh.Trimesh(vertices=vertices, faces=faces, visual=visual, process=False)


# Rotations taking the native sign up (+Z, front facing -Y) to the chosen up axis.
UP_AXIS_ROTATIONS = {
    "X": ((0, 0, 1), (0, 1, 0), (-1, 0, 0)),
    "Y": ((1, 0, 0), (0, 0, 1), (0, -1, 0)),
    "Z": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    "-X": ((0, 0, -1), (0, 1, 0), (1, 0, 0)),
    "-Y": ((1, 0, 0), (0, 0, -1), (0, 1, 0)),
    "-Z": ((1, 0, 0), (0, -1, 0), (0, 0, -1)),
}


def export_sign_glb(path, image, outline, depth, width_mm, height_mm, show_bolts=True, up_axis="Z"):
    """Export one mesh object with separate material primitives for all sign parts."""
    import trimesh

    front, back, sides, texture = create_extruded_meshes(
        image, outline, depth=depth, width_mm=width_mm, height_mm=height_mm)
    scene = trimesh.Scene()
    scene.add_geometry(_to_trimesh(front, "Reflective Sign Face", texture), node_name="sign-front")
    scene.add_geometry(_to_trimesh(back, "White Sign Back"), node_name="sign-back")
    scene.add_geometry(_to_trimesh(sides, "White Sign Edge"), node_name="sign-sides")
    if show_bolts:
        bolts, bolt_texture = create_pole_bolts(width_mm, height_mm, depth)
        scene.add_geometry(_to_trimesh(bolts, "Pole Bolt", bolt_texture, alpha_mode="BLEND"),
                           node_name="pole-bolts")
    transform = np.eye(4)
    transform[:3, :3] = UP_AXIS_ROTATIONS[up_axis]
    for geometry in scene.geometry.values():
        geometry.apply_transform(transform)

    def combine_sign_parts(tree):
        primitives = [primitive for mesh in tree["meshes"] for primitive in mesh["primitives"]]
        tree["meshes"] = [{"name": "Sign", "primitives": primitives}]
        tree["nodes"] = [{"name": "Sign", "mesh": 0}]
        tree["scenes"] = [{"nodes": [0]}]

    scene.export(path, file_type="glb", tree_postprocessor=combine_sign_parts)
    return path