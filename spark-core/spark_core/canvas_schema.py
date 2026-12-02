"""JSON Canvas 1.0 with optional Spark workspace and node bindings."""
import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ._storage import atomic_write, json_bytes


def validate_canvas(data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    if not isinstance(data, dict):
        return False, ["Canvas must be an object"]
    errors = []
    node_ids, all_ids = set(), set()
    for section in ("nodes", "edges"):
        rows = data.get(section, [])
        if not isinstance(rows, list):
            errors.append(f"{section} must be an array")
            continue
        for index, row in enumerate(rows):
            loc = f"{section}[{index}]"
            if not isinstance(row, dict):
                errors.append(f"{loc} must be an object")
                continue
            item_id = row.get("id")
            if not isinstance(item_id, str) or not item_id or item_id in all_ids:
                errors.append(f"{loc}.id must be a unique nonempty string")
            else:
                all_ids.add(item_id)
                if section == "nodes":
                    node_ids.add(item_id)
            color = row.get("color", "1")
            if not isinstance(color, str) or not re.fullmatch(r"[1-6]|#[\da-fA-F]{6}", color):
                errors.append(f"{loc}.color is invalid")
            if section == "nodes":
                kind = row.get("type")
                if kind not in ("text", "file", "link", "group"):
                    errors.append(f"{loc}.type is invalid")
                for field in ("x", "y", "width", "height"):
                    value = row.get(field)
                    if type(value) is not int or (field in ("width", "height") and value <= 0):
                        errors.append(f"{loc}.{field} must be an integer of valid size")
                for node_type, key in (("text", "text"), ("file", "file"), ("link", "url")):
                    if kind == node_type and not isinstance(row.get(key), str):
                        errors.append(f"{loc}.{key} must be text")
                if "spark" in row and not isinstance(row["spark"], dict):
                    errors.append(f"{loc}.spark must be an object")
                if kind == "file" and "subpath" in row and not (
                    isinstance(row["subpath"], str) and row["subpath"].startswith("#")
                ):
                    errors.append(f"{loc}.subpath must begin with #")
                if kind == "group" and row.get("backgroundStyle", "cover") not in ("cover", "ratio", "repeat"):
                    errors.append(f"{loc}.backgroundStyle is invalid")
            else:
                for key in ("from", "to"):
                    ref = row.get(key + "Node")
                    if not isinstance(ref, str) or ref not in node_ids:
                        errors.append(f"{loc}.{key}Node references an unknown node")
                    if row.get(key+"Side", "top") not in ("top", "bottom", "left", "right"):
                        errors.append(f"{loc}.{key}Side is invalid")
                    if row.get(key+"End", "none") not in ("none", "arrow"):
                        errors.append(f"{loc}.{key}End is invalid")
            for key in ("label", "background"):
                if key in row and not isinstance(row[key], str):
                    errors.append(f"{loc}.{key} must be text")
    meta = data.get("sparkMeta", {})
    if not isinstance(meta, dict):
        errors.append("sparkMeta must be an object")
    else:
        for key in ("workspace", "updatedAt"):
            if key in meta and not isinstance(meta[key], str):
                errors.append(f"sparkMeta.{key} must be text")
        if "version" in meta and type(meta["version"]) not in (str, int):
            errors.append("sparkMeta.version must be text or an integer")
        active = meta.get("activeContextId")
        if active is not None and (not isinstance(active, str) or active not in node_ids):
            errors.append("sparkMeta.activeContextId references an unknown node")
    return not errors, errors


def _checked(data):
    valid, errors = validate_canvas(data)
    if not valid:
        raise ValueError("; ".join(errors))
    return {"nodes": [], "edges": [], **data}


def load_canvas(path: Path) -> Dict[str, Any]:
    return _checked(json.loads(Path(path).read_text(encoding="utf-8")))


def save_canvas(path: Path, data: Dict[str, Any]) -> Dict[str, Any]:
    checked = _checked(data)
    atomic_write(path, json_bytes(checked))
    return checked


def resolve_active_context(canvas_data: Dict[str, Any], node_id: str) -> Optional[Dict[str, Any]]:
    node = next((n for n in canvas_data.get("nodes", []) if n["id"] == node_id), None)
    if node is None:
        return None
    edges = canvas_data.get("edges", [])
    return dict(node=deepcopy(node), spark=deepcopy(node.get("spark", {})),
                incoming=list(dict.fromkeys(e["fromNode"] for e in edges if e["toNode"] == node_id)),
                outgoing=list(dict.fromkeys(e["toNode"] for e in edges if e["fromNode"] == node_id)))
