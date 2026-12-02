"""Workspace-scoped storage and delivery operations for the local HTTP workbench."""
import base64
import hashlib
import json
import os
import re
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

from PIL import Image
from . import studio_engine as engine, ta_compute as ta

DATA = engine.ROOT / "data"
ASSETS = engine.ROOT / "public" / "assets"
PROP = "game_prop_repair"
LEAF = "foliage_asset_qa"
ALL = "all_assets"
NAMES = {PROP: "维度次元 · 游戏道具返修台", LEAF: "植被资产 · 季相与去白边台", ALL: "全部内置资产"}
SPECS = {
    PROP: {
        "01_prop_pbr_repair_spec.md": """# 维度次元 · 游戏道具返修与 PBR 贴图验收规范
## 接件
登记委托方版本、原图 SHA-256、材质槽与目标引擎。保留只读原图并在副本上返修。
## 通道复核
基础色按目标引擎的 sRGB 设置导入。粗糙度、金属度与法线按数据纹理读取。检查 ORM 的 R 遮蔽、G 粗糙度、B 金属度与项目约定是否一致。
## 验收
对端点集中、平铺接缝或亮度异常区域生成诊断图。在引擎中以相同光照复核，记录工单与复检报告。""",
        "02_normal_convention_and_rollback.md": """# 法线贴图手性、BC5 通道区分与原图哈希回滚规则
## 判读
记录烘焙器与引擎的切线空间和 Y 方向。仅凭颜色无法确认 DirectX 或 OpenGL 约定。使用已知凸起的局部在侧光下复核。
## BC5
BC5 保存 X、Y 两分量。蓝通道接近零只能提示候选编码。确认导入设置后从 XY 重建正 Z，再评估长度。禁止对候选 XY 图直接按损坏 RGB 法线归一化。
## 回滚
登记原图与派生图各自的哈希。保留原图路径；回滚时重新绑定原图，重算文件 SHA-256 并对照接件记录。""",
        "03_ticket_delivery_checklist.md": """# 外包返修工单验收与分层交付清单
## 工单记录
填写工单号、输入版本、负责人与复现条件。冻结帧圈选问题区域，写明引擎材质槽与预期结果。
## 复检与交付
- 对原图、返修图分别运行闸口并复核差异。
- 打开 PSD 核对可见性、蒙版、图层名称与合成预览。
- 交付前核对 ZIP 内的资产、清单、报告和规范。在工单登记交付版本、复核人及遗留项。"""},
    LEAF: {
        "01_foliage_mipmap_voronoi_spec.md": """# 植被透贴 Mipmap 去白边与 8-bit Alpha 零漂移规范
## 修复
输入使用 8-bit RGBA。收缩有效内部采样区，以最近内部像素的 RGB 填充边缘。保留原始 Alpha 字节。
## 验收
对解码后按行排列的 Alpha 字节计算修复前后 SHA-256，并逐字节比较。分别检查 Mip0、Mip2、Mip4 的边缘亮度差，在黑白底复核叶缘。将阈值和实测值写入报告。""",
        "02_lod_and_material_slot_budget.md": """# 树干/树枝/叶片材质槽隔离与 LOD 三角面预算
## 几何复核
登记目标平台、观察距离和每级 LOD 预算。使用 Blender 实检记录实际三角面数，区分源网格与简化预览。
## 材质槽
逐槽隔离树干、树枝与叶片，核对多边形分配、叶卡透明裁剪与双面设置。检查缺失 UV、未赋材质与退化面。将差异定位到具体 LOD 和材质名。""",
        "03_season_qa_review_workflow.md": """# 季相变体对照与多视图复核流程
## 季相对照
固定相机、光照、背景与曝光，逐一对照叶色、叶量、枝干轮廓和透明区域。登记季相、版本与资产哈希。
## 多视图复核
打开四视图检查远近轮廓。对问题叶簇冻结批注，附上观察方向和相机姿态；修复后用同一姿态复检并记录结果。"""}}
STARTER = {"01_workspace_spec.md": "# 工程规范\n\n## 交付目标\n填写目标平台、资产范围与版本约定。\n\n## 验收\n登记材质槽、预算、检查方法与交付责任人。\n"}


def safe_name(value):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(value).name).strip(" .")
    if not name or len(name) > 160 or Path(name).is_reserved():
        raise ValueError("Invalid filename")
    return name


def slug(value):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,59}", value) or Path(value).is_reserved():
        raise ValueError("Invalid workspace slug")
    return value


def roots(workspace):
    if workspace in NAMES:
        return ASSETS, DATA
    if not workspace.startswith("custom:"):
        raise ValueError("Unknown workspace")
    root = DATA / "workspaces" / slug(workspace[7:])
    if not (root / "workspace.json").is_file():
        raise ValueError("Unknown workspace")
    return root, root


def workspaces():
    rows = [dict(id=k, name=v) for k, v in NAMES.items()]
    for p in sorted((DATA / "workspaces").glob("*/workspace.json")):
        rows.append(json.loads(p.read_text(encoding="utf-8")))
    return {"workspaces": rows}


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + uuid.uuid4().hex)
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def create_workspace(name, slug_id=None):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Workspace name required")
    key = slug(slug_id or re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")[:48] or uuid.uuid4().hex[:12])
    path = DATA / "workspaces" / key
    with engine.transaction(DATA):
        if path.exists():
            raise ValueError("Workspace already exists")
        row = dict(id="custom:" + key, name=name.strip())
        with tempfile.TemporaryDirectory(dir=path.parent if path.parent.exists() else DATA) as tmp:
            staged = Path(tmp) / key
            (staged / "uploads").mkdir(parents=True)
            engine._manifest(staged, staged)
            atomic(staged / "docs" / "01_workspace_spec.md", STARTER["01_workspace_spec.md"])
            atomic(staged / "workspace.json", json.dumps(row, ensure_ascii=False))
            path.parent.mkdir(parents=True, exist_ok=True)
            os.rename(staged, path)
    return row


def belongs(row, workspace, catalog):
    if workspace == ALL or workspace.startswith("custom:"):
        return True
    key = row["asset_id"]
    visited = set()
    while key.startswith("repairs/"):
        if key in visited:
            return False
        visited.add(key)
        row = catalog.get(row["provenance"]["source"])
        if not row:
            return False
        key = row["asset_id"]
    if key.startswith("uploads/"):
        return key.split("/")[1] == workspace
    leaf = key.startswith("foliage/") or key.startswith("models/") and "chest" not in key or key.startswith("pbr_qa/") and "foliage" in key
    return workspace == (LEAF if leaf else PROP)


def search(workspace=ALL, q="", gate_status=None, **tags):
    catalog = engine.build_or_load_manifest(*roots(workspace))
    rows = [r for r in catalog.search(q, tags, gate_status, limit=10**9) if belongs(r, workspace, catalog)]
    facets = {k: {} for k in catalog.vocab.to_dict()}
    for row in rows:
        for key, values in row["tags"].items():
            for value in values:
                facets[key][value] = 1 + facets[key].get(value, 0)
    return dict(assets=rows, count=len(rows), vocab=catalog.vocab.to_dict(), facets=facets)


def asset(workspace, asset_id):
    assets, data = roots(workspace)
    catalog = engine.build_or_load_manifest(assets, data)
    row, path = engine.resolve_asset(assets, catalog, asset_id)
    if not belongs(row, workspace, catalog):
        raise ValueError("Asset outside active workspace")
    return row, path


def docs(workspace, filename=None, content=None):
    _, data = roots(workspace)
    folder = data / "docs" if workspace.startswith("custom:") else data / "docs" / workspace
    with engine.transaction(data):
        for key, seed in SPECS.get(workspace, STARTER).items():
            if not (folder / key).exists():
                atomic(folder / key, seed + "\n")
        if filename is not None:
            if filename != safe_name(filename) or Path(filename).suffix.lower() != ".md" or not isinstance(content, str):
                raise ValueError("Expected a Markdown filename and text")
            atomic(folder / filename, content)
        return {"docs": [dict(filename=p.name, content=p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.md"))]}


def ticket_path(workspace):
    roots(workspace)
    return DATA / "tickets" / (workspace.replace(":", "-") + ".json")


def read_tickets(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def save_tickets(path, rows):
    atomic(path, json.dumps(rows, ensure_ascii=False, indent=2) + "\n")


def tickets(workspace):
    path = ticket_path(workspace)
    with engine.transaction(roots(workspace)[1]):
        return {"tickets": [t for t in read_tickets(path) if not t.get("deleted")]}


def new_ticket(workspace, rows, title, groups, note=""):
    if not isinstance(title, str) or not title.strip() or not isinstance(note, str):
        raise ValueError("Expected ticket title and text note")
    prefix, start = {PROP: ("TK", 100), LEAF: ("VG", 200)}.get(workspace, ("TK", 0))
    number = max([start] + [int(row["ticket_id"].split("-")[1]) for row in rows]) + 1
    row = dict(ticket_id=f"{prefix}-{number:03}", title=title.strip(), version="V1",
               status="IN_REVIEW", groups=groups, note=note, revisions=[])
    rows.append(row)
    return row


def require_ticket(rows, ticket_id):
    for row in rows:
        if row["ticket_id"] == ticket_id and not row.get("deleted"):
            return row
    raise ValueError("Unknown ticket in this workspace")


def revision_evidence(workspace, ticket):
    assets, data = roots(workspace)
    catalog = selected(workspace, None)
    members = list(dict.fromkeys(k for group in ticket["groups"].values() for k in group))
    if not members:
        raise ValueError("工单尚无素材")
    # Follow repair provenance within this ticket, including repairs made through MCP.
    replacements = {}
    for row in catalog.values():
        key = row["asset_id"]
        source = row["provenance"].get("source")
        if row["provenance"].get("script") == "backend/ta_compute.py":
            replacements.setdefault(source, []).append(key)
    # Staged repair pairs are also valid deliverables. Seasonal comparisons
    # carry V2 labels too, so only include known repair pairs in this mapping.
    staged_fixes = {a: b for a, b in engine.PAIRS if b in members and
                    any(word in b for word in ("repaired", "healed", "defringed"))}
    staged_sources = {fixed: source for source, fixed in staged_fixes.items() if source in members}
    evidence = {}
    for original in members:
        key, seen = staged_sources.get(original, original), set()
        # Re-evaluate historical outputs through their source when the source
        # belongs to the ticket. Older outputs remain in the revision history.
        parent = catalog[key]["provenance"].get("source")
        if key.startswith("repairs/") and parent in members:
            key = parent
        if key not in replacements:
            key = staged_fixes.get(key, key)
        while key in replacements and key not in seen:
            seen.add(key)
            key = max(replacements[key], key=lambda k: ((assets / k).stat().st_mtime_ns, k))
        if key in evidence:
            continue
        row, path = engine.resolve_asset(assets, catalog, key)
        if engine.sha256_file(path) != row["sha256"]:
            raise ValueError("Asset changed since indexing: " + key)
        report = row.get("qa_summary") or {}
        if not report.get("checks"):
            report = engine.validate_game_asset(assets, data, key)
        evidence[key] = dict(asset_id=key, sha256=row["sha256"], gate_status=report["gate_status"])
        if seen:
            group = ticket["groups"].setdefault("返修产出", [])
            if key not in group:
                group.append(key)
    return list(evidence.values())


def ticket_groups(workspace, asset_ids):
    if not isinstance(asset_ids, list):
        raise ValueError("Expected asset_ids list")
    groups = {}
    labels = {"mesh_3d":"模型", "layered_psd":"分层", "render_proof":"对照",
              "foliage_rgba":"透贴", "pbr_texture":"贴图"}
    for key, asset_row in selected(workspace, asset_ids).items():
        groups.setdefault(labels[asset_row["tags"]["asset_type"][0]], []).append(key)
    return groups


def update_ticket(workspace, title=None, asset_ids=None, note=None, ticket_id=None, action=None):
    path = ticket_path(workspace)
    with engine.transaction(roots(workspace)[1]):
        rows = read_tickets(path)
        if action is None and ticket_id is None:
            groups = ticket_groups(workspace, asset_ids)
            ticket = new_ticket(workspace, rows, title, groups, "" if note is None else note)
        else:
            ticket = require_ticket(rows, ticket_id)
            if action == "delete":
                # Keep the identifier reserved for stale clients and preserve review history.
                ticket["deleted"] = True
                save_tickets(path, rows)
                return {"deleted": ticket_id}
            if action == "update":
                if title is not None:
                    if not isinstance(title, str) or not title.strip():
                        raise ValueError("Expected ticket title")
                    ticket["title"] = title.strip()
                if note is not None:
                    if not isinstance(note, str):
                        raise ValueError("Expected text note")
                    ticket["note"] = note
                if asset_ids is not None:
                    ticket["groups"] = ticket_groups(workspace, asset_ids)
                    ticket["status"] = "IN_REVIEW"
                    ticket.pop("gate_status", None)
                save_tickets(path, rows)
                return {"ticket": ticket}
            if action not in ("approve", "submit_revision"):
                raise ValueError("Unknown ticket action")
            evidence = revision_evidence(workspace, ticket)
            verdicts = {entry["gate_status"] for entry in evidence}
            gate = next(s for s in ("BLOCKED", "WARN", "PASS") if s in verdicts)
            if action == "approve":
                if gate == "BLOCKED":
                    raise ValueError("闸口阻断，无法批准")
                ticket["status"] = "APPROVED"
            else:
                ticket["version"] = "V" + str(int(ticket["version"][1:]) + 1)
                ticket["status"] = "BLOCKED" if gate == "BLOCKED" else "IN_REVIEW"
            ticket["gate_status"] = gate
            ticket["revisions"].append(dict(version=ticket["version"], action=action,
                                             gate_status=gate, assets=evidence, timestamp=time.time()))
        save_tickets(path, rows)
        return {"ticket": ticket}


def upload(workspace, filename, data_b64, asset_type=None, material_slot=None, ticket_id=None):
    assets, data = roots(workspace)
    name = safe_name(filename)
    ext = Path(name).suffix.lower()
    formats = {".png":"PNG", ".jpg":"JPEG", ".jpeg":"JPEG", ".webp":"WEBP", ".psd":"PSD"}
    mesh = ext in (".glb", ".fbx", ".blend")
    if not mesh and ext not in formats:
        raise ValueError("Unsupported file extension")
    raw = base64.b64decode(data_b64, validate=True)
    if not 0 < len(raw) <= 48 * 1024**2:
        raise ValueError("File size outside allowed range")
    digest = hashlib.sha256(raw).hexdigest()
    folder = assets / "uploads"
    if workspace in NAMES:
        folder /= workspace
    folder.mkdir(parents=True, exist_ok=True)
    with engine.transaction(data), tempfile.TemporaryDirectory(dir=folder) as tmp:
        path = ticket_path(workspace)
        tickets_on_disk = read_tickets(path)
        ticket = (require_ticket(tickets_on_disk, ticket_id) if ticket_id is not None else
                  next((t for t in tickets_on_disk if not t.get("deleted") and t["title"] == "默认工单"), None))
        if ticket is None:
            ticket = new_ticket(workspace, tickets_on_disk, "默认工单", {})
        staged = Path(tmp) / name
        staged.write_bytes(raw)
        dest = folder / name
        if dest.exists() and engine.sha256_file(dest) != digest:
            dest = folder / digest / name
        key = dest.relative_to(assets).as_posix()
        out = data / "diagnostics" / digest
        meta = {}
        preview = ta._url(dest)
        if mesh:
            kind = "mesh_3d"
            meta = ta.run_blender_mesh_inspect(staged, out, True)
            meta.update(source_sha256=digest, source_path=str(dest))
            preview = meta["sheet_url"]
        else:
            with Image.open(staged) as im:
                if im.format != formats[ext]:
                    raise ValueError("File extension and decoded format disagree")
                im.load()
                kind = "layered_psd" if ext == ".psd" else asset_type or ("foliage_rgba" if workspace == LEAF and "A" in im.getbands() else "render_proof")
                if kind == "foliage_rgba" and ("A" not in im.getbands() and "transparency" not in im.info or ext == ".png" and raw[24] == 16):
                    raise ValueError("Foliage byte-lock requires an 8-bit alpha channel")
                if ext == ".psd":
                    out.mkdir(parents=True, exist_ok=True)
                    im.convert("RGBA").save(out / "composite.png")
                    preview = ta._url(out / "composite.png")
        if asset_type and asset_type != kind or not mesh and ext != ".psd" and kind not in ("pbr_texture","render_proof","foliage_rgba"):
            raise ValueError("Incompatible asset type")
        tags = dict(asset_type=[kind], material_slot=[material_slot or ("leaves" if kind == "foliage_rgba" else "environment")], qa_state=["UNVERIFIED"])
        _, errors = engine.ASSETSPARK_VOCAB.validate(tags)
        if errors:
            raise ValueError(", ".join(errors))
        catalog = engine._manifest(assets, data)
        dest.parent.mkdir(parents=True, exist_ok=True)
        created = not dest.exists()
        if created:
            os.replace(staged, dest)
        try:
            row = catalog.upsert_asset(key, tags=tags, preview_url=preview, metadata=meta, version="V1",
                provenance=dict(source=workspace, script="upload"), gate_status="UNVERIFIED", qa_summary={})
            group = ticket["groups"].setdefault("上传素材", [])
            if key not in group:
                group.append(key)
                if ticket["status"] == "APPROVED":
                    ticket["status"] = "IN_REVIEW"
                ticket.pop("gate_status", None)
            previous_manifest = catalog.manifest_path.read_text(encoding="utf-8")
            catalog.save()
            try:
                save_tickets(path, tickets_on_disk)
            except Exception:
                atomic(catalog.manifest_path, previous_manifest)
                raise
        except Exception:
            if created:
                dest.unlink()
            raise
    return dict(ok=True, asset=row, ticket_id=ticket["ticket_id"])


def validate(workspace, asset_id, auto_fix=False, params=None):
    asset(workspace, asset_id)
    return engine.validate_game_asset(*roots(workspace), asset_id, auto_fix, params)


def selected(workspace, asset_ids):
    rows = {r["asset_id"]:r for r in search(workspace)["assets"]}
    if asset_ids is None:
        return rows
    if not isinstance(asset_ids, list) or any(k not in rows for k in asset_ids):
        raise ValueError("Expected asset IDs from this workspace")
    return {k:rows[k] for k in asset_ids}


def batch(workspace, asset_ids, auto_fix=False, policy=None):
    policy = engine.gate_policy(policy)
    results = []
    counts = dict(PASS=0, WARN=0, BLOCKED=0, ERROR=0)
    for key in selected(workspace, asset_ids):
        start = time.perf_counter()
        try:
            report = engine.validate_game_asset(*roots(workspace), key, auto_fix, policy)
            status = report["gate_status"]
        except Exception as exc:
            report, status = {"error":str(exc)}, "ERROR"
        counts[status] += 1
        results.append(dict(asset_id=key, status=status, elapsed_ms=(time.perf_counter()-start)*1000, report=report))
    return dict(results=results, summary=counts, policy=policy)


def bundle(workspace, asset_ids=None, policy=None):
    _, data = roots(workspace)
    with engine.transaction(data):
        return _bundle(workspace, asset_ids, policy)


def _bundle(workspace, asset_ids, policy):
    keys = list(selected(workspace, asset_ids))
    report = batch(workspace, keys, policy=policy)
    rows = selected(workspace, keys)
    assets, _ = roots(workspace)
    folder = DATA / "exports"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / (workspace.replace(":", "-") + "-" + uuid.uuid4().hex[:12] + ".zip")
    tmp = dest.with_suffix(".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as archive:
            for key, row in rows.items():
                path = assets / key
                if engine.sha256_file(path) != row["sha256"]:
                    raise ValueError("File changed since indexing: " + key)
                archive.write(path, "assets/" + key)
            archive.writestr("manifest_subset.json", json.dumps(dict(workspace=workspace, assets=list(rows.values())), ensure_ascii=False, indent=2))
            archive.writestr("qa_report.json", json.dumps(report, ensure_ascii=False, indent=2))
            for doc in docs(workspace)["docs"]:
                archive.writestr("docs/" + doc["filename"], doc["content"])
            count = len(archive.namelist())
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dict(ok=True, filename=dest.name, download_url=ta._url(dest), size_kb=dest.stat().st_size/1024, file_count=count)
