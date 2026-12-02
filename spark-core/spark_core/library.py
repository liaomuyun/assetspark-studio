"""Workspace library state, deterministic local search and agent context bundles."""
import colorsys
import json
import math
import re
import threading
import time
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from uuid import uuid4

from ._storage import atomic_write, json_bytes


def _empty_state():
    return dict(schema_version="1.0", favorites=[], favorite_folders=[], shortcuts=[],
                custom_tags={}, descriptions={}, notes={}, agent_tray=[])


def _relative(value, *, root=False):
    if not isinstance(value, (str, PurePosixPath, PureWindowsPath)):
        raise ValueError("Expected a workspace-relative path")
    path = PurePosixPath(str(value).replace("\\", "/"))
    if path.is_absolute() or PureWindowsPath(value).drive or ".." in path.parts:
        raise ValueError("Expected a workspace-relative path")
    if not path.parts and not root:
        raise ValueError("Expected a file path")
    return path.as_posix() if path.parts else ""


def _text(value):
    if not isinstance(value, str):
        raise ValueError("Expected a string")
    return value.strip()


def _target(kind, target):
    if kind == "folder":
        return _relative(target, root=True)
    if kind != "asset" or not _text(target):
        raise ValueError("Expected a folder or asset reference")
    return target.strip()


class WorkspaceLibraryStore:
    """Each mutation reloads and commits under a shared in-process writer lock."""
    _lock = threading.RLock()

    def __init__(self, state_path: Path):
        self.state_path = Path(state_path)

    def load(self):
        with self._lock:
            state = _empty_state()
            if self.state_path.exists():
                saved = json.loads(self.state_path.read_text(encoding="utf-8"))
                if saved.get("schema_version", "1.0") != "1.0":
                    raise ValueError("Unsupported library schema version")
                for key, default in state.items():
                    if key in saved and not isinstance(saved[key], type(default)):
                        raise ValueError(f"Invalid library state field {key}")
                state.update(saved)
            return state

    def snapshot(self):
        return self.load()

    def _edit(self, change):
        with self._lock:
            state = self.load()
            change(state)
            atomic_write(self.state_path, json_bytes(state))
            return state

    def _favorite(self, key, target, enabled):
        def change(state):
            values = state[key]
            if enabled and target not in values:
                values.append(target)
            elif not enabled and target in values:
                values.remove(target)
        return self._edit(change)

    def set_favorite(self, asset_id, enabled: bool) -> dict:
        return self._favorite("favorites", _target("asset", asset_id), enabled)

    def set_folder_favorite(self, folder, enabled: bool) -> dict:
        return self._favorite("favorite_folders", _target("folder", folder), enabled)

    def add_shortcut(self, kind, target, label=None) -> dict:
        target = _target(kind, target)
        def change(state):
            display = _text(label) if label is not None else PurePosixPath(target).name
            for entry in state["shortcuts"]:
                if (entry["kind"], entry["target"]) == (kind, target):
                    if label is not None:
                        entry["label"] = display
                    return
            state["shortcuts"].append(dict(id=uuid4().hex, kind=kind, target=target, label=display))
        return self._edit(change)

    def remove_shortcut(self, shortcut_id_or_target) -> dict:
        def change(state):
            state["shortcuts"] = [s for s in state["shortcuts"]
                                  if shortcut_id_or_target not in (s["id"], s["target"])]
        return self._edit(change)

    def update_asset_meta(self, asset_id, *, custom_tags=None, description=None) -> dict:
        def change(state):
            if custom_tags is not None:
                if not isinstance(custom_tags, list):
                    raise ValueError("custom_tags must be a list of strings")
                tags = (_text(tag) for tag in custom_tags)
                state["custom_tags"][asset_id] = list(dict.fromkeys(t for t in tags if t))
            if description is not None:
                state["descriptions"][asset_id] = _text(description)
        return self._edit(change)

    def add_note(self, asset_id, text) -> dict:
        text = _text(text)
        if not text:
            raise ValueError("Expected nonempty note")
        def change(state):
            state["notes"].setdefault(asset_id, []).append(dict(
                note_id=uuid4().hex, text=text, created_at=datetime.now(timezone.utc).isoformat()))
        return self._edit(change)

    def delete_note(self, asset_id, note_id) -> dict:
        def change(state):
            notes = state["notes"].get(asset_id, [])
            notes[:] = [n for n in notes if n["note_id"] != note_id]
        return self._edit(change)

    def add_agent_ref(self, kind, target) -> dict:
        target = _target(kind, target)
        def change(state):
            tray = state["agent_tray"]
            if not any((r["kind"], r["target"]) == (kind, target) for r in tray):
                tray.append(dict(ref_id=uuid4().hex, kind=kind, target=target,
                                 added_at=datetime.now(timezone.utc).isoformat()))
        return self._edit(change)

    def remove_agent_ref(self, target) -> dict:
        def change(state):
            state["agent_tray"] = [r for r in state["agent_tray"] if r["target"] != target]
        return self._edit(change)

    def clear_agent_tray(self) -> dict:
        return self._edit(lambda state: state["agent_tray"].clear())


def color_hex_to_rgb(hex_str):
    value = hex_str.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    if not re.fullmatch("[a-fA-F0-9]{6}", value):
        raise ValueError("Expected an RGB hex color")
    return tuple(bytes.fromhex(value))


def color_distance(hex_a, hex_b):
    return math.dist(color_hex_to_rgb(hex_a), color_hex_to_rgb(hex_b))


def _color_words(color):
    r, g, b = color_hex_to_rgb(color)
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    h *= 360
    if v < .14:
        return "黑 黑色 black 暗 dark"
    if s < .12:
        return "白 白色 white 亮 nacre" if v >= .86 else "灰 灰色 gray grey 金属 metal"
    if h < 15 or h >= 345:
        return "红 红色 red 石榴红 crimson garnet"
    if h < 45 and v < .75:
        return "棕 棕色 brown 木 wood"
    if h < 65:
        return "黄 黄色 yellow 金 秋 autumn warm" if h >= 40 else "橙 orange 秋 autumn warm"
    if h < 165:
        return "绿 绿色 green 叶绿 foliage"
    if h < 200:
        return "蓝 蓝绿 blue teal petrol"
    if h < 255:
        return "蓝 蓝色 blue"
    if h < 295:
        return "紫 purple violet"
    return "粉 pink magenta"


def describe_color_semantics(hex_list):
    return list(dict.fromkeys(word for color in hex_list for word in _color_words(color).split()))


# Each row is a concept. Related terms can overlap across concepts.
_CONCEPTS = """
植被 植物 绿叶 嫩叶 秋叶 红叶 树叶 叶片 叶 foliage vegetation leaf leaves
树木 树林 树 tree trees foliage
蕨类 蕨叶 蕨 fern ferns foliage
季节 四季 season seasonal spring autumn
春 春季 春天 spring
秋 秋天 秋季 autumn fall
白边 去白边 边缘 halo fringe dehalo
细胞 泰森 噪波 voronoi cellular
透贴 透明 通道 alpha rgba cutout transparency
道具 prop props chest crate
宝箱 箱子 chest
木箱 板条箱 crate
木 木材 木质 木纹 wood wooden
金属 金属度 metal metallic metalness
物理材质 材质 pbr
法线 normal normals
粗糙度 roughness
通道打包 orm
展平 展开 uv unwrap
网格 模型 mesh 3d glb fbx obj blend
三维 立体 3d mesh
搅拌机 布兰德 blender blend
品牌 brand branding
机器人 机甲 robot robotic
人像 肖像 portrait
指尖 手指 fingertip
红线 标线 redline
微信 wechat
小红书 xhs xiaohongshu
抖音 douyin
分层 源文件 photoshop psd
广告法 合规 adlaw
安全区 安全边距 safezone
背景 幕布 backdrop background
汽油蓝 蓝绿 petrol teal
珍珠白 珍珠母 nacre
石榴红 石榴石 garnet crimson
红 红色 red
绿 绿色 green
蓝 蓝色 blue
黄 黄色 yellow
金 金色 gold
暖 暖色 warm
棕 棕色 brown
白 白色 white
黑 黑色 black
灰 灰色 gray grey
暗 深色 dark
亮 明亮 bright
紫 紫色 purple violet
橙 橙色 orange
粉 粉色 pink
""".strip().splitlines()
_CONCEPTS = [tuple(line.split()) for line in _CONCEPTS]
_TOKEN = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")


def _tokens(text):
    words = set()
    for part in _TOKEN.findall(text.casefold()):
        words.add(part)
        if part[0] >= "\u3400":
            words.update(part[i:i+2] for i in range(len(part)-1))
    return words


def _concepts(text, words):
    return {group[0] for group in _CONCEPTS if any(
        term in words or (term[0] >= "\u3400" and term in text)
        for term in group)}


def _semantic_index(text):
    words = _tokens(text)
    return words, _concepts(text, words)


def _semantic_score(fields, palette, index):
    words, concepts = index
    matched, related, reasons = set(), set(), []
    for reason, field in fields + [(f"主色匹配 {c}", _color_words(c)) for c in palette]:
        tokens, names = _semantic_index(field)
        literal, expanded = words & tokens, concepts & names
        if literal or expanded:
            matched.update(literal)
            related.update(expanded)
            reasons.append(reason)
    if related:
        reasons.append("语义概念: " + "/".join(sorted(related)))
    score = (len(matched) + 2 * len(related)) / max(1, len(words) + 2 * len(concepts))
    return score, reasons


def _snapshot(state):
    return state.snapshot() if isinstance(state, WorkspaceLibraryStore) else deepcopy(state)


def _timestamp(row):
    if row.get("mtime_ts") is not None:
        return float(row["mtime_ts"])
    value = row.get("mtime_iso") or row.get("updated_at") or row.get("provenance", {}).get("updated_at")
    if not value:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _folder(row):
    parent = PurePosixPath(row["rel_path"].replace("\\", "/")).parent
    return parent.as_posix() if parent.parts else ""


def _size(value):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            precision = 0 if unit == "B" else (1 if value >= 10 else 2)
            return f"{value:.{precision}f} {unit}"
        value /= 1024


def _format(value):
    value = value.upper().lstrip(".")
    return {"JPEG": "JPG", "TIFF": "TIF"}.get(value, value)


def _recent(rows, now):
    keys = {r["asset_id"] for r in rows if 0 <= now - r["mtime_ts"] <= 7 * 86400}
    if keys:
        return keys
    newest = sorted(rows, key=lambda r: (-r["mtime_ts"], r["asset_id"]))
    return {r["asset_id"] for r in newest[:8]}


def _tree(rows, favorite_folders, recent, root_label):
    def node(path, name):
        return dict(path=path, name=name, is_favorite=path in favorite_folders,
                    count=0, direct_count=0, children=[])
    root = node("", root_label)
    nodes = {"": root}
    for row in rows:
        current = root
        current["count"] += 1
        for name in PurePosixPath(row["folder"]).parts:
            path = "/".join(filter(None, (current["path"], name)))
            if path not in nodes:
                nodes[path] = node(path, name)
                current["children"].append(nodes[path])
            current = nodes[path]
            current["count"] += 1
        current["direct_count"] += 1
    for current in nodes.values():
        current["children"].sort(key=lambda child: (child["name"].casefold(), child["name"]))
    root["smart_counts"] = dict(all=len(rows), recent=len(recent),
                                favorites=sum(r["is_favorite"] for r in rows),
                                annotated=sum(r["annotation_count"] > 0 for r in rows))
    return root


def build_folder_tree(records, state, root_label="项目根目录") -> dict:
    snapshot = _snapshot(state)
    favorites = set(snapshot.get("favorites", []))
    rows = [dict(asset_id=r["asset_id"], folder=_folder(r), mtime_ts=_timestamp(r),
                 is_favorite=r["asset_id"] in favorites,
                 annotation_count=r.get("annotation_count", len(r.get("annotations", []))))
            for r in records]
    return _tree(rows, set(snapshot.get("favorite_folders", [])), _recent(rows, time.time()), root_label)


def _tag_values(row, keys=None):
    tags = row.get("tags", {})
    for key in tags if keys is None else keys:
        values = tags.get(key, [])
        yield from ([values] if isinstance(values, str) else values)


def _enrich(source, state, favorites, tray, annotations):
    row = deepcopy(source)
    key = row["asset_id"]
    ts = _timestamp(row)
    size = row.get("bytes", row.get("size_bytes", 0))
    ext = row.get("ext") or PurePosixPath(row["rel_path"]).suffix or row.get("format", "")
    marks = annotations.get(key, row.get("annotations", []))
    count = len(marks) if key in annotations else row.get("annotation_count", len(marks))
    row.update(folder=_folder(row), format_badge=_format(ext), size_bytes=size, size_human=_size(size),
               mtime_ts=ts, mtime_iso=datetime.fromtimestamp(ts, timezone.utc).isoformat(),
               dominant_colors=row.get("dominant_colors") or [], is_favorite=key in favorites,
               in_agent_tray=key in tray, annotation_count=count,
               custom_tags=state.get("custom_tags", {}).get(key, row.get("custom_tags", [])),
               description=state.get("descriptions", {}).get(key, row.get("description", "")),
               notes=state.get("notes", {}).get(key, row.get("notes", [])),
               pixel_area=(row.get("width") or 0) * (row.get("height") or 0), ai_score=0.0, match_reasons=[])
    return row


def _search_fields(row, marks):
    names = [row.get(k) or "" for k in ("asset_id", "title", "redacted_title", "folder", "format_badge")]
    return [("名称命中", " ".join(names)), ("标签命中", " ".join(_tag_values(row))),
            ("自定义标签命中", " ".join(row["custom_tags"])), ("描述命中", row["description"]),
            ("笔记命中", " ".join(n["text"] for n in row["notes"])),
            ("标注命中", " ".join(m.get("label", "") for m in marks))]


def _buckets(row, types):
    side = max(row.get("width") or 0, row.get("height") or 0)
    yield "all"
    if side:
        yield "2k_plus" if side >= 2048 else "1k" if side >= 1024 else "under_1k"
    if row["format_badge"] in {"GLB", "FBX", "BLEND", "OBJ"} or "mesh_3d" in types:
        yield "mesh_3d"


def _ticket_members(tickets, ticket_id):
    members = set()
    for ticket in tickets:
        if ticket.get("ticket_id", ticket.get("id")) != ticket_id:
            continue
        groups = ticket.get("groups", [])
        for group in groups.values() if isinstance(groups, dict) else groups:
            if isinstance(group, dict):
                group = group.get("asset_ids", group.get("assets", []))
            for asset in group:
                members.add(asset["asset_id"] if isinstance(asset, dict) else asset)
    return members


class _DefaultSort(str):
    """Distinguish an omitted sort from an explicit chronological AI search."""


_DEFAULT_SORT = _DefaultSort("updated_at")


def query_library(records, state, *, annotations_by_asset=None, tickets=None, scope="all",
                  folder="", ticket_id="", query="", search_mode="keyword", asset_type="",
                  fmt="", date_range="all", annotated="all", size_bucket="all", color_hex="",
                  sort_by=_DEFAULT_SORT, sort_dir="desc", now_ts=None) -> dict:
    snapshot = _snapshot(state)
    annotations = annotations_by_asset or {}
    favorites = set(snapshot.get("favorites", []))
    tray = {r["target"] for r in snapshot.get("agent_tray", []) if r["kind"] == "asset"}
    rows = [_enrich(r, snapshot, favorites, tray, annotations) for r in records]
    now = time.time() if now_ts is None else now_ts
    recent = _recent(rows, now)
    tree = _tree(rows, set(snapshot.get("favorite_folders", [])), recent, "项目根目录")
    palette = Counter(c for r in rows for c in set(r["dominant_colors"]))
    facets = dict(formats=sorted({r["format_badge"] for r in rows if r["format_badge"]}),
                  asset_types=sorted({v for r in rows for v in _tag_values(r, ("asset_type", "role"))}),
                  palette_swatches=sorted(palette, key=lambda c: (-palette[c], c)))
    folder = _relative(folder, root=True)
    members = _ticket_members(tickets, ticket_id) if tickets is not None and ticket_id else None
    days = {"all": None, "today": 1, "7d": 7, "30d": 30}[date_range]
    needle = query.strip().casefold()
    semantic = search_mode == "ai" and bool(needle)
    index = _semantic_index(needle) if semantic else None
    if sort_by is _DEFAULT_SORT and semantic:
        sort_by = "relevance"
    hits = []
    distances = {}
    for row in rows:
        key = row["asset_id"]
        marked = row["annotation_count"] > 0
        reviewed = marked or bool(row["notes"])
        types = set(_tag_values(row, ("asset_type", "role")))
        if scope == "favorites" and not row["is_favorite"]:
            continue
        if scope == "recent" and key not in recent or scope == "annotated" and not marked:
            continue
        if (annotated == "yes" and not reviewed) or (annotated == "no" and reviewed):
            continue
        if folder and row["folder"] != folder and not row["folder"].startswith(folder + "/"):
            continue
        if (members is not None and key not in members) or (asset_type and asset_type not in types):
            continue
        if (fmt and row["format_badge"] != _format(fmt)) or size_bucket not in _buckets(row, types):
            continue
        if days is not None and not 0 <= now - row["mtime_ts"] <= days * 86400:
            continue
        if color_hex:
            distance = min((color_distance(color_hex, c) for c in row["dominant_colors"]), default=math.inf)
            if distance > 115:
                continue
            distances[key] = distance
        if needle:
            fields = _search_fields(row, annotations.get(key, row.get("annotations", [])))
            if semantic:
                row["ai_score"], row["match_reasons"] = _semantic_score(fields, row["dominant_colors"], index)
                if not row["ai_score"]:
                    continue
            elif not any(needle in field.casefold() for _, field in fields):
                continue
        hits.append(row)
    def sort_key(row):
        if sort_by == "title":
            return (row.get("title") or row["asset_id"]).casefold()
        if sort_by == "relevance":
            return -distances.get(row["asset_id"], 0), row["ai_score"]
        field = {"updated_at": "mtime_ts", "size_bytes": "size_bytes", "pixels": "pixel_area",
                 "annotations": "annotation_count"}[sort_by]
        return row[field]
    hits.sort(key=lambda row: row["asset_id"])
    hits.sort(key=sort_key, reverse=sort_dir == "desc")
    return dict(items=hits, total=len(hits), workspace_total=len(rows), folder_tree=tree,
                smart_counts=tree["smart_counts"], facets=facets, library_state=snapshot)


def build_agent_reference(items, *, workspace_name, workspace_root, mcp_server_name,
                          suggested_tool=None, annotations_by_asset=None, notes_by_asset=None) -> dict:
    root = Path(workspace_root).absolute()
    refs, entries = [], []
    lines = [f"# {workspace_name}", f"Workspace: {root}", f"MCP server: {mcp_server_name}"]
    first_asset = None
    for item in items:
        row = deepcopy(item)
        kind = row.get("kind", "asset")
        if kind not in ("folder", "asset"):
            raise ValueError("Expected an asset or folder")
        target = row.get("rel_path", row.get("target", row.get("path", row.get("asset_id"))))
        rel = _relative(target, root=kind == "folder")
        ref = f"@{kind}:{rel}"
        refs.append(ref)
        row.update(kind=kind, rel_path=rel, absolute_path=str(root / rel))
        lines.extend(["", f"## {ref}", f"- Path: {row['absolute_path']}"])
        if kind == "asset":
            key = row.setdefault("asset_id", rel)
            if first_asset is None:
                first_asset = key
            marks = (annotations_by_asset or {}).get(key, row.get("annotations", []))
            row["annotations"] = [m for m in marks if m.get("active", True) and m.get("status") != "resolved"]
            row["notes"] = (notes_by_asset or {}).get(key, row.get("notes", []))
            triangles = row.get("triangles", row.get("metadata", {}).get("triangles"))
            fmt = row.get("format_badge") or row.get("format") or _format(PurePosixPath(rel).suffix)
            tags = list(_tag_values(row)) + row.get("custom_tags", [])
            lines.extend([f"- Format: {fmt}",
                          f"- Dimensions: {row.get('width') or '—'} × {row.get('height') or '—'}",
                          f"- Triangles: {triangles if triangles is not None else '—'}",
                          f"- Size: {row.get('size_human') or _size(row.get('bytes', row.get('size_bytes', 0)))}",
                          f"- Dominant colors: {', '.join(row.get('dominant_colors', []))}",
                          f"- SHA-256: {row.get('sha256') or '—'}", f"- Tags: {', '.join(tags)}",
                          f"- Description: {row.get('description', '')}",
                          f"- Gate: {row.get('gate_status', 'UNVERIFIED')}"])
            for label, values in (("Annotation", row["annotations"]), ("Note", row["notes"])):
                lines.extend(f"- {label}: {json.dumps(v, ensure_ascii=False)}" for v in values)
        entries.append(row)
    rpc = None
    if first_asset is not None:
        rpc = dict(jsonrpc="2.0", id=1, method="tools/call",
                   params=dict(name=suggested_tool or "get_asset", arguments=dict(asset_id=first_asset)))
    payload = dict(workspace_name=workspace_name, workspace_root=str(root),
                   mcp_server_name=mcp_server_name, items=entries)
    return dict(ref_count=len(refs), at_refs=refs, markdown="\n".join(lines),
                json_payload=payload, mcp_rpc_example=rpc)

