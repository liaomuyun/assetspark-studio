"""Workspace library endpoints. Membership always comes from the scoped manifest."""
from functools import lru_cache
import json
from pathlib import Path
from urllib.parse import unquote

from PIL import Image
from . import workspaces as ws
from spark_core.library import build_agent_reference, query_library


@lru_cache(maxsize=512)
def palette(path, mtime):
    with Image.open(path) as image:
        image.thumbnail((128, 128))
        rgba = image.convert("RGBA")
        pixels = [p[:3] for p in rgba.getdata() if p[3] >= 32]
        if not pixels:
            return []
        sample = Image.new("RGB", (len(pixels), 1))
        sample.putdata(pixels)
        indexed = sample.quantize(5)
        colors = indexed.getpalette()
        return ["#%02x%02x%02x" % tuple(colors[i*3:i*3+3])
                for _, i in sorted(indexed.getcolors(), reverse=True)]


def records(workspace):
    assets, data = ws.roots(workspace)
    rows = ws.search(workspace)["assets"]
    for row in rows:
        source = assets / row["rel_path"]
        row.setdefault("mtime_ts", 0)
        try:
            row["mtime_ts"] = source.stat().st_mtime
            if row.get("dominant_colors"):
                continue
            path = source
            if source.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
                url = unquote(row.get("preview_url") or "")
                if not url.lower().endswith(".png"):
                    continue
                if url.startswith("/assets/"):
                    path = ws.ASSETS / url[8:]
                elif url.startswith("/data/"):
                    path = ws.engine.ROOT / "data" / url[6:]
                else:
                    continue
            path = path.resolve()
            if path.is_relative_to(assets.resolve()) or path.is_relative_to(data.resolve()):
                row["dominant_colors"] = palette(path, path.stat().st_mtime_ns)
        except (ValueError, OSError):
            continue
    return rows


@lru_cache(maxsize=512)
def packet_marks(path, mtime):
    packet = json.loads(path.read_text(encoding="utf-8"))
    url = ws.ta._url(path.with_name(path.name.replace("_directive.json", "_annotated.png")))
    return packet["asset_id"], [dict(mark, annotated_url=url, packet_id=packet.get("packet_id"),
                                     note=packet.get("note", "")) for mark in packet["annotations"]]


def annotations(data, ids):
    grouped = {}
    for path in sorted((data / "annotations").glob("*_directive.json")):
        key, marks = packet_marks(path, path.stat().st_mtime_ns)
        if key in ids:
            grouped.setdefault(key, []).extend(marks)
    return grouped


def versions(rows, tickets, workspace):
    by_id = {r["asset_id"]: r for r in rows}
    assets, _ = ws.roots(workspace)
    def entry(row):
        return dict(asset_id=row["asset_id"], version=row["version"], gate_status=row["gate_status"],
                    sha256=row["sha256"], updated_at=row["mtime_ts"], preview_url=row["preview_url"],
                    download_url=ws.ta._url(assets / row["rel_path"]))
    def order(row):
        return int(row["version"].lstrip("Vv") or 0), row["mtime_ts"], row["asset_id"]

    parents = {}
    for row in rows:
        key = row["asset_id"]
        pair = by_id.get(row.get("compare_pair_id"))
        if pair and pair["asset_id"] != key:
            before, after = sorted((row, pair), key=order)
            parents[after["asset_id"]] = before["asset_id"]
    # Repair provenance survives when a later repair replaces the manifest's comparison link.
    for row in rows:
        source = row["provenance"].get("source")
        if source in by_id and source != row["asset_id"]:
            parents[row["asset_id"]] = source

    chains = []
    for leaf in sorted(set(parents) - set(parents.values())):
        path = [leaf]
        while path[-1] in parents and parents[path[-1]] not in path:
            path.append(parents[path[-1]])
        revisions = [entry(by_id[key]) for key in reversed(path)]
        a, b = revisions[0], revisions[-1]
        chains.append(dict(kind="pair", title=leaf, revisions=revisions, asset_id=leaf,
                           before_url=a["preview_url"], after_url=b["preview_url"], rollback_url=a["download_url"],
                           sha256=b["sha256"], gate_status=b["gate_status"], updated_at=b["updated_at"]))
    for ticket in tickets:
        revisions = []
        previous = {}
        for revision in ticket["revisions"]:
            evidence = []
            for snap in revision["assets"]:
                row = by_id.get(snap["asset_id"])
                item = dict(snap, updated_at=revision["timestamp"])
                if row and row["sha256"] == snap["sha256"]:
                    item.update(preview_url=row["preview_url"], download_url=ws.ta._url(assets / row["rel_path"]))
                    parent = row["provenance"].get("source")
                    # Follow the original asset when a review replaces it with a repair.
                    lineage = parent if parent in by_id else row["asset_id"]
                    baseline = previous.get(lineage)
                    if not baseline:
                        source = by_id.get(parent) or by_id.get(row.get("compare_pair_id"))
                        if source and source["version"] != row["version"] and row["version"] != "V1":
                            baseline = entry(source)
                    if baseline and baseline["sha256"] != item["sha256"]:
                        item.update(before_url=baseline["preview_url"], after_url=item["preview_url"],
                                    rollback_url=baseline["download_url"])
                    previous[lineage] = item
                evidence.append(item)
            revisions.append(dict(revision, assets=evidence, updated_at=revision["timestamp"]))
        if revisions:
            chains.append(dict(kind="ticket", title=ticket["ticket_id"]+" · "+ticket["title"], revisions=revisions,
                               gate_status=revisions[-1]["gate_status"], updated_at=revisions[-1]["updated_at"]))
    return {"chains": sorted(chains, key=lambda c:c["updated_at"], reverse=True)}


def dispatch(workspace, endpoint, params, post=False):
    assets, data = ws.roots(workspace)
    store = ws.engine.library_store(ws.DATA, workspace)
    rows = records(workspace)
    ids = {r["asset_id"] for r in rows}
    folders = {p.as_posix() for key in ids for p in Path(key).parents}
    def target(kind, key):
        if kind == "asset" and key in ids or kind == "folder" and (key or ".") in folders:
            return key
        raise ValueError("Target outside active workspace")

    if not post:
        tickets = ws.tickets(workspace)["tickets"]
        if endpoint == "versions":
            return versions(rows, tickets, workspace)
        if endpoint != "query":
            raise FileNotFoundError(endpoint)
        marks = annotations(data, ids)
        filters = {k:v for k,v in params.items() if k in ("scope","folder","ticket_id","search_mode","asset_type",
                   "fmt","date_range","annotated","size_bucket","color_hex","sort_by","sort_dir")}
        result = query_library(rows, store.snapshot(), annotations_by_asset=marks, tickets=tickets,
                               query=params.get("q",""), **filters)
        return dict(result, tickets=tickets, annotations_by_asset=marks)

    p = params
    action = p.get("action")
    with ws.engine.transaction(data):
        if endpoint in ("favorite", "meta", "note"):
            key = target("asset", p["asset_id"])
        if endpoint in ("favorite","folder-favorite") and not isinstance(p.get("enabled"), bool):
            raise ValueError("Expected a boolean")
        if endpoint == "favorite":
            return store.set_favorite(key, p["enabled"])
        if endpoint == "folder-favorite":
            return store.set_folder_favorite(target("folder",p["folder"]), p["enabled"])
        if endpoint == "meta":
            return store.update_asset_meta(key, custom_tags=p.get("custom_tags"), description=p.get("description"))
        if endpoint == "note" and action == "add":
            return store.add_note(key,p["text"])
        if endpoint == "note" and action == "delete":
            return store.delete_note(key,p["note_id"])
        if endpoint == "shortcut" and action == "add":
            return store.add_shortcut(p["kind"],target(p["kind"],p["target"]),p.get("label"))
        if endpoint == "shortcut" and action == "remove":
            return store.remove_shortcut(p["target"])
        if endpoint != "agent-ref" or action not in ("add","remove","clear","build"):
            raise ValueError("Unknown library action")
        refs = p.get("items", [p] if "target" in p else [])
        if not isinstance(refs, list) or any(not isinstance(ref, dict) for ref in refs):
            raise ValueError("Expected reference items")
        if action in ("add", "remove") and not refs:
            raise ValueError("Expected at least one reference")
        for ref in refs:
            if action != "remove":
                target(ref["kind"],ref["target"])
        for ref in refs:
            if action == "add":
                store.add_agent_ref(ref["kind"],ref["target"])
            elif action == "remove":
                store.remove_agent_ref(ref["target"])
        if action == "clear":
            store.clear_agent_tray()
        state = store.snapshot()
        marks = annotations(data, ids)
        enriched = query_library(rows, state, annotations_by_asset=marks)["items"]
        by_id = {r["asset_id"]: r for r in enriched}
        items = []
        for ref in refs if action == "build" and "items" in p else state["agent_tray"]:
            key = ref["target"]
            if ref["kind"] == "folder":
                items.append(dict(ref, asset_ids=[x for x in by_id if not key or x.startswith(key+"/")]))
            elif key in by_id:
                row = by_id[key]
                meta = row.get("metadata", {})
                items.append(dict(row, triangles=meta.get("exported_preview_triangles", meta.get("total_triangles"))))
        name = ws.NAMES.get(workspace) or json.loads((data/"workspace.json").read_text(encoding="utf-8"))["name"]
        reference = build_agent_reference(items, workspace_name=name, workspace_root=assets,
            mcp_server_name="assetspark-studio", suggested_tool="as_validate_asset",
            annotations_by_asset=marks, notes_by_asset=state["notes"])
        if not reference["mcp_rpc_example"]:
            first = next((key for item in items for key in item.get("asset_ids", [])), None)
            if first:
                reference["mcp_rpc_example"] = dict(jsonrpc="2.0", id=1, method="tools/call",
                    params=dict(name="as_validate_asset", arguments=dict(asset_id=first)))
        return dict(agent_tray=state["agent_tray"], reference=reference)
