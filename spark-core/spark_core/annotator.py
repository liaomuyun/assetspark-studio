"""Burn review marks into a frozen frame and describe their source geometry."""
import base64
import hashlib
import io
import math
import warnings
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image, ImageDraw, ImageFont, ImageOps

from ._storage import atomic_write, json_bytes

_COLORS = {"blocker": "#ff486d", "warn": "#ffc35a", "note": "#52e0ef"}


@lru_cache(maxsize=48)
def load_windows_font(size: int, bold: bool = False):
    yahei = ["msyhbd.ttc", "msyh.ttc"] if bold else ["msyh.ttc", "msyhbd.ttc"]
    for name in [*yahei, "segoeui.ttf", "arial.ttf"]:
        try:
            return ImageFont.truetype(str(Path("C:/Windows/Fonts") / name), size)
        except OSError:
            continue
    return ImageFont.load_default()


def decode_image_input(image_b64: Optional[str] = None, image_path: Optional[Path] = None) -> Image.Image:
    if (image_b64 is None) == (image_path is None):
        raise ValueError("Supply exactly one image source")
    source = image_path
    if image_b64 is not None:
        if image_b64.startswith("data:"):
            header, sep, image_b64 = image_b64.partition(",")
            if not sep or not header.lower().endswith(";base64"):
                raise ValueError("Expected a base64 image data URL")
        source = io.BytesIO(base64.b64decode(image_b64, validate=True))
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(source) as image:
            return ImageOps.exif_transpose(image).convert("RGBA")


def _coords(mark, field, length):
    values = mark.get(field)
    if not isinstance(values, (tuple, list)) or len(values) != length or not all(
        type(v) in (int, float) and 0 <= v <= 1 for v in values
    ):
        raise ValueError(f"{field} must contain {length} coordinates in [0, 1]")
    return list(values)


def _pixels(coords, size):
    # Endpoints are inclusive. A normalized 1 maps to the final addressable pixel.
    return [round(v * (size[i % 2] - 1)) for i, v in enumerate(coords)]


def _prepare(annotations, size):
    marks = []
    used = set()
    for ordinal, raw in enumerate(annotations, 1):
        mark = deepcopy(raw)
        kind = mark.get("type")
        if kind == "rect":
            x, y, u, v = _coords(mark, "bbox_norm", 4)
        elif kind == "arrow":
            x, y = _coords(mark, "from_norm", 2)
            u, v = _coords(mark, "to_norm", 2)
        elif kind == "pin":
            x, y = u, v = _coords(mark, "point_norm", 2)
        else:
            raise ValueError(f"Unknown annotation type: {kind}")
        index = mark.setdefault("index", ordinal)
        if type(index) is not int or index < 1 or index in used:
            raise ValueError("Annotation indices must be distinct positive integers")
        used.add(index)
        if mark.setdefault("severity", "note") not in _COLORS:
            raise ValueError("Unknown annotation severity")
        if not isinstance(mark.setdefault("label", ""), str):
            raise ValueError("Annotation label must be text")
        mark["bbox_norm"] = [min(x, u), min(y, v), max(x, u), max(y, v)]
        mark["bbox_px"] = _pixels(mark["bbox_norm"], size)
        marks.append(mark)
    return marks


def _draw(image, marks):
    frame = image.convert("RGBA")
    draw = ImageDraw.Draw(frame)
    width, height = frame.size
    size = max(12, min(40, round(min(width, height) / 28)))
    font = load_windows_font(size)
    bold = load_windows_font(size, True)
    stroke = max(2, size // 6)
    for mark in marks:
        color = _COLORS[mark["severity"]]
        x, y, u, v = mark["bbox_px"]
        if mark["type"] == "rect":
            draw.rectangle((x, y, u, v), outline=color, width=stroke)
        elif mark["type"] == "arrow":
            x, y = _pixels(mark["from_norm"], frame.size)
            u, v = _pixels(mark["to_norm"], frame.size)
            draw.line((x, y, u, v), fill=color, width=stroke)
            angle = math.atan2(v-y, u-x)
            head = min(size, math.hypot(v-y, u-x))
            wings = [(u-head*math.cos(angle+a), v-head*math.sin(angle+a)) for a in (-0.55, 0.55)]
            draw.polygon([(u, v), *wings], fill=color)
        else:
            draw.ellipse((x-stroke, y-stroke, x+stroke, y+stroke), fill=color)
        number = str(mark["index"])
        radius = max(size * 0.75, draw.textlength(number, font=bold) / 2 + 3)
        cx = max(radius, min(width-radius-1, x))
        cy = max(radius, min(height-radius-1, y))
        draw.ellipse((cx-radius, cy-radius, cx+radius, cy+radius), fill=color, outline="#17212b")
        _center_text(draw, (cx, cy), number, bold, "#101822")
        label = mark["label"].strip()
        if label:
            # Wrap at glyph boundaries, including labels without spaces.
            lines = []
            for paragraph in label.splitlines():
                line = ""
                for char in paragraph:
                    if line and draw.textlength(line + char, font=font) > width - 12:
                        lines.append(line)
                        line = ""
                    line += char
                lines.append(line)
            label = "\n".join(lines)
            left, top, right, bottom = draw.multiline_textbbox((0, 0), label, font=font)
            w, h = right-left+8, bottom-top+8
            px = max(0, min(width-w, cx+radius+3))
            py = max(0, min(height-h, cy-h/2))
            if px < cx+radius and px+w > cx-radius:
                py = cy+radius+2 if cy+radius+2+h <= height else max(0, cy-radius-h-2)
            draw.rounded_rectangle((px, py, px+w-1, py+h-1), radius=4, fill="#111b25", outline=color)
            draw.multiline_text((px+4-left, py+4-top), label, font=font, fill="#ffffff")
    return frame.convert("RGB")


def _center_text(draw, center, text, font, fill):
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    draw.text((center[0]-(left+right)/2, center[1]-(top+bottom)/2), text, font=font, fill=fill)


def burn_annotations(image: Image.Image, annotations: List[Dict[str, Any]]) -> Image.Image:
    return _draw(image, _prepare(annotations, image.size))


def create_annotation_packet(output_dir: Path, asset_id: str, asset_version: str,
                             annotations: List[Dict[str, Any]], image_b64: Optional[str] = None,
                             image_path: Optional[Path] = None, media_kind: str = "2d",
                             camera_pose: Optional[Dict[str, Any]] = None,
                             target_action: str = "validate_and_repair", note: str = "") -> Dict[str, Any]:
    frame = decode_image_input(image_b64, image_path)
    marks = _prepare(annotations, frame.size)
    buffer = io.BytesIO()
    _draw(frame, marks).save(buffer, format="PNG")
    png = buffer.getvalue()
    digest = hashlib.sha256(png).hexdigest()
    boxes = [m["bbox_norm"] for m in marks]
    union = [f(b[i] for b in boxes) for i, f in enumerate((min, min, max, max))] if boxes else None
    payload = dict(asset_id=asset_id, asset_version=asset_version, media_kind=media_kind,
                   camera_pose=camera_pose, target_action=target_action, note=note, annotations=marks,
                   width=frame.width, height=frame.height, mask_bbox_norm=union, annotated_sha256=digest)
    packet_id = hashlib.sha256(json_bytes(payload)).hexdigest()[:24]
    prompt = [f"{target_action} | {asset_id} @ {asset_version} | {media_kind}"]
    prompt.extend(f"#{m['index']} [{m['severity']}] {m['type']} {m['bbox_norm']}: {m['label']}" for m in marks)
    if note:
        prompt.append(note)
    prefix = Path(output_dir) / f"ann_{packet_id}"
    png_path = prefix.with_name(prefix.name + "_annotated.png")
    directive = prefix.with_name(prefix.name + "_directive.json")
    packet = dict(**payload, packet_id=packet_id, prompt_directive="\n".join(prompt), repair_payload=payload,
                  annotated_path=str(png_path), directive_path=str(directive),
                  annotated_data_url="data:image/png;base64," + base64.b64encode(png).decode("ascii"))
    encoded = json_bytes(packet)
    atomic_write(png_path, png)
    atomic_write(directive, encoded)
    return packet
