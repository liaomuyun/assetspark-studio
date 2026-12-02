"""Local manifest, evidence-based game asset gates, and production canvas."""
import hashlib
import json
import os
import shutil
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from threading import RLock, local
from typing import Dict, Optional

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT.parent / "spark-core"))
from spark_core import (AssetValidatorRegistry, ControlledVocab, GateCheck, GateReport,
                        ProjectManifest, create_annotation_packet, load_canvas, save_canvas,
                        sha256_file)
from . import ta_compute as ta

ASSETSPARK_VOCAB = ControlledVocab({
    "asset_type": ["foliage_rgba", "pbr_texture", "mesh_3d", "layered_psd", "render_proof"],
    "engine_target": ["ue5", "unity_urp", "cross_engine"],
    "material_slot": ["leaves", "bark", "hard_surface", "character", "environment"],
    "series": ["island_tree_02", "treasure_chest", "pbr_qa", "auto_psd", "courtyard_pcg"],
    "qa_state": ["PASS", "WARN", "BLOCKED", "UNVERIFIED"],
})
PAIRS = [
    ("pbr_qa/sample_foliage_unpadded_rgba.png", "pbr_qa/foliage_unpadded_repaired.png"),
    ("foliage/macro_round1_halo.png", "foliage/macro_round2_healed.png"),
    ("foliage/hero_v1_spring.png", "foliage/hero_v2_autumn.png"),
    ("pbr_qa/sample_normal_corrupt.png", "pbr_qa/normal_corrupt_repaired.png"),
    ("pbr_qa/sample_roughness_clipped.png", "pbr_qa/roughness_clipped_repaired.png"),
    ("pbr_qa/sample_albedo_energy_bad.png", "pbr_qa/albedo_energy_bad_repaired.png"),
    ("auto_psd/char_dark_ui_raw.png", "auto_psd/char_dark_ui_defringed.png"),
]
LOCK = RLock()
TRANSACTIONS = local()


@contextmanager
def transaction(data_dir):
    """Serialize manifest read/modify/write across HTTP threads and stdio processes."""
    data_dir = data_dir.resolve()
    held = getattr(TRANSACTIONS, "held", set())
    if data_dir in held:
        yield
        return
    data_dir.mkdir(parents=True, exist_ok=True)
    with LOCK, (data_dir / ".manifest.lock").open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            deadline = time.monotonic() + 180
            while True:
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(.1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        TRANSACTIONS.held = held | {data_dir}
        try:
            yield
        finally:
            TRANSACTIONS.held = held


def classify(path):
    group, name = path.parts[0], path.name.lower()
    series, slot = {
        "foliage": ("island_tree_02", "leaves"), "pbr_qa": ("pbr_qa", "environment"),
        "crate": ("treasure_chest", "hard_surface"), "auto_psd": ("auto_psd", "character"),
        "models": ("courtyard_pcg", "environment"),
    }[group]
    kind = "render_proof"
    if path.suffix.lower() == ".glb":
        kind = "mesh_3d"
        if "chest" in name:
            series, slot = "treasure_chest", "hard_surface"
        elif "tree" in name:
            series, slot = "island_tree_02", "bark"
    elif path.suffix.lower() == ".psd":
        kind = "layered_psd"
    elif group == "pbr_qa" and "foliage" in name:
        kind, slot = "foliage_rgba", "leaves"
    elif group == "pbr_qa" or name.startswith("tex_"):
        kind = "pbr_texture"
    return dict(asset_type=[kind], series=[series], material_slot=[slot],
                engine_target=["cross_engine"], qa_state=["UNVERIFIED"])


def _manifest(assets_dir, data_dir, force=False):
    manifest = ProjectManifest(assets_dir, data_dir.resolve() / "manifest.json", ASSETSPARK_VOCAB)
    if manifest.manifest_path.exists() and not force:
        return manifest.load()
    if manifest.manifest_path.exists():
        previous = manifest.load().search(limit=100000)
        manifest = ProjectManifest(assets_dir, manifest.manifest_path, ASSETSPARK_VOCAB)
    else:
        previous = []
    pairs = dict(PAIRS + [(b, a) for a, b in PAIRS])
    for group in ("foliage", "pbr_qa", "crate", "auto_psd", "models"):
        for path in sorted((assets_dir / group).glob("*")):
            if path.suffix.lower() not in (".png", ".psd", ".glb"):
                continue
            rel = path.relative_to(assets_dir)
            key = rel.as_posix()
            preview = "/assets/" + key
            meta = {}
            if path.suffix == ".glb":
                audit = data_dir / "blender_audits" / (path.stem + ".json")
                if audit.exists():
                    meta = json.loads(audit.read_text(encoding="utf-8"))
                preview = "/assets/multiview/" + path.stem + "_4view.png"
            elif path.suffix == ".psd":
                preview = "/assets/auto_psd/char_input_portrait.png"
            manifest.upsert_asset(key, tags=classify(rel), preview_url=preview, metadata=meta,
                                  provenance={"source": "ai_ta_pipelines" if group=="models" else "forgecanvas-ai-ta",
                                              "script": "scripts/stage_real_assets.py"},
                                  compare_pair_id=pairs.get(key),
                                  version="V2" if key in dict(PAIRS).values() else "V1")
    for row in previous:
        if row["asset_id"].startswith(("repairs/", "uploads/")) and (assets_dir / row["asset_id"]).is_file():
            manifest.upsert_asset(row["asset_id"], **{k:row[k] for k in (
                "tags","preview_url","metadata","provenance","compare_pair_id","version")})
    manifest.save()
    return manifest


def build_or_load_manifest(assets_dir: Path, data_dir: Path, force_rebuild: bool = False):
    with transaction(data_dir):
        return _manifest(assets_dir, data_dir, force_rebuild)


def resolve_asset(assets_dir, manifest, asset_id):
    row = manifest.get(asset_id)
    if not row:
        raise ValueError(f"Unknown asset: {asset_id}")
    path = (assets_dir / row["asset_id"]).resolve()
    path.relative_to(assets_dir.resolve())
    if not path.is_file():
        raise FileNotFoundError(path)
    return row, path


def check(name, ok, value, failure="FAIL"):
    return GateCheck(name, "PASS" if ok else failure, str(value))


def inspect(assets_dir, data_dir, row, path, params, asset_id):
    kind = row["tags"]["asset_type"][0]
    out = data_dir / "diagnostics" / row["sha256"][:16]
    if kind == "foliage_rgba":
        with Image.open(path) as image:
            arr = np.array(image.convert("RGBA"))
        metrics = ta.measure_rgba_mip_halo(arr)
        h, w = arr.shape[:2]
        metrics["pot_ok"] = ta.is_pot(w) and ta.is_pot(h)
        checks = [check("POT", metrics["pot_ok"], f"{w} × {h}", "FAIL" if params.get("enforce_pot") else "WARN"),
                  check("Alpha noise specks", metrics["alpha_noise_specks"] == 0,
                        metrics["alpha_noise_specks"], "WARN")]
        for level in (0,2,4):
            delta = metrics[f"mip{level}_edge_delta"]
            checks.append(check(f"Mip{level} white halo", delta <= params["halo_max"], f"{delta:.6f} ≤ {params['halo_max']}"))
        metrics["alpha_sha256"] = hashlib.sha256(arr[...,3].tobytes()).hexdigest()
        if row["provenance"].get("script") == "backend/ta_compute.py":
            source = (assets_dir / row["provenance"]["source"]).resolve()
            source.relative_to(assets_dir.resolve())
            with Image.open(source) as original:
                alpha_before = original.convert("RGBA").getchannel("A").tobytes()
            before = hashlib.sha256(alpha_before).hexdigest()
            identical = before == metrics["alpha_sha256"]
            metrics.update(alpha_sha_before=before,alpha_sha_after=metrics["alpha_sha256"],
                           alpha_byte_identical=identical)
            checks.append(check("Alpha SHA-256",identical,metrics["alpha_sha256"]))
        return GateReport(checks, metrics, auto_fixable=any(c.status=="FAIL" and "halo" in c.name for c in checks))
    if kind == "pbr_texture":
        report = ta.run_pbr_texture_audit(path, out, params.get("map_type", "auto"), policy=params)
        return GateReport([GateCheck(**c) for c in report["checks"]],
                          dict(report["metrics"], map_type=report["map_type"], heatmap_url=report["heatmap_url"]),
                          auto_fixable=any(c['status'] == 'FAIL' and c['name'] != 'POT' for c in report['checks']))
    if kind == "mesh_3d":
        cached = data_dir / "blender_audits" / (path.stem + ".json")
        audit = row.get("metadata") or (json.loads(cached.read_text(encoding="utf-8")) if cached.exists() else {})
        if params.get("live_blender") or sha256_file(path) not in (audit.get("source_sha256"), audit.get("preview_sha256")):
            mesh = ta.run_blender_mesh_inspect(path, out, bool(params.get("render_multiview")))
        else:
            mesh = audit if audit.get("source_sha256") == row["sha256"] else audit.get("preview_telemetry") or audit
        tris = mesh["total_triangles"]
        materials = mesh["material_slots"]
        uv_names = ", ".join(mesh["uv_layers"]["names"]) or "none"
        mat_names = ", ".join(materials["unique_names"]) or "none"
        bx, by, bz = mesh["world_bbox_m"]
        checks = [check("Triangle budget", tris <= params["tri_budget"], f"{tris:,} / {params['tri_budget']:,}"),
                  check("Preview triangles", tris <= 50000, f"{tris:,} tris", "WARN"),
                  check("UV layers", not mesh["uv_layers"]["has_missing_uv"], uv_names),
                  check("Material slots", bool(materials["unique_names"]) and not materials["has_unassigned"], f"{len(materials['unique_names'])} slots: {mat_names}"),
                  check("Degenerate faces", mesh["degenerate_faces_count"] == 0, mesh["degenerate_faces_count"]),
                  check("World bounds (m)", all(np.isfinite(v) and v > 0 for v in mesh["world_bbox_m"]), f"{bx:.2f} × {by:.2f} × {bz:.2f} m")]
        return GateReport(checks, mesh)
    if kind == "layered_psd":
        with path.open("rb") as stream:
            header = stream.read(26)
        proofs = [p.name for p in path.parent.glob("char_*.png") if p.stat().st_size]
        return GateReport([check("8BPS", header[:4] == b"8BPS", header[:4].hex()),
                           check("PSD bytes", path.stat().st_size > 26, path.stat().st_size),
                           check("Sibling proof PNGs", bool(proofs), ", ".join(proofs) or "No sibling proof PNGs", "WARN")], {"proofs": proofs})
    with Image.open(path) as image:
        image.verify()
    with Image.open(path) as image:
        a = np.array(image.convert("RGBA"), dtype=np.float32)
    rgb = a[:,:,:3] * a[:,:,3:] / 255 + np.array([11,16,24]) * (1-a[:,:,3:]/255)
    border = np.concatenate((rgb[0],rgb[-1],rgb[:,0],rgb[:,-1]))
    contrast = float(np.abs(border - [11,16,24]).mean()/255)
    h, w = a.shape[:2]
    return GateReport([GateCheck("Image integrity","PASS",image.format),
                       check("Resolution", min(w,h)>0, f"{w} × {h}"),
                       check("POT", ta.is_pot(w) and ta.is_pot(h), f"{w} × {h}", "FAIL" if params.get("enforce_pot") else "WARN"),
                       check("Dark background edge contrast", contrast > .02, f"{contrast:.4f}", "WARN")],
                      {"width":w,"height":h,"dark_bg_edge_contrast":contrast})


REGISTRY = AssetValidatorRegistry()
REGISTRY.register("validate_asset", inspect, domain="game")


def persist_gate(manifest, row, report):
    status = report["gate_status"]
    manifest.upsert_asset(row["asset_id"], tags=dict(row["tags"], qa_state=[status]))
    manifest.update_gate_status(row["asset_id"], status, {
        k: report[k] for k in ("checks","metrics","gate_status","passed_count","warn_count","failed_count")
    })


def gate_policy(params=None):
    result = dict(erode_px=2, halo_max=.08, enforce_pot=False, tri_budget=120000)
    result.update(params or {})
    for key, low, high in (("erode_px", 1, 8), ("tri_budget", 1, sys.maxsize)):
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError(f"Invalid {key}")
    if type(result["halo_max"]) not in (int, float) or not .02 <= result["halo_max"] <= .25:
        raise ValueError("Invalid halo_max")
    if type(result["enforce_pot"]) is not bool:
        raise ValueError("Expected boolean enforce_pot")
    return result


def validate_game_asset(assets_dir: Path, data_dir: Path, asset_id: str, auto_fix: bool = False,
                        params: Optional[Dict] = None) -> Dict:
    params = gate_policy(params)
    with transaction(data_dir):
        manifest = _manifest(assets_dir, data_dir)
        row, path = resolve_asset(assets_dir, manifest, asset_id)

        def run(record, file):
            return REGISTRY.run("validate_asset", assets_dir=assets_dir, data_dir=data_dir,
                                row=record, path=file, params=params, asset_id=record["asset_id"])

        original = run(row, path)
        persist_gate(manifest, row, original)
        manifest.save()
        if not auto_fix or not original["auto_fixable"] or original["gate_status"] != "BLOCKED":
            return original
        repairs = data_dir / "repairs" / hashlib.sha256((asset_id + json.dumps(params, sort_keys=True)).encode()).hexdigest()[:20]
        if row["tags"]["asset_type"] == ["foliage_rgba"]:
            result = ta.run_foliage_voronoi_repair(path, repairs, params.get("erode_px",2))
        else:
            params["map_type"] = original["metrics"]["map_type"]
            result = ta.run_pbr_texture_audit(path, repairs, params["map_type"], auto_fix=True)
        repaired = Path(result["repaired_path"])
        rel = repaired.relative_to(data_dir).as_posix()
        alias = assets_dir / rel
        alias.parent.mkdir(parents=True, exist_ok=True)
        if repaired != alias:
            temp = alias.with_name(uuid.uuid4().hex + ".tmp")
            try:
                try:
                    os.link(repaired, temp)
                except OSError:
                    shutil.copyfile(repaired, temp)
                os.replace(temp, alias)
            finally:
                temp.unlink(missing_ok=True)
        new = manifest.upsert_asset(rel, tags=row["tags"], version="V2",
                                    preview_url=ta._url(repaired), compare_pair_id=asset_id,
                                    provenance={"source":asset_id, "params":params, "script":"backend/ta_compute.py"})
        manifest.upsert_asset(asset_id, compare_pair_id=rel)
        report = run(new, alias)
        report.update(auto_fixed=True, repaired_asset=rel, before_url=row["preview_url"],
                      after_url=new["preview_url"], before_metrics=original["metrics"])
        persist_gate(manifest,new,report)
        manifest.save()
        return report


def get_or_init_canvas(data_dir: Path):
    path = data_dir / "assetspark_pipeline.canvas"
    if path.exists():
        return load_canvas(path)
    nodes = []
    sources = [
        ("node_foliage_src","Unpadded foliage RGBA",PAIRS[0][0]),
        ("node_pbr_src","Corrupt tangent normal",PAIRS[3][0]),
        ("node_tree_3d","Island tree · LOD1","models/island_tree_02.glb"),
        ("node_chest_3d","Treasure chest · PBR","models/treasure_chest_pbr.glb"),
    ]
    actions = [
        ("node_validate_gate","Mandatory gate · validate_asset","validate_asset"),
        ("node_voronoi_repair","Voronoi / PBR auto-repair","repair_asset"),
        ("node_multiview_mcp","Multi-view QA / MCP export","multiview"),
    ]
    for i,(key,label,binding) in enumerate(sources + actions):
        source = i < len(sources)
        nodes.append(dict(id=key,type="text",text=label,label=label,x=0 if source else 330*(i-3),
                          y=i*130 if source else 170,width=260,height=90,color="4" if source else "5",
                          spark={"asset_id":binding} if source else {"action":binding}))
    links = [(n[0],actions[0][0]) for n in sources] + [(actions[i][0],actions[i+1][0]) for i in range(2)]
    return save_studio_canvas(data_dir,dict(nodes=nodes,edges=[
        dict(id=f"edge_{i}",fromNode=a,toNode=b,fromSide="right",toSide="left") for i,(a,b) in enumerate(links)
    ],sparkMeta=dict(workspace="AssetSpark Studio",version=1,activeContextId=sources[0][0])))


def save_studio_canvas(data_dir: Path, data: Dict):
    return save_canvas(data_dir / "assetspark_pipeline.canvas", data)


def create_studio_annotation(data_dir: Path, payload: Dict):
    args = {k:payload[k] for k in ("asset_id","asset_version","annotations","image_b64","image_path",
                                   "media_kind","camera_pose","target_action","note") if k in payload}
    args.setdefault("asset_version","V1")
    if args.get("media_kind","2d") not in ("2d","3d"):
        raise ValueError("Expected 2d or 3d")
    if "image_path" in args:
        path = Path(args["image_path"]).resolve()
        if not any(path.is_relative_to(p.resolve()) for p in (data_dir, ROOT/"public"/"assets")):
            raise ValueError("Expected a staged frame")
        args["image_path"] = path
    packet = create_annotation_packet(data_dir / "annotations", **args)
    packet["annotated_url"] = ta._url(Path(packet["annotated_path"]))
    pointer = _annotation_pointer(data_dir, packet["asset_id"])
    tmp = pointer.with_name(uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_text(Path(packet["directive_path"]).name, encoding="utf-8")
        os.replace(tmp, pointer)
    finally:
        tmp.unlink(missing_ok=True)
    return packet


def _annotation_pointer(data_dir, asset_id):
    key = hashlib.sha256(asset_id.encode("utf-8")).hexdigest()
    return data_dir / "annotations" / (".latest_" + key)


def latest_annotation(data_dir, asset_id):
    pointer = _annotation_pointer(data_dir, asset_id)
    if not pointer.is_file():
        return None
    name = pointer.read_text(encoding="utf-8")
    if not name.startswith("ann_") or not name.endswith("_directive.json") or Path(name).name != name:
        raise ValueError("Invalid annotation reference")
    packet = json.loads((pointer.parent / name).read_text(encoding="utf-8"))
    packet["annotated_url"] = ta._url(Path(packet["annotated_path"]))
    return packet


def library_store(data_dir, workspace):
    from spark_core.library import WorkspaceLibraryStore
    return WorkspaceLibraryStore(data_dir / ("library_" + workspace.replace(":", "-") + ".json"))
