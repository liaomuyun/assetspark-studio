"""Run the standalone offline workbench at http://127.0.0.1:8791/."""
import json
import mimetypes
import platform
import shutil
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

sys.dont_write_bytecode = True
from mcp_server import assetspark_mcp as studio
from backend import workspaces as ws, library_api

ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
SHARED = ROOT.parent / "spark-core" / "web_kit"
TOOL_ROUTES = {
    "validate_asset": "/api/validate-asset",
    "repair_foliage_voronoi": "/api/repair/voronoi",
    "audit_pbr_texture": "/api/audit/pbr",
    "blender_inspect_mesh": "/api/blender/inspect",
    "check_asset_multiview": "/api/multiview-report",
    "freeze_frame_annotate": "/api/annotate",
}


def health():
    return dict(python_version=platform.python_version(), blender_path=str(studio.BLENDER),
                blender_available=studio.BLENDER.is_file(), manifest_count=len(studio.manifest().to_dict()["assets"]),
                mcp_tool_count=len(studio.SERVER.list_tools()))


def workspace_canvas(workspace, payload=None):
    _, data = ws.roots(workspace)
    if workspace != ws.ALL and workspace in ws.NAMES:
        data = data / "canvases" / workspace
    if payload is not None:
        return studio.engine.save_studio_canvas(data, payload)
    if (data / "assetspark_pipeline.canvas").exists() or workspace == ws.ALL:
        return studio.engine.get_or_init_canvas(data)
    graph = {"nodes":[], "edges":[], "sparkMeta":{"workspace":workspace}}
    if workspace in ws.NAMES:
        template = studio.canvas()
        ids = {r["asset_id"] for r in ws.search(workspace)["assets"]}
        graph["nodes"] = [n for n in template["nodes"] if n["spark"].get("asset_id") in ids or "action" in n["spark"]]
        nodes = {n["id"] for n in graph["nodes"]}
        graph["edges"] = [e for e in template["edges"] if {e["fromNode"], e["toNode"]} <= nodes]
    return studio.engine.save_studio_canvas(data, graph)


def action(path, workspace, body):
    key = body["asset_id"]
    row, source = ws.asset(workspace, key)
    _, data = ws.roots(workspace)
    out = data / "diagnostics" / row["sha256"][:16]
    if path == "/api/validate-asset":
        return ws.validate(workspace, **body)
    if path == "/api/multiview-report":
        if row["tags"]["asset_type"] == ["mesh_3d"]:
            if workspace in ws.NAMES:
                return studio.multiview(key)
            if row["metadata"].get("sheet_url"):
                return {"sheet_url":row["metadata"]["sheet_url"]}
            return studio.ta.run_blender_mesh_inspect(source, out, True)
        return studio.ta.build_2d_multiview_sheet(source, out)
    if path == "/api/annotate":
        if body.get("media_kind") == "3d" and not (body.get("image_b64") and isinstance(body.get("camera_pose"), dict)):
            raise ValueError("3D capture requires image and pose")
        args = dict(body, asset_version=row["version"])
        args.pop("image_path", None)
        if not args.get("image_b64"):
            args["image_path"] = source
        return studio.engine.create_studio_annotation(data, args)
    if path == "/api/repair/voronoi" and row["tags"]["asset_type"] == ["foliage_rgba"]:
        return studio.ta.run_foliage_voronoi_repair(source, out, body.get("erode_px", 2))
    if path == "/api/audit/pbr" and row["tags"]["asset_type"][0] in ("pbr_texture", "foliage_rgba"):
        return studio.ta.run_pbr_texture_audit(source, out, body.get("map_type","auto"), body.get("auto_fix",False))
    if path == "/api/blender/inspect" and row["tags"]["asset_type"] == ["mesh_3d"]:
        return studio.ta.run_blender_mesh_inspect(source, out, body.get("render_multiview", False))
    raise ValueError("Unsupported asset type")


def scoped_rpc(workspace, request):
    # Keep protocol framing and schema validation in the same kernel as stdio.
    kernel = studio.MCPServerKernel(studio.SERVER.name, "1.0.0")
    for tool in studio.SERVER.list_tools():
        name = tool["name"]
        short = name.removeprefix("assetspark_")
        if short == "manifest_search":
            def handler(limit=200, **args):
                result = ws.search(workspace, **args)
                result["assets"] = result["assets"][:max(0,limit)]
                result["count"] = len(result["assets"])
                return result
        elif short == "canvas_io":
            def handler(action="load", data=None):
                return workspace_canvas(workspace, data if action == "save" else None)
        else:
            def handler(_path=TOOL_ROUTES[short], **args):
                return action(_path, workspace, args)
        kernel.register_tool(name, tool["description"], tool["inputSchema"], handler)
    validate = next(t for t in studio.SERVER.list_tools() if t["name"] == "assetspark_validate_asset")
    kernel.register_tool("as_validate_asset", validate["description"], validate["inputSchema"],
                         lambda **args: action("/api/validate-asset", workspace, args))
    for uri, label, getter in (("manifest","Asset Vault",lambda:ws.search(workspace)),
                               ("canvas/default","Production canvas",lambda:workspace_canvas(workspace))):
        kernel.register_resource("assetspark://"+uri,label,label,"application/json",getter)
    return kernel.handle_rpc(request)


class Handler(BaseHTTPRequestHandler):
    def headers_for(self, status, kind, length):
        self.send_response(status)
        self.send_header("Content-Type",kind)
        self.send_header("Content-Length",str(length))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.end_headers()

    def output(self, data, status=200):
        encoded = json.dumps(data,ensure_ascii=False,allow_nan=False).encode("utf-8")
        self.headers_for(status,"application/json; charset=utf-8",len(encoded))
        self.wfile.write(encoded)

    def static(self, path):
        parts = path.lstrip("/").split("/")
        folder = PUBLIC
        if parts[0] in ("shared","data"):
            folder = SHARED if parts.pop(0)=="shared" else studio.DATA
        target = folder.joinpath(*parts).resolve()
        if not target.is_relative_to(folder.resolve()) or any(":" in p or "\\" in p or p.startswith(".") for p in parts):
            raise ValueError("Invalid path")
        if not target.is_file():
            raise FileNotFoundError(path)
        kind = {".js":"text/javascript",".glb":"model/gltf-binary",".canvas":"application/json"}.get(
            target.suffix,mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        with target.open("rb") as stream:
            self.headers_for(200,kind,target.stat().st_size)
            shutil.copyfileobj(stream,self.wfile)

    def dispatch(self, post):
        url = urlsplit(self.path)
        path = unquote(url.path)
        query = parse_qs(url.query)
        workspace = query.get("workspace", [ws.PROP if path.startswith("/api/library/") else ws.ALL])[-1]
        if post:
            if self.headers.get("Origin") and urlsplit(self.headers["Origin"]).netloc != self.headers.get("Host"):
                return self.output({"error":"Invalid origin"},403)
            if self.headers.get_content_type() != "application/json":
                return self.output({"error":"Expected application/json"},415)
            size = int(self.headers.get("Content-Length",0))
            if not 0 < size <= (65 if path == "/api/assets/upload" else 32)*1024*1024:
                return self.output({"error":"Invalid body length"},413)
            body = json.loads(self.rfile.read(size))
            if not isinstance(body,dict):
                raise ValueError("Expected JSON object")
            if path == "/api/workspaces":
                return self.output(ws.create_workspace(body["name"], body.get("slug")))
            scoped = {"/api/tickets":ws.update_ticket, "/api/assets/upload":ws.upload, "/api/docs":ws.docs, "/api/batch/validate":ws.batch,
                      "/api/export/bundle":ws.bundle}
            if path in scoped:
                return self.output(scoped[path](**body))
            if path.startswith("/api/library/"):
                if body.get("workspace", workspace) != workspace:
                    raise ValueError("Workspace mismatch")
                return self.output(library_api.dispatch(workspace, path.split("/")[-1], body, post=True))
            workspace = body.pop("workspace", workspace)
            if path == "/api/mcp/rpc":
                reply = (scoped_rpc(workspace, body) if workspace != ws.ALL or
                         body.get("params", {}).get("name") == "as_validate_asset" else studio.SERVER.handle_rpc(body))
                if reply is None:
                    return self.headers_for(204,"application/json",0)
                return self.output(reply)
            if path == "/api/canvas":
                return self.output(workspace_canvas(workspace, body))
            if path in TOOL_ROUTES.values():
                return self.output(action(path, workspace, body))
            raise FileNotFoundError(path)
        if path == "/api/workspaces":
            return self.output(ws.workspaces())
        if path.startswith("/api/library/"):
            return self.output(library_api.dispatch(workspace, path.split("/")[-1], {k:v[-1] for k,v in query.items()}))
        if path == "/api/tickets":
            return self.output(ws.tickets(workspace))
        if path == "/api/docs":
            return self.output(ws.docs(workspace))
        if path == "/api/annotation/latest":
            asset_id = parse_qs(url.query).get("asset_id",[""])[0]
            ws.asset(workspace, asset_id)
            return self.output({"packet":studio.engine.latest_annotation(ws.roots(workspace)[1],asset_id)})
        if path == "/api/manifest":
            filters = {k:v[-1] for k,v in parse_qs(url.query).items()
                       if k in ("q","asset_type","material_slot","series","gate_status")}
            return self.output(ws.search(workspace, **filters))
        getters = {"/api/health":health,"/api/canvas":lambda: workspace_canvas(workspace),
                   "/api/mcp/tools":lambda:{"tools":studio.SERVER.list_tools()},
                   "/api/mcp/config":lambda:studio.CONFIG}
        if path in getters:
            return self.output(getters[path]())
        self.static("/index.html" if path=="/" else path)

    def handle_request(self, post):
        try:
            self.dispatch(post)
        except (ConnectionResetError,BrokenPipeError,ConnectionAbortedError):
            pass
        except PermissionError as exc:
            self.output({"error": "File access denied: " + str(exc.filename)},403)
        except FileNotFoundError as exc:
            self.output({"error":str(exc)},404)
        except (TypeError,KeyError,ValueError) as exc:
            self.output({"error":str(exc)},400)
        except Exception as exc:
            traceback.print_exc()
            self.output({"error":str(exc)},500)

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)


if __name__ == "__main__":
    studio.manifest()
    studio.canvas()
    with ThreadingHTTPServer(("127.0.0.1",8791),Handler) as server:
        server.serve_forever()
