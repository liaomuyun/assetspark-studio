"""Stage the curated original files and build audited local WebGL previews."""
import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "public" / "assets"
def _resolve_blender() -> Path:
    env_path = os.environ.get("BLENDER_EXE") or os.environ.get("ASSETSPARK_BLENDER")
    if env_path:
        return Path(env_path)
    found = shutil.which("blender")
    if found:
        return Path(found)
    return Path("blender")


BLENDER = _resolve_blender()
FILES = {
    "foliage": """hero_v1_spring.png hero_v2_autumn.png hero_v3_crimson.png hero_round1_halo.png
        macro_round1_halo.png macro_round2_healed.png ue53_tree_spring.png ue53_tree_autumn.png
        hero_wire_topology.png buf_material_id.png""".split(),
    "pbr_qa": """sample_foliage_unpadded_rgba.png foliage_unpadded_repaired.png sample_normal_corrupt.png
        normal_corrupt_repaired.png sample_normal_opengl_yflip.png sample_normal_bc5_xy_only.png
        sample_roughness_clipped.png roughness_clipped_repaired.png sample_albedo_energy_bad.png
        albedo_energy_bad_repaired.png""".split(),
    "crate": """crate-hero-01.png crate-hero-03.png crate-uv1.png tex_normal.png tex_02_basecolor.png
        tex_02_orm.png""".split(),
    "auto_psd": """char_input_portrait.png char_dark_ui_raw.png char_dark_ui_defringed.png
        game_2d_character_split.psd wuxia_input_concept.png""".split(),
}
MODELS = {
    "treasure_chest_pbr": ("ai02_treasure_chest_pbr/baked/treasure_chest_dualuv.fbx",
                           "ai02_treasure_chest_pbr/raw/treasure_chest_2k.blend"),
    "island_tree_02": ("ai03_foliage_season_qa/baked/island_tree_02_lod1.fbx",
                       "ai03_foliage_season_qa/raw/island_tree_02_2k.blend"),
    "courtyard_fern": ("ai04_arch_pcg_courtyard/baked/ue53_assets/SM_Courtyard_Fern.fbx",
                       "ai02_anime_agent_npr/raw/Seed-san.glb"),
}


def blender_env():
    runtime = ROOT / "data" / ".blender-runtime"
    env = dict(os.environ)
    env.setdefault("ASSETSPARK_PYTHON", sys.executable)
    for key, subdir in {
        "TEMP": "temp", "TMP": "temp", "TMPDIR": "temp", "BLENDER_USER_RESOURCES": "user",
        "BLENDER_USER_CONFIG": "user/config", "BLENDER_USER_DATAFILES": "user/datafiles",
        "LOCALAPPDATA": "local", "APPDATA": "roaming", "XDG_CACHE_HOME": "cache",
        "CUDA_CACHE_PATH": "cuda", "__GL_SHADER_DISK_CACHE_PATH": "shaders",
    }.items():
        path = runtime / subdir
        path.mkdir(parents=True, exist_ok=True)
        env[key] = str(path)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def source_roots(override, repo, suffix=""):
    if override:
        return [override.resolve()]
    return [ROOT / "sources" / repo / suffix, ROOT.parent / repo / suffix]


def original(roots, relatives):
    errors = []
    for relative in relatives:
        for base in roots:
            path = base / relative
            try:
                size = path.stat().st_size
                if size <= 0 or path.name == "Seed-san.glb" and size >= 12_000_000:
                    errors.append(f"{path} (ineligible size {size})")
                    continue
                return path
            except OSError as error:
                errors.append(f"{path} ({error.strerror})")
    raise FileNotFoundError(" | ".join(errors))


def stage_texture(roots, folder, name):
    source = original(roots, [Path(folder) / name])
    target = ASSETS / folder / name
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        copy = Path(temp) / name
        shutil.copyfile(source, copy)
        if name.lower().endswith(".psd"):
            with copy.open("rb") as f:
                if f.read(4) != b"8BPS":
                    raise ValueError(f"Invalid PSD signature: {source}")
        else:
            with Image.open(copy) as image:
                image.verify()
        os.replace(copy, target)


def stage_mesh(roots, name, candidates):
    source = original(roots, candidates)
    glb = ASSETS / "models" / f"{name}.glb"
    sheet = ASSETS / "multiview" / f"{name}_4view.png"
    report_file = ROOT / "data" / "blender_audits" / f"{name}.json"
    env = blender_env()
    with tempfile.TemporaryDirectory(dir=env["TMP"]) as temp_dir:
        temp = Path(temp_dir)
        model_tmp, sheet_tmp, audit_tmp = (temp / item.name for item in (glb, sheet, report_file))
        args = [str(BLENDER), "--background", "--factory-startup", "--disable-autoexec",
                "--python-exit-code", "1", "--python", str(ROOT / "scripts" / "blender_inspect.py"),
                "--", "--input", str(source), "--report-json", str(audit_tmp),
                "--render-multiview", str(sheet_tmp), "--export-glb", str(model_tmp)]
        if name == "island_tree_02":
            args.extend(["--max-tris", "45000"])
        subprocess.run(args, cwd=ROOT, env=env, timeout=180, check=True)
        report = json.loads(audit_tmp.read_text(encoding="utf-8"))
        with model_tmp.open("rb") as stream:
            magic, version, size = struct.unpack("<4sII", stream.read(12))
        if (magic, version, size) != (b"glTF", 2, model_tmp.stat().st_size) or report["exported_preview_triangles"] < 1:
            raise ValueError(f"Unusable preview: {glb}")
        with Image.open(sheet_tmp) as image:
            if image.size != (768, 768):
                raise ValueError(f"Incorrect contact sheet size: {sheet}")
            image.verify()
        report.update(exported_glb=str(glb), multiview_path=str(sheet))
        audit_tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        for staged, final in ((model_tmp, glb), (sheet_tmp, sheet), (audit_tmp, report_file)):
            final.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged, final)
    print(f"{name}: {report['source_triangles']} source / {report['exported_preview_triangles']} exported tris, "
          f"{size} bytes, {report['render_seconds']:.2f}s render")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--texture-source", type=Path, help="Alternate original public/assets root")
    parser.add_argument("--mesh-source", type=Path, help="Alternate original ai_ta_pipelines root")
    args = parser.parse_args()
    textures = source_roots(args.texture_source, "forgecanvas-ai-ta", "public/assets")
    meshes = source_roots(args.mesh_source, "ai_ta_pipelines")
    failures = []
    count = 0
    for folder, names in FILES.items():
        for name in names:
            try:
                stage_texture(textures, folder, name)
                count += 1
            except (OSError, ValueError) as error:
                failures.append(str(error))
    processed = 0
    for name, candidates in MODELS.items():
        try:
            stage_mesh(meshes, name, candidates)
            processed += 1
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            failures.append(str(error))
    print(f"Verified {count}/{sum(map(len, FILES.values()))} image/PSD files and {processed}/{len(MODELS)} model/audit/sheet sets.")
    if failures:
        raise SystemExit("\n".join(failures))
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
    from backend.studio_engine import build_or_load_manifest
    build_or_load_manifest(ASSETS, ROOT / "data", force_rebuild=True)


if __name__ == "__main__":
    main()
