"""Deterministic pixel diagnostics. Color and alpha inputs use straight 8-bit RGBA."""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict
from urllib.parse import quote

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps
from scipy.ndimage import distance_transform_edt

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT.parent / "spark-core"))
from spark_core import aggregate_audit_report

def _resolve_blender() -> Path:
    env_path = os.environ.get("BLENDER_EXE") or os.environ.get("ASSETSPARK_BLENDER")
    if env_path:
        return Path(env_path)
    found = shutil.which("blender")
    if found:
        return Path(found)
    return Path("blender")


BLENDER = _resolve_blender()
DARK = (11, 16, 24)
LIGHT = (238, 242, 246)
LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)


def is_pot(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def _load(path):
    with Image.open(path) as image:
        return np.array(image.convert("RGBA"))


def _png(image, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
    try:
        image.save(tmp, format="PNG", compress_level=3)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def _url(path):
    path = Path(path).resolve()
    for base, prefix in ((ROOT / "public", "/"), (ROOT / "data", "/data/")):
        if path.is_relative_to(base):
            return prefix + quote(path.relative_to(base).as_posix())
    return path.as_uri()


def _fields(key, path, inline=False):
    fields = {key + "_path": str(path), key + "_url": _url(path)}
    if inline:
        fields[key + "_data_url"] = "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    return fields


def _mip(arr, level):
    h, w = arr.shape[:2]
    return cv2.resize(arr, (max(1, w // (2 ** level)), max(1, h // (2 ** level))), interpolation=cv2.INTER_AREA)


def _validate_rgba(arr):
    if arr.dtype != np.uint8 or arr.ndim != 3 or arr.shape[2] != 4 or min(arr.shape[:2]) == 0:
        raise ValueError("Expected a nonempty H x W x 4 uint8 RGBA image")


def _edge_delta(arr, fallback):
    alpha = np.ascontiguousarray(arr[..., 3])
    occupied = (alpha >= 250).astype(np.uint8)
    # For hard cutouts, include the first exterior texel sampled by bilinear filtering.
    edge = (alpha > 0) & (alpha < 250)
    if not edge.any():
        edge = (cv2.dilate(occupied, np.ones((3, 3), np.uint8)) > 0) & (occupied == 0)
    if not edge.any() or fallback is None:
        return 0.0
    lum = arr[..., :3].astype(np.float32) @ LUMA
    core = cv2.erode(occupied, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))) > 0
    if not core.any():
        core = occupied.astype(bool)
    if core.any():
        iy, ix = distance_transform_edt(~core, return_distances=False, return_indices=True)
        interior = lum[iy[edge], ix[edge]]
    else:
        interior = fallback
    return float(max(0.0, np.mean(lum[edge] - interior) / 255.0))


def measure_rgba_mip_halo(arr_rgba: np.ndarray) -> Dict[str, float]:
    _validate_rgba(arr_rgba)
    alpha = arr_rgba[..., 3]
    opaque = alpha >= 250
    fallback = float((arr_rgba[..., :3][opaque].astype(np.float32) @ LUMA).mean()) if opaque.any() else None
    _, _, stats, _ = cv2.connectedComponentsWithStats((alpha >= 32).astype(np.uint8), connectivity=8)
    return {
        **{f"mip{n}_edge_delta": _edge_delta(_mip(arr_rgba, n), fallback) for n in (0, 2, 4)},
        "semi_transparent_ratio": float(np.mean((alpha > 0) & (alpha < 250))),
        "alpha_noise_specks": int(np.sum(stats[1:, cv2.CC_STAT_AREA] < 48)),
    }


def voronoi_pad_rgba(arr_rgba: np.ndarray, erode_px: int = 2) -> np.ndarray:
    _validate_rgba(arr_rgba)
    if not isinstance(erode_px, int) or not 0 <= erode_px <= 64:
        raise ValueError("erode_px must be an integer in [0, 64]")
    alpha = arr_rgba[..., 3]
    foreground = alpha >= 250
    if not foreground.any():
        foreground = (alpha == alpha.max()) & (alpha > 0)
    if not foreground.any():
        return arr_rgba.copy()
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * erode_px + 1,) * 2)
    core = cv2.erode(foreground.astype(np.uint8), kernel) > 0
    # Exclude tiny eroded dust/UV-hairline specks from Voronoi color donors when solid foliage core exists.
    if not core.any():
        core = foreground
    else:
        num_cc, labels, stats, _ = cv2.connectedComponentsWithStats(core.astype(np.uint8), connectivity=8)
        if num_cc > 1:
            clean_core = np.zeros_like(core)
            for cid in range(1, num_cc):
                if stats[cid, cv2.CC_STAT_AREA] >= 32:
                    clean_core |= labels == cid
            if clean_core.any():
                core = clean_core
    iy, ix = distance_transform_edt(~core, return_distances=False, return_indices=True)
    result = arr_rgba.copy()
    solid = foreground & core
    result[..., :3] = np.where(solid[..., None], arr_rgba[..., :3], arr_rgba[iy, ix, :3])
    return result


def _composite(arr, color):
    image = Image.fromarray(arr, "RGBA")
    background = Image.new("RGB", image.size, color)
    background.paste(image, mask=image.getchannel("A"))
    return background


def _frame(sheet, img, box, title):
    x, y, w, h = box
    thumb = ImageOps.contain(img, (w - 12, h - 30), Image.Resampling.LANCZOS)
    sheet.paste(thumb, (x + (w - thumb.width) // 2, y + 23 + (h - 23 - thumb.height) // 2))
    ImageDraw.Draw(sheet).text((x + 7, y + 5), title, fill="#ecf4ff")


def _focus(arr):
    alpha = arr[..., 3]
    gradient = cv2.morphologyEx(alpha, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    ys, xs = np.where(gradient > 0)
    h, w = alpha.shape
    if not len(xs):
        lum = arr[..., :3].astype(np.float32) @ LUMA
        gradient = cv2.morphologyEx(lum, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
        pos = np.unravel_index(gradient.argmax(), gradient.shape)
        return (pos[1] + .5) / w, (pos[0] + .5) / h
    i = np.argmin((xs - w / 2) ** 2 + (ys - h / 2) ** 2)
    return (xs[i] + .5) / w, (ys[i] + .5) / h


def _zoom(arr, level, focus, color, size):
    mip = _mip(arr, level)
    h, w = mip.shape[:2]
    side = max(1, min(h, w, max(16, min(arr.shape[:2]) // 6) // 2 ** level))
    x = int(np.clip(w * focus[0] - side / 2, 0, w - side))
    y = int(np.clip(h * focus[1] - side / 2, 0, h - side))
    return _composite(mip[y:y + side, x:x + side], color).resize(size, Image.Resampling.NEAREST)


def _foliage_metrics(arr):
    h, w = arr.shape[:2]
    return dict(measure_rgba_mip_halo(arr), width=w, height=h, pot_ok=is_pot(w) and is_pot(h),
                alpha_sha256=hashlib.sha256(arr[..., 3].tobytes()).hexdigest())


def run_foliage_voronoi_repair(image_path: Path, out_dir: Path, erode_px: int = 2) -> Dict[str, Any]:
    image_path, out_dir = Path(image_path), Path(out_dir)
    source = _load(image_path)
    before = _foliage_metrics(source)
    repaired = voronoi_pad_rgba(source, erode_px)
    out = _png(Image.fromarray(repaired), out_dir / (image_path.stem + "_voronoi_v2.png"))
    saved = _load(out)
    after = _foliage_metrics(saved)
    identical = before["alpha_sha256"] == after["alpha_sha256"] and np.array_equal(source[..., 3], saved[..., 3])
    if not identical:
        raise ValueError("Saved repair failed alpha integrity check")
    sheet = Image.new("RGB", (768, 512), DARK)
    focus = _focus(source)
    draw = ImageDraw.Draw(sheet)
    for i, (label, pixels) in enumerate((("SOURCE", source), ("REPAIRED", saved))):
        for j, color in enumerate((DARK, LIGHT)):
            for k, level in enumerate((0, 2, 4)):
                x, y = 256 * k, 128 * (i * 2 + j)
                sheet.paste(_zoom(pixels, level, focus, color, (108, 108)), (x + 74, y + 20))
                draw.text((x + 8, y + 4), f"{label} / {'LIGHT' if j else 'DARK'} / MIP {level}", fill="white")
    strip = _png(sheet, out_dir / (image_path.stem + "_voronoi_mips.png"))
    return dict(before=before, after=after, alpha_sha_before=before["alpha_sha256"],
                alpha_sha_after=after["alpha_sha256"], alpha_byte_identical=identical,
                **_fields("repaired", out, True), **_fields("comparison", strip, True))

def _map_type(path, arr, requested):
    options = ("normal", "roughness", "metallic", "albedo", "foliage_rgba", "orm")
    if requested != "auto":
        if requested not in options:
            raise ValueError(f"Unsupported map type {requested!r}")
        return requested
    name = path.stem.lower()
    if "orm" in name.replace("-", "_").split("_"):
        return "orm"
    for kind in options:
        if kind != "orm" and kind in name:
            return kind
    if "metalness" in name:
        return "metallic"
    if any(token in name for token in ("basecolor", "base_color", "diffuse")):
        return "albedo"
    if "bc5" in name or "nrm" in name:
        return "normal"
    if np.any(arr[..., 3] < 255):
        return "foliage_rgba"
    rgb = arr[..., :3].astype(np.float32)
    means = rgb.mean(axis=(0, 1))
    if means[2] > 175 and np.all(np.abs(means[:2] - 128) < 42):
        return "normal"
    if np.percentile(rgb.max(axis=2) - rgb.min(axis=2), 90) <= 2:
        return "metallic" if np.mean((rgb[..., 0] < 5) | (rgb[..., 0] > 250)) > .85 else "roughness"
    return "albedo"


def _check(name, status, message, **details):
    return dict(name=name, status=status, message=message, details=details)


def _measure_pbr(arr, kind, name, policy=None):
    policy = policy or {}
    h, w = arr.shape[:2]
    rgb = arr[..., :3].astype(np.float32)
    wrap_lr = float(np.mean(np.abs(rgb[:, 0] - rgb[:, -1])) / 255)
    wrap_tb = float(np.mean(np.abs(rgb[0] - rgb[-1])) / 255)
    pot_ok = is_pot(w) and is_pot(h)
    metrics = dict(width=w, height=h, pot_ok=pot_ok, wrap_diff_lr=wrap_lr, wrap_diff_tb=wrap_tb,
                   wrap_diff_l1=(wrap_lr + wrap_tb) / 2, map_type=kind)
    checks = [_check("POT", "PASS" if pot_ok else "FAIL" if policy.get("enforce_pot") else "WARN", f"{w} x {h}", width=w, height=h)]
    if kind == "normal":
        vec = rgb / 127.5 - 1
        dev = np.abs(np.linalg.norm(vec, axis=2) - 1)
        blue_zero = float(np.mean(rgb[..., 2] <= 3))
        bc5 = blue_zero >= .98
        negative = float(np.mean(vec[..., 2] < 0))
        outliers = float(np.mean(dev > .08))
        metrics.update(unit_length_deviation=float(dev.mean()), unit_length_outlier_ratio=outliers,
                       negative_z_percent=100 * negative, blue_near_zero_ratio=blue_zero,
                       bc5_xy_only=bc5)
        if bc5:
            checks.append(_check("BC5 XY-only candidate", "WARN",
                                 "Blue is near zero. Confirm XY encoding and reconstruct positive Z.", blue_near_zero_ratio=blue_zero))
            defect = np.clip(np.sum(vec[..., :2] ** 2, axis=2) - 1, 0, 1)
        else:
            checks += [_check("Normal unit length", "FAIL" if outliers > .01 else "PASS",
                              f"Mean deviation {dev.mean():.5f}; {outliers:.2%} exceed 0.08", outlier_ratio=outliers),
                       _check("Normal positive Z", "FAIL" if negative > .01 else "PASS",
                              f"{negative:.2%} negative Z", negative_z_percent=100 * negative)]
            defect = np.maximum(np.clip(dev / .2, 0, 1), vec[..., 2] < 0)
        declared = ("OpenGL +Y" if any(s in name.lower() for s in ("opengl", "yplus"))
                    else "DirectX -Y" if "directx" in name.lower() else "undetermined")
        metrics["handedness_advisory"] = f"Filename convention: {declared}. Confirm green orientation against engine import settings."
        checks.append(_check("Normal Y convention", "WARN" if "yflip" in name.lower() else "PASS",
                             metrics["handedness_advisory"]))
    elif kind == "albedo":
        lum = rgb @ LUMA
        low, high = float(np.mean(lum < 30)), float(np.mean(lum > 240))
        metrics.update(too_dark_ratio=low, clipped_bright_ratio=high)
        checks.append(_check("Dielectric albedo energy", "FAIL" if low + high > .01 else "PASS",
                             f"Below 30: {low:.2%}; above 240: {high:.2%}", too_dark_ratio=low, clipped_bright_ratio=high))
        defect = ((lum < 30) | (lum > 240)).astype(np.float32)
    elif kind == "orm":
        channels = {}
        for index, label in enumerate(("occlusion", "roughness", "metallic")):
            channel = rgb[..., index]
            channels[label] = dict(dead_zero_ratio=float(np.mean(channel <= 1)),
                                   dead_one_ratio=float(np.mean(channel >= 254)))
        metrics["orm_channels"] = channels
        rough = channels["roughness"]
        defect = ((rgb[..., 1] <= 1) | (rgb[..., 1] >= 254)).astype(np.float32)
        checks.append(_check("ORM green roughness endpoints", "FAIL" if defect.mean() > .05 else "PASS",
                             f"G zero: {rough['dead_zero_ratio']:.2%}; one: {rough['dead_one_ratio']:.2%}",
                             **rough))
        checks.append(_check("ORM channel mapping", "PASS", "R occlusion, G roughness, B metallic",
                             channels=channels))
    elif kind in ("roughness", "metallic"):
        # Scalar maps conventionally store the value in R (also works for monochrome PNGs).
        channel = rgb[..., 0]
        low, high = float(np.mean(channel <= 1)), float(np.mean(channel >= 254))
        metrics.update(dead_zero_ratio=low, dead_one_ratio=high)
        status = ("WARN" if kind == "metallic" else "FAIL") if low + high > .05 else "PASS"
        checks.append(_check("Scalar endpoints", status, f"Dead zero: {low:.2%}; dead one: {high:.2%}",
                             dead_zero_ratio=low, dead_one_ratio=high))
        defect = ((channel <= 1) | (channel >= 254)).astype(np.float32)
    else:
        metrics.update(measure_rgba_mip_halo(arr))
        worst = max(metrics[f"mip{n}_edge_delta"] for n in (0, 2, 4))
        checks.append(_check("Foliage edge brightness", "FAIL" if worst > policy.get("halo_max", .08) else "PASS",
                             f"Peak mip delta {worst:.5f}", peak_delta=worst))
        defect = ((arr[..., 3] > 0) & (arr[..., 3] < 250)) * (rgb @ LUMA / 255)
    checks.append(_check("Seamless WrapDiff L1", "WARN" if max(wrap_lr, wrap_tb) > .12 else "PASS",
                         f"L/R {wrap_lr:.5f}, T/B {wrap_tb:.5f}", left_right=wrap_lr, top_bottom=wrap_tb))
    return metrics, checks, defect


def _fix_pbr(arr, kind, metrics):
    repaired = arr.copy()
    rgb = arr[..., :3].astype(np.float32)
    if kind == "normal":
        vec = rgb / 127.5 - 1
        if metrics["bc5_xy_only"]:
            vec[..., 2] = np.sqrt(np.maximum(0, 1 - np.sum(vec[..., :2] ** 2, axis=2)))
        else:
            vec[..., 2] = np.maximum(vec[..., 2], 0)
        lengths = np.linalg.norm(vec, axis=2, keepdims=True)
        vec = np.divide(vec, np.maximum(lengths, 1e-8))
        vec[lengths[..., 0] < .01] = (0, 0, 1)
        repaired[..., :3] = np.rint((vec + 1) * 127.5).clip(0, 255).astype(np.uint8)
    elif kind == "albedo":
        # Clamping all three channels to this interval also bounds their weighted luminance.
        repaired[..., :3] = np.clip(rgb, 31, 239)
    elif kind == "orm":
        # Binary metallic is a valid material mask and AO=1 represents unoccluded surfaces.
        repaired[..., 1] = np.clip(rgb[..., 1], 4, 251)
    elif kind in ("roughness", "metallic"):
        repaired[..., :3] = np.clip(rgb, 4, 251)
    else:
        repaired = voronoi_pad_rgba(arr)
    return repaired


def _heatmap(arr, defect):
    gray = (arr[..., :3].astype(np.float32) @ LUMA) * .48
    base = np.repeat(gray[..., None], 3, axis=2)
    weight = np.clip(defect[..., None], 0, 1)
    return Image.fromarray(np.rint(base * (1 - weight) + np.array([255, 83, 33]) * weight).astype(np.uint8))


def _status(checks):
    return aggregate_audit_report("PBR texture audit", checks)["gate_status"]


def run_pbr_texture_audit(image_path: Path, out_dir: Path, map_type: str = "auto", auto_fix: bool = False, policy=None) -> Dict[str, Any]:
    image_path, out_dir = Path(image_path), Path(out_dir)
    arr = _load(image_path)
    kind = _map_type(image_path, arr, map_type)
    metrics, checks, defect = _measure_pbr(arr, kind, image_path.stem, policy)
    heatmap = _png(_heatmap(arr, defect), out_dir / (image_path.stem + "_heatmap.png"))
    result = dict(map_type=kind, metrics=metrics, checks=checks, gate_status=_status(checks),
                  **_fields("heatmap", heatmap))
    if auto_fix:
        out = _png(Image.fromarray(_fix_pbr(arr, kind, metrics)), out_dir / (image_path.stem + "_repaired.png"))
        after_metrics, after_checks, _ = _measure_pbr(_load(out), kind, image_path.stem, policy)
        result.update(after_metrics=after_metrics, after_checks=after_checks, after_gate_status=_status(after_checks),
                      **_fields("repaired", out))
    return result


def build_2d_multiview_sheet(image_path: Path, out_dir: Path, map_type: str = "auto") -> Dict[str, Any]:
    image_path, out_dir = Path(image_path), Path(out_dir)
    arr = _load(image_path)
    kind = _map_type(image_path, arr, map_type)
    metrics, channel_checks, defect = _measure_pbr(arr, kind, image_path.stem)
    halo = measure_rgba_mip_halo(arr)
    sheet = Image.new("RGB", (1024, 512), DARK)
    for x, (bg, title) in enumerate(((DARK, "DARK UI | #0B1018"), (LIGHT, "LIGHT STUDIO | #EEF2F6"))):
        _frame(sheet, _composite(arr, bg), (x * 512, 0, 512, 256), title)
    focus = _focus(arr)
    draw = ImageDraw.Draw(sheet)
    draw.text((7, 260), "EDGE ZOOM | STRAIGHT RGBA BOX FILTER", fill="white")
    for k, level in enumerate((0, 2, 4)):
        sheet.paste(_zoom(arr, level, focus, DARK, (162, 162)), (5 + 170 * k, 303))
        draw.text((6 + 170 * k, 282), f"MIP {level}", fill="white")
    has_alpha = bool(np.any(arr[..., 3] < 255))
    diag = Image.fromarray(arr[..., 3]).convert("RGB") if has_alpha else _heatmap(arr, defect)
    _frame(sheet, diag, (512, 256, 512, 256), "ALPHA COVERAGE" if has_alpha else f"{kind.upper()} | CHANNEL DEFECTS")
    sheet_path = _png(sheet, out_dir / (image_path.stem + "_multiview.png"))
    entries = [channel_checks[0]]
    for level in (0, 2, 4):
        delta = halo[f"mip{level}_edge_delta"]
        entries.append(_check(f"Fringe/Halo Mip{level}", "FAIL" if delta > .08 else "PASS",
                              f"Edge brightness delta {delta:.5f}", edge_delta=delta))
    specks = halo["alpha_noise_specks"]
    entries.append(_check("Alpha Noise Specks", "WARN" if specks else "PASS",
                          f"{specks} components below 48 px", count=specks))
    state = _status(channel_checks[1:])
    entries.append(_check("Channel Health", "FAIL" if state == "BLOCKED" else state,
                          f"{kind} channel checks", checks=channel_checks[1:], metrics=metrics))
    report = aggregate_audit_report("Multi-view texture diagnostics", entries)
    return dict(aggregate_audit_report=report, **_fields("sheet", sheet_path))


def run_blender_mesh_inspect(mesh_path: Path, out_dir: Path, render_multiview: bool = False,
                             blender_exe: Path = BLENDER) -> Dict[str, Any]:
    from scripts.stage_real_assets import blender_env

    mesh_path, out_dir = Path(mesh_path).resolve(strict=True), Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    # An isolated directory ensures concurrent requests never consume a previous run's output.
    with tempfile.TemporaryDirectory(dir=out_dir) as session:
        report = Path(session) / (mesh_path.stem + ".json")
        sheet = Path(session) / (mesh_path.stem + "_4view.png")
        args = [str(blender_exe), "--factory-startup", "--disable-autoexec", "--background",
                "--python-exit-code", "1", "--python", str(ROOT / "scripts" / "blender_inspect.py"), "--",
                "--input", str(mesh_path), "--report-json", str(report)]
        if render_multiview:
            args += ["--render-multiview", str(sheet)]
            if mesh_path.suffix.lower() != ".glb":
                args += ["--export-glb", str(out_dir / "preview.glb")]
        run = subprocess.run(args, timeout=90, capture_output=True, cwd=str(ROOT), env=blender_env())
        if run.returncode or not report.is_file():
            raise RuntimeError((run.stderr + run.stdout)[-4000:].decode("utf-8", errors="replace") or "Blender audit failed")
        result = json.loads(report.read_text(encoding="utf-8"))
        if render_multiview:
            with Image.open(sheet) as image:
                image.verify()
            os.replace(sheet, out_dir / sheet.name)
            result.update(_fields("sheet", out_dir / sheet.name), multiview_path=str(out_dir / sheet.name))
            if mesh_path.suffix.lower() != ".glb":
                result.update(_fields("model", out_dir / "preview.glb"))
        os.replace(report, out_dir / report.name)
        result.update(_fields("report", out_dir / report.name))
    return result
