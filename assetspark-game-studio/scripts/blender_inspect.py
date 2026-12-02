"""Inspect evaluated Blender meshes and optionally export a static WebGL preview."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

import bpy
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[1]
PIL_PYTHON = Path(os.environ.get("ASSETSPARK_PYTHON") or sys.executable)


def workspace_output(value):
    path = Path(value).resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError(f"Output must be in {ROOT}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def load_scene(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    suffix = path.suffix.lower()
    if suffix == ".blend":
        bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False, use_scripts=False)
    elif suffix == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(path), use_image_search=False)
    elif suffix in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=str(path))
    else:
        raise ValueError(f"Unsupported mesh format {suffix}")
    bpy.context.view_layer.update()


def inspect(objects):
    scene = bpy.context.scene
    depsgraph = bpy.context.evaluated_depsgraph_get()
    minimum, maximum = np.full(3, np.inf), np.full(3, -np.inf)
    slots, uvs, material_names = {}, {}, set()
    unassigned = nonuniform = custom = False
    triangles = vertices = degenerate = 0
    for obj in objects:
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            mesh.calc_loop_triangles()
            triangles += len(mesh.loop_triangles)
            vertices += len(mesh.vertices)
            points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", points)
            matrix = np.asarray(evaluated.matrix_world)
            world = points.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
            if len(world):
                minimum = np.minimum(minimum, world.min(axis=0))
                maximum = np.maximum(maximum, world.max(axis=0))
            area = np.empty(len(mesh.polygons), dtype=np.float32)
            mesh.polygons.foreach_get("area", area)
            degenerate += int(np.count_nonzero(area <= 1e-12))
            scale = np.asarray(evaluated.matrix_world.to_scale())
            nonuniform |= not np.allclose(abs(scale), abs(scale[0]), rtol=1e-5, atol=1e-6)
            custom |= mesh.has_custom_normals
            mats = [slot.material.name if slot.material else None for slot in evaluated.material_slots]
            slots[obj.name] = len(mats)
            material_names.update(name for name in mats if name)
            indices = np.empty(len(mesh.polygons), dtype=np.int32)
            mesh.polygons.foreach_get("material_index", indices)
            unassigned |= None in mats or bool(len(indices) and indices.max() >= len(mats))
            uvs[obj.name] = [uv.name for uv in mesh.uv_layers]
        finally:
            evaluated.to_mesh_clear()
    if not vertices:
        raise ValueError("Scene has no mesh vertices")
    uv_names = sorted({name for names in uvs.values() for name in names})
    return {
        "blender_version": bpy.app.version_string, "object_count": len(objects),
        "mesh_names": [obj.name for obj in objects], "total_vertices": vertices,
        "total_triangles": triangles, "source_triangles": triangles,
        "material_slots": {"unique_names": sorted(material_names), "per_mesh": slots,
                           "has_unassigned": bool(unassigned)},
        "uv_layers": {"count": len(uv_names), "names": uv_names, "per_mesh": uvs,
                      "has_missing_uv": any(not names for names in uvs.values())},
        "world_bbox_m": ((maximum - minimum) * scene.unit_settings.scale_length).tolist(),
        "has_non_uniform_scale": bool(nonuniform), "degenerate_faces_count": degenerate,
        "has_normals_custom": bool(custom),
    }, Vector((minimum + maximum) / 2), max(float(np.linalg.norm(maximum - minimum)) / 2, 0.0001)


def glb_triangles(path):
    with path.open("rb") as stream:
        magic, version, length, chunk_len, kind = struct.unpack("<4sIIII", stream.read(20))
        if (magic, version, length, kind) != (b"glTF", 2, path.stat().st_size, 0x4E4F534A):
            raise ValueError("Invalid GLB header")
        doc = json.loads(stream.read(chunk_len))
    count = 0
    for node in doc["nodes"]:
        if "mesh" not in node:
            continue
        for primitive in doc["meshes"][node["mesh"]]["primitives"]:
            accessor = primitive.get("indices", primitive["attributes"]["POSITION"])
            elements = doc["accessors"][accessor]["count"]
            mode = primitive.get("mode", 4)
            count += elements // 3 if mode == 4 else max(elements - 2, 0) if mode in (5, 6) else 0
    return count


def export_preview(path, objects, limit, source_count):
    # Use evaluated static meshes for predictable preview budgets, including skinned inputs.
    collection = bpy.context.scene.collection
    depsgraph = bpy.context.evaluated_depsgraph_get()
    previews = []
    for obj in objects:
        evaluated = obj.evaluated_get(depsgraph)
        data = bpy.data.meshes.new_from_object(evaluated, preserve_all_data_layers=True, depsgraph=depsgraph)
        preview = bpy.data.objects.new(obj.name + "_preview", data)
        collection.objects.link(preview)
        preview.matrix_world = obj.matrix_world.copy()
        for i, slot in enumerate(obj.material_slots):
            if slot.link == "OBJECT" and i < len(data.materials):
                data.materials[i] = slot.material
        previews.append(preview)
    removed_images = []
    for mat in bpy.data.materials:
        if mat.use_nodes:
            for node in list(mat.node_tree.nodes):
                if node.type == "TEX_IMAGE" and node.image and not node.image.packed_file:
                    source = Path(bpy.path.abspath(node.image.filepath, library=node.image.library))
                    if node.image.source == "FILE" and not source.is_file():
                        removed_images.append(node.image.name)
                        mat.node_tree.nodes.remove(node)
    ratio = min(1., limit / source_count) if limit and source_count else 1.
    modifiers = []
    if ratio < 1.:
        for obj in previews:
            mod = obj.modifiers.new("Preview triangle budget", "DECIMATE")
            mod.ratio = ratio
            modifiers.append(mod)
    bpy.ops.object.select_all(action="DESELECT")
    for obj in previews:
        obj.select_set(True)
    # Check the actual serialized primitives, since collapse and triangulation can round up.
    for attempt in range(5):
        bpy.context.view_layer.update()
        bpy.ops.export_scene.gltf(filepath=str(path), export_format="GLB", use_selection=True,
                                  export_apply=True, export_animations=False, export_cameras=False,
                                  export_lights=False)
        actual = glb_triangles(path)
        if not limit or actual <= limit:
            break
        if not modifiers:
            raise ValueError(f"Export unexpectedly exceeded budget ({actual} > {limit})")
        ratio *= 0.985 * limit / actual
        for mod in modifiers:
            mod.ratio = ratio
    else:
        raise ValueError(f"Could not reach budget {limit} (serialized {actual} triangles)")
    for obj in previews:
        bpy.data.objects.remove(obj, do_unlink=True)
    return actual, sorted(set(removed_images))


def render_sheet(output, center, radius, objects):
    start = time.perf_counter()
    scene = bpy.context.scene
    for obj in scene.objects:
        obj.hide_render = obj not in objects
        if obj in objects:
            obj.hide_viewport = False
            obj.hide_set(False)
    scene.render.engine = "BLENDER_WORKBENCH"
    shading = scene.display.shading
    shading.light = "STUDIO"
    shading.color_type = "MATERIAL"
    shading.background_type = "WORLD"
    if not scene.world:
        scene.world = bpy.data.worlds.new("Inspection background")
    scene.world.color = (0.035, 0.045, 0.06)
    shading.show_shadows = True
    scene.display.render_aa = "FXAA"
    scene.render.film_transparent = False
    scene.render.use_sequencer = False
    scene.render.use_compositing = False
    scene.render.resolution_x = scene.render.resolution_y = 384
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    camera = bpy.data.cameras.new("Inspection camera")
    cam = bpy.data.objects.new(camera.name, camera)
    scene.collection.objects.link(cam)
    scene.camera = cam
    camera.clip_start = radius * .001
    camera.clip_end = radius * 12
    camera.ortho_scale = radius * 2.12
    angles = [("FRONT", (0, -1, 0)), ("SIDE", (1, 0, 0)), ("TOP", (0, 0, 1)),
              ("PERSPECTIVE", (1, -1.35, .85))]
    with tempfile.TemporaryDirectory(dir=output.parent) as temp_dir:
        tiles = []
        for label, direction in angles:
            axis = Vector(direction).normalized()
            camera.type = "PERSP" if label == "PERSPECTIVE" else "ORTHO"
            camera.lens = 46
            cam.location = center + axis * radius * 3.2
            cam.rotation_euler = (-axis).to_track_quat("-Z", "Y").to_euler()
            tile = Path(temp_dir) / (label + ".png")
            scene.render.filepath = str(tile)
            bpy.ops.render.render(write_still=True)
            tiles.append(str(tile))
        # Official Blender builds do not guarantee Pillow. Use the specified host Python.
        compositor = """
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
sheet = Image.new('RGB', (768, 768))
for i, filename in enumerate(sys.argv[2:]):
    with Image.open(filename) as tile:
        tile = tile.convert('RGB')
        draw = ImageDraw.Draw(tile)
        draw.rectangle((0, 352, 383, 383), fill='#101923')
        label = Image.new('RGB', (150, 14), '#101923')
        ImageDraw.Draw(label).text((1, 1), Path(filename).stem, fill='#eff8ff')
        tile.paste(label.resize((210, 20), Image.Resampling.NEAREST), (12, 358))
        sheet.paste(tile, (384 * (i % 2), 384 * (i // 2)))
sheet.save(sys.argv[1])
"""
        staged = Path(temp_dir) / "sheet.png"
        subprocess.run([str(PIL_PYTHON), "-B", "-c", compositor, str(staged), *tiles], check=True)
        os.replace(staged, output)
    return time.perf_counter() - start


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--report-json", type=workspace_output, required=True)
    parser.add_argument("--export-glb", type=workspace_output)
    parser.add_argument("--max-tris", type=int)
    parser.add_argument("--render-multiview", type=workspace_output)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    if args.max_tris is not None and args.max_tris <= 0:
        parser.error("--max-tris must be positive")
    source = args.input.resolve(strict=True)
    load_scene(source)
    objects = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    report, center, radius = inspect(objects)
    report["source_path"] = str(source)
    if args.export_glb:
        with tempfile.TemporaryDirectory(dir=args.export_glb.parent) as tmp:
            path = Path(tmp) / args.export_glb.name
            count, missing = export_preview(path, objects, args.max_tris, report["total_triangles"])
            os.replace(path, args.export_glb)
        report.update(exported_preview_triangles=count, exported_glb=str(args.export_glb),
                      removed_missing_image_nodes=missing, max_tris=args.max_tris)
    if args.render_multiview:
        report["render_seconds"] = render_sheet(args.render_multiview, center, radius, objects)
        report["multiview_path"] = str(args.render_multiview)
    if args.export_glb:
        digest = hashlib.sha256()
        with args.export_glb.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        load_scene(args.export_glb)
        exported_objects = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
        preview, _, _ = inspect(exported_objects)
        if preview["total_triangles"] != count:
            raise ValueError("Re-imported preview disagrees with serialized triangle count")
        report.update(preview_sha256=digest.hexdigest(), preview_telemetry=preview)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.report_json.parent,
                                     delete=False) as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    os.replace(stream.name, args.report_json)


if __name__ == "__main__":
    main()
