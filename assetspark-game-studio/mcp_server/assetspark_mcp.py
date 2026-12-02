"""AssetSpark tools shared by the HTTP workbench and local stdio clients."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT))
from backend import studio_engine as engine
from backend import ta_compute as ta
from spark_core import MCPServerKernel, build_client_config

ASSETS = ROOT / "public" / "assets"
DATA = ROOT / "data"
BLENDER = ta.BLENDER
SERVER = MCPServerKernel("assetspark-game-ta-mcp", "1.0.0")
CONFIG = build_client_config(SERVER.name, sys.executable, str(Path(__file__).resolve()), str(ROOT))


def manifest():
    return engine.build_or_load_manifest(ASSETS, DATA)


def search(q="", asset_type=None, material_slot=None, series=None, gate_status=None, limit=200):
    catalog = manifest()
    tags = {k:v for k,v in dict(asset_type=asset_type,material_slot=material_slot,series=series).items() if v}
    rows = catalog.search(q,tags,gate_status,limit)
    return dict(assets=rows,count=len(rows),vocab=catalog.vocab.to_dict(),facets=catalog.list_facets())


def validate(asset_id, auto_fix=False, params=None):
    return engine.validate_game_asset(ASSETS,DATA,asset_id,auto_fix,params)


def asset(asset_id, kinds=None):
    row, path = engine.resolve_asset(ASSETS,manifest(),asset_id)
    if kinds and row["tags"]["asset_type"][0] not in kinds:
        raise ValueError("Unsupported asset type for this tool")
    return row, path


def repair(asset_id, erode_px=2):
    row, path = asset(asset_id, ["foliage_rgba"])
    return ta.run_foliage_voronoi_repair(path,DATA/"diagnostics"/row["sha256"][:16],erode_px)


def pbr(asset_id, map_type="auto", auto_fix=False):
    row,path = asset(asset_id, ["pbr_texture","foliage_rgba"])
    return ta.run_pbr_texture_audit(path,DATA/"diagnostics"/row["sha256"][:16],map_type,auto_fix)


def blender(asset_id, render_multiview=False):
    row,path = asset(asset_id, ["mesh_3d"])
    return ta.run_blender_mesh_inspect(path, DATA/"diagnostics"/row["sha256"][:16],render_multiview)


def multiview(asset_id):
    row,path = asset(asset_id)
    if row["tags"]["asset_type"] == ["mesh_3d"]:
        sheet = ASSETS/"multiview"/(path.stem+"_4view.png")
        if row["metadata"].get("sheet_url") and Path(row["metadata"]["sheet_path"]).is_file():
            report = {k:row["metadata"][k] for k in ("sheet_url", "sheet_path")}
        elif path.parent == ASSETS/"models" and sheet.is_file():
            report = {"sheet_path":str(sheet),"sheet_url":"/assets/multiview/"+sheet.name}
        else:
            report = blender(asset_id,True)
        gate = validate(asset_id)
        report.update(checks=gate["checks"],gate_status=gate["gate_status"])
        return report
    return ta.build_2d_multiview_sheet(path,DATA/"diagnostics"/row["sha256"][:16])


def annotate(asset_id, annotations, image_b64=None, media_kind="2d", camera_pose=None,
             asset_version=None, note="", target_action="validate_and_repair"):
    row,path = asset(asset_id)
    if media_kind=="3d" and (not image_b64 or not isinstance(camera_pose,dict)):
        raise ValueError("3D annotations require a captured frame and camera_pose")
    args = dict(asset_id=asset_id,asset_version=asset_version or row["version"],annotations=annotations,
                media_kind=media_kind,camera_pose=camera_pose,note=note,target_action=target_action)
    if image_b64:
        args["image_b64"] = image_b64
    else:
        args["image_path"] = path
    return engine.create_studio_annotation(DATA,args)


def canvas(action="load",data=None):
    if action=="load":
        return engine.get_or_init_canvas(DATA)
    if action=="save" and isinstance(data,dict):
        return engine.save_studio_canvas(DATA,data)
    raise ValueError("Expected load or save with a canvas object")


def tool(name, description, handler, fields, required=()):
    types = {"s":"string","b":"boolean","o":"object","a":"array","i":"integer"}
    schema = {key:{"type":types[value]} for key,value in fields.items()}
    if "annotations" in schema:
        schema["annotations"]["items"] = {"type":"object"}
    SERVER.register_tool("assetspark_"+name,description,{"type":"object","properties":schema,
                         "required":list(required),"additionalProperties":False},handler)


tool("manifest_search","Search measured assets by text, controlled vocabulary and gate.",search,
     dict(q="s",asset_type="s",material_slot="s",series="s",gate_status="s",limit="i"))
tool("validate_asset","Run asset gates and optionally repair and revalidate a derivative.",validate,
     dict(asset_id="s",auto_fix="b",params="o"),["asset_id"])
tool("repair_foliage_voronoi","Dilate RGB and verify byte-identical alpha.",repair,
     dict(asset_id="s",erode_px="i"),["asset_id"])
tool("audit_pbr_texture","Measure channel defects and optionally repair pixels.",pbr,
     dict(asset_id="s",map_type="s",auto_fix="b"),["asset_id"])
tool("blender_inspect_mesh","Inspect a staged mesh with Blender.",blender,
     dict(asset_id="s",render_multiview="b"),["asset_id"])
tool("check_asset_multiview","Generate a diagnostic sheet for an asset.",multiview,
     dict(asset_id="s"),["asset_id"])
tool("freeze_frame_annotate","Burn normalized annotations into a frozen frame.",annotate,
     dict(asset_id="s",annotations="a",image_b64="s",media_kind="s",camera_pose="o",asset_version="s",
          note="s",target_action="s"),["asset_id","annotations"])
tool("canvas_io","Load or save the production canvas.",canvas,dict(action="s",data="o"))

SERVER.register_resource("assetspark://manifest","Asset Vault","Staged asset catalog","application/json",
                         lambda:manifest().to_dict())
SERVER.register_resource("assetspark://canvas/default","Production canvas","Workspace graph","application/json",canvas)


if __name__ == "__main__":
    (Path(__file__).parent / "mcp_client_config.json").write_text(json.dumps(CONFIG,indent=2),encoding="utf-8")
    SERVER.run_stdio()
