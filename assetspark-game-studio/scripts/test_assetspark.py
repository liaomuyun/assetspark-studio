"""Acceptance checks. Production checks require the original staged showcase."""
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import io
import zipfile
import shutil
import struct
import urllib.request
from unittest.mock import patch
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT))
from backend import studio_engine as engine, ta_compute as ta
from mcp_server import assetspark_mcp as mcp
from scripts.stage_real_assets import FILES, MODELS
import server
from spark_core import resolve_active_context, validate_canvas

ASSETS, DATA = mcp.ASSETS, mcp.DATA
LEAF = "pbr_qa/sample_foliage_unpadded_rgba.png"
NORMAL = "pbr_qa/sample_normal_corrupt.png"


class Acceptance(unittest.TestCase):
    def setUp(self):
        DATA.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=DATA)
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)

    def required(self, key):
        path = ASSETS / key
        self.assertTrue(path.is_file(), "Missing required staged original or export: " + key)
        return path

    def test_vocab(self):
        _, errors = engine.ASSETSPARK_VOCAB.validate({"material_slot":["invented"]})
        self.assertTrue(errors)
        self.assertFalse(engine.ASSETSPARK_VOCAB.validate({"material_slot":["leaves"]})[1])

    def test_manifest(self):
        catalog = engine.build_or_load_manifest(ASSETS,self.out,force_rebuild=True)
        for group, names in FILES.items():
            for name in names:
                key = group+"/"+name
                digest = hashlib.sha256(self.required(key).read_bytes()).hexdigest()
                self.assertEqual(catalog.get(key)["sha256"],digest)
        for a,b in engine.PAIRS:
            self.assertEqual(catalog.get(a)["compare_pair_id"],b)
            self.assertEqual(catalog.get(b)["compare_pair_id"],a)
        self.assertEqual([r["asset_id"] for r in catalog.search("unpadded_rgba",{"asset_type":"foliage_rgba"})],[LEAF])

    def test_voronoi_mips_alpha(self):
        path = self.required(LEAF)
        report = ta.run_foliage_voronoi_repair(path,self.out)
        self.assertTrue(report["alpha_byte_identical"])
        self.assertEqual(report["alpha_sha_before"],report["alpha_sha_after"])
        for level in (0,2,4):
            metric = f"mip{level}_edge_delta"
            self.assertLess(report["after"][metric],report["before"][metric])
        with Image.open(path) as a, Image.open(report["repaired_path"]) as b:
            self.assertEqual(a.convert("RGBA").getchannel("A").tobytes(),b.getchannel("A").tobytes())
        print("Voronoi",report["before"],report["after"])

    def test_normal_repair(self):
        report = ta.run_pbr_texture_audit(self.required(NORMAL),self.out,auto_fix=True)
        self.assertEqual(report["gate_status"],"BLOCKED")
        self.assertIn(report["after_gate_status"],("PASS","WARN"))
        metric = "unit_length_deviation"
        self.assertLess(report["after_metrics"][metric],report["metrics"][metric])
        print("Normal mean deviation",report["metrics"][metric],report["after_metrics"][metric])

    def test_repair_gates(self):
        assets = self.out / "assets"
        (assets / "pbr_qa").mkdir(parents=True)
        for key in (LEAF, NORMAL):
            shutil.copyfile(ASSETS / key, assets / key)
        for name, value in (("ASSETS", assets), ("DATA", self.out)):
            override = patch.object(mcp, name, value)
            override.start()
            self.addCleanup(override.stop)
        for key in (LEAF,NORMAL):
            self.required(key)
            original = mcp.validate(key)
            self.assertEqual(original["gate_status"],"BLOCKED",original)
            repaired = mcp.validate(key,auto_fix=True)
            self.assertTrue(repaired["auto_fixed"],repaired)
            self.assertIn(repaired["gate_status"],("PASS","WARN"))
            again = mcp.validate(repaired["repaired_asset"])
            self.assertEqual(again["gate_status"],repaired["gate_status"])
            catalog = mcp.manifest()
            self.assertEqual(catalog.get(key)["gate_status"],"BLOCKED")
            self.assertEqual(catalog.get(repaired["repaired_asset"])["compare_pair_id"],key)

    def test_blender_exports(self):
        for name in MODELS:
            path = self.required("models/"+name+".glb")
            audit = json.loads((DATA/"blender_audits"/(name+".json")).read_text(encoding="utf-8"))
            live = ta.run_blender_mesh_inspect(path,self.out)
            self.assertTrue(live["blender_version"].startswith("4.5.14"))
            self.assertGreater(live["total_vertices"],0)
            self.assertEqual(live["total_triangles"],audit["exported_preview_triangles"])
            self.assertGreater(live["object_count"],0)
            self.assertTrue(live["material_slots"]["unique_names"])
            self.assertTrue(live["uv_layers"]["names"])
            with Image.open(self.required("multiview/"+name+"_4view.png")) as image:
                self.assertEqual(image.size,(768,768))
                for x,y in ((0,0),(384,0),(0,384),(384,384)):
                    self.assertGreater(np.asarray(image.crop((x,y+40,x+384,y+384))).std(axis=(0,1)).max(),1)
            print(name,"triangles",live["total_triangles"],"vertices",live["total_vertices"],
                  "material slots",live["material_slots"]["unique_names"])

    def test_multiview(self):
        report = ta.build_2d_multiview_sheet(self.required(LEAF),self.out)
        with Image.open(report["sheet_path"]) as sheet:
            self.assertEqual(sheet.size,(1024,512))
            sheet.verify()
        self.assertGreaterEqual(report["aggregate_audit_report"]["total_count"],6)

    def test_annotation_packets(self):
        # Generated frame exercises packet geometry independently of production source access.
        image = self.out/"frame.png"
        Image.new("RGB",(128,96),(11,16,24)).save(image)
        for kind in ("2d","3d"):
            pose = {"pos":[2,3,4],"target":[0,0,0]} if kind=="3d" else None
            packet = engine.create_studio_annotation(self.out,dict(asset_id="test-frame",asset_version="V1",
                image_path=image,media_kind=kind,camera_pose=pose,
                annotations=[{"type":"rect","bbox_norm":[.1,.2,.6,.8],"label":"Review"}]))
            self.assertEqual(packet["camera_pose"],pose)
            self.assertEqual(engine.latest_annotation(self.out,"test-frame")["packet_id"],packet["packet_id"])
            self.assertEqual(packet["mask_bbox_norm"],[.1,.2,.6,.8])
            png = Path(packet["annotated_path"]).read_bytes()
            self.assertEqual(hashlib.sha256(png).hexdigest(),packet["annotated_sha256"])
            self.assertEqual(base64.b64decode(packet["annotated_data_url"].split(",")[1]),png)

    def test_canvas(self):
        graph = engine.get_or_init_canvas(self.out)
        self.assertEqual(validate_canvas(graph),(True,[]))
        self.assertEqual(len(graph["nodes"]),7)
        self.assertEqual(resolve_active_context(graph,"node_tree_3d")["spark"]["asset_id"],"models/island_tree_02.glb")
        graph["sparkMeta"]["activeContextId"] = "node_chest_3d"
        engine.save_studio_canvas(self.out,graph)
        self.assertEqual(graph,engine.get_or_init_canvas(self.out))

    def stdio(self,requests):
        requests = [dict(jsonrpc="2.0",id=i+1,method=method,params=params) for i,(method,params) in enumerate(requests)]
        entry = self.out / "mcp_server" / "assetspark_mcp.py"
        entry.parent.mkdir()
        (self.out / "data").mkdir()
        shutil.copyfile(DATA / "manifest.json", self.out / "data" / "manifest.json")
        shutil.copyfile(ROOT / "mcp_server" / entry.name, entry)
        source = self.out / "public" / "assets" / LEAF
        source.parent.mkdir(parents=True)
        shutil.copyfile(ASSETS / LEAF, source)
        run = subprocess.run([sys.executable,"-B",str(entry)],
            input=b"".join(json.dumps(item).encode()+b"\n" for item in requests),capture_output=True,
            timeout=180,cwd=self.out,env=dict(os.environ,PYTHONDONTWRITEBYTECODE="1",PYTHONPATH=str(ROOT)),check=True)
        replies = [json.loads(line) for line in run.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies],[r["id"] for r in requests])
        return [r["result"] for r in replies]

    def test_stdio_protocol(self):
        init,tools,resources,rows = self.stdio([("initialize",{}),("tools/list",{}),("resources/list",{}),
            ("tools/call",{"name":"assetspark_manifest_search","arguments":{"q":"foliage"}})])
        self.assertEqual(init["serverInfo"]["name"],"assetspark-game-ta-mcp")
        self.assertEqual(len(tools["tools"]),8)
        self.assertEqual(len(resources["resources"]),2)
        self.assertFalse(rows["isError"])

    def test_stdio_production_tools(self):
        calls = ["validate_asset","repair_foliage_voronoi","check_asset_multiview"]
        replies = self.stdio([("tools/call",dict(name="assetspark_"+name,arguments={"asset_id":LEAF})) for name in calls])
        for reply in replies:
            self.assertFalse(reply["isError"],reply["structuredContent"].get("error"))
        gate,repair,sheet = [r["structuredContent"] for r in replies]
        self.assertEqual(gate["gate_status"],"BLOCKED")
        self.assertTrue(repair["alpha_byte_identical"])
        self.assertTrue(Path(sheet["sheet_path"]).is_file())

    def test_isolated_gate_transactions(self):
        # Keep analytical controls outside the production catalog and source acceptance checks.
        assets = self.out / "assets"
        group = assets / "pbr_qa"
        group.mkdir(parents=True)
        leaf = np.full((128,128,4),255,dtype=np.uint8)
        leaf[:,:,3] = 0
        leaf[29:99,29:99,3] = 160
        leaf[32:96,32:96] = (35,95,30,255)
        Image.fromarray(leaf).save(group/"control_foliage.png")
        Image.new("RGB",(64,64),(235,220,55)).save(group/"control_normal.png")
        catalog = self.out / "catalog"
        for key in ("pbr_qa/control_foliage.png","pbr_qa/control_normal.png"):
            gate = engine.validate_game_asset(assets,catalog,key)
            self.assertEqual(gate["gate_status"],"BLOCKED",gate)
            fixed = engine.validate_game_asset(assets,catalog,key,True)
            self.assertTrue(fixed["auto_fixed"],fixed)
            self.assertIn(fixed["gate_status"],("PASS","WARN"))
            again = engine.validate_game_asset(assets,catalog,fixed["repaired_asset"])
            self.assertEqual(again["gate_status"],fixed["gate_status"])
            manifest = engine.build_or_load_manifest(assets,catalog)
            original = manifest.get(key)
            self.assertEqual(original["compare_pair_id"],fixed["repaired_asset"])
            self.assertEqual(original["tags"]["qa_state"],["BLOCKED"])
            if "foliage" in key:
                self.assertTrue(fixed["metrics"]["alpha_byte_identical"])
                names = [f"mip{level}_edge_delta" for level in (0,2,4)]
                for name in names:
                    self.assertLess(fixed["metrics"][name],gate["metrics"][name])
                print("Control foliage (source, repaired)",[(gate["metrics"][n],fixed["metrics"][n]) for n in names],
                      "alpha",fixed["metrics"]["alpha_sha_after"])
            else:
                print("Control normal (source, repaired)",[(gate["metrics"][n],fixed["metrics"][n])
                      for n in ("unit_length_deviation","negative_z_percent")])


class WorkspaceHTTP(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=DATA)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copyfile(DATA / "manifest.json", self.root / "manifest.json")
        shutil.copytree(DATA / "tickets", self.root / "tickets")
        override = patch.object(server.ws, "DATA", self.root)
        override.start()
        self.addCleanup(override.stop)
        http = server.ThreadingHTTPServer(("127.0.0.1",0), server.Handler)
        self.addCleanup(http.server_close)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        self.url = "http://127.0.0.1:" + str(http.server_port)
        self.ws = self.call("workspaces", {"name":"QA test", "slug":"qa-test"})["id"]

    def call(self, route, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(self.url+"/api/"+route, data=data, headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req) as response:
            return json.load(response)

    def image(self):
        buf = io.BytesIO()
        Image.new("RGBA",(65,33),(35,95,30,255)).save(buf, format="PNG")
        raw = buf.getvalue()
        row = self.call("assets/upload",dict(workspace=self.ws, filename="leaf.png", asset_type="foliage_rgba",
            material_slot="leaves", data_b64=base64.b64encode(raw).decode()))["asset"]
        return raw, row

    def test_workspace_isolation(self):
        get = lambda key:self.call("manifest?workspace="+key)["assets"]
        a,b = get(server.ws.PROP),get(server.ws.LEAF)
        self.assertIn(NORMAL,[r["asset_id"] for r in a])
        self.assertIn(LEAF,[r["asset_id"] for r in b])
        self.assertTrue(set(r["asset_id"] for r in a).isdisjoint(r["asset_id"] for r in b))
        self.assertEqual(get(self.ws),[])
        self.assertIn(self.ws,[w["id"] for w in self.call("workspaces")["workspaces"]])

    def test_upload_and_index(self):
        raw,row = self.image()
        self.assertEqual(row["sha256"],hashlib.sha256(raw).hexdigest())
        self.assertEqual((row["width"],row["height"]),(65,33))
        self.assertEqual(self.call("manifest?workspace="+self.ws)["assets"],[row])
        with urllib.request.urlopen(self.url+row["preview_url"]) as res:
            self.assertEqual(res.read(),raw)

    def test_ticket_hierarchy(self):
        for workspace, counts in ((server.ws.PROP, [7, 8, 5]), (server.ws.LEAF, [10, 3])):
            tickets = self.call("tickets?workspace="+workspace)["tickets"]
            assets = {r["asset_id"] for r in self.call("manifest?workspace="+workspace)["assets"]}
            self.assertEqual(len(tickets), len(counts))
            for ticket, count in zip(tickets, counts):
                members = {k for group in ticket["groups"].values() for k in group}
                self.assertTrue(members <= assets)
                self.assertEqual(len(members), count)
        self.assertEqual(self.call("tickets?workspace="+self.ws)["tickets"], [])

    def test_ticket_create_upload(self):
        raw, row = self.image()
        default, = self.call("tickets?workspace="+self.ws)["tickets"]
        self.assertEqual(default["title"], "默认工单")
        self.assertEqual(default["groups"]["上传素材"], [row["asset_id"]])
        ticket = self.call("tickets", dict(workspace=self.ws, title="Review", note="Inspect edge",
                           asset_ids=[row["asset_id"]]))["ticket"]
        self.assertEqual(ticket["note"], "Inspect edge")
        args = dict(workspace=self.ws, ticket_id=ticket["ticket_id"], filename="second.png",
                    data_b64=base64.b64encode(raw).decode())
        uploaded = self.call("assets/upload", args)["asset"]
        self.call("assets/upload", args)
        rows = self.call("tickets?workspace="+self.ws)["tickets"]
        self.assertEqual(rows[0], default)
        self.assertEqual(rows[1]["groups"]["上传素材"], [uploaded["asset_id"]])
        with self.assertRaises(urllib.error.HTTPError):
            self.call("tickets", dict(workspace=self.ws, title="Foreign", asset_ids=[LEAF]))
        with self.assertRaises(urllib.error.HTTPError):
            self.call("assets/upload", dict(args, ticket_id="VG-201", filename="invalid.png"))
        self.assertEqual(self.call("manifest?workspace="+self.ws)["count"], 2)

    def test_ticket_edit_delete(self):
        raw, row = self.image()
        args = dict(workspace=self.ws, title="Review", asset_ids=[row["asset_id"]])
        created = self.call("tickets", args)["ticket"]
        target = dict(workspace=self.ws, ticket_id=created["ticket_id"])
        edited = self.call("tickets", dict(target, action="update", title="Final", note="Ready"))["ticket"]
        self.assertEqual((edited["title"], edited["note"], edited["groups"]), ("Final", "Ready", created["groups"]))
        self.call("tickets", dict(target, action="delete"))
        self.assertNotIn(created["ticket_id"], [t["ticket_id"] for t in self.call("tickets?workspace="+self.ws)["tickets"]])
        self.assertNotEqual(created["ticket_id"], self.call("tickets", args)["ticket"]["ticket_id"])
        with self.assertRaises(urllib.error.HTTPError):
            self.call("tickets", dict(target, action="update", note="Stale"))
        with urllib.request.urlopen(self.url+row["preview_url"]) as response:
            self.assertEqual(response.read(), raw)

    def test_ticket_submit_revision(self):
        raw = (ASSETS / LEAF).read_bytes()
        source = self.call("assets/upload", dict(workspace=self.ws, filename="foliage.png",
                           asset_type="foliage_rgba", data_b64=base64.b64encode(raw).decode()))
        args = dict(workspace=self.ws, ticket_id=source["ticket_id"])
        with self.assertRaises(urllib.error.HTTPError):
            self.call("tickets", dict(args, action="approve"))
        fixed = self.call("validate-asset", dict(workspace=self.ws, asset_id=source["asset"]["asset_id"], auto_fix=True))
        ticket = self.call("tickets", dict(args, action="submit_revision"))["ticket"]
        self.assertEqual((ticket["version"], ticket["status"]), ("V2", "IN_REVIEW"))
        repaired = fixed["repaired_asset"]
        digest = hashlib.sha256((self.root/"workspaces"/"qa-test"/repaired).read_bytes()).hexdigest()
        self.assertEqual(ticket["groups"]["返修产出"], [repaired])
        self.assertEqual(ticket["revisions"][0]["assets"], [
            dict(asset_id=repaired, sha256=digest, gate_status=fixed["gate_status"])])
        approved = self.call("tickets", dict(args, action="approve"))["ticket"]
        self.assertEqual((approved["version"], approved["status"]), ("V2", "APPROVED"))
        self.assertEqual(self.call("tickets?workspace="+self.ws)["tickets"], [approved])

    def test_edit_specs(self):
        for key, count in ((server.ws.PROP,3),(server.ws.LEAF,3),(self.ws,1)):
            self.assertEqual(len(self.call("docs?workspace="+key)["docs"]),count)
        for content in ("# 初稿","# 实测复核"):
            self.call("docs",dict(workspace=self.ws,filename="review.md",content=content))
            self.assertIn(dict(filename="review.md",content=content),self.call("docs?workspace="+self.ws)["docs"])

    def test_gate_policy(self):
        _, row = self.image()
        for strict,status in ((True,"FAIL"),(False,"WARN")):
            result = self.call("validate-asset",dict(workspace=self.ws,asset_id=row["asset_id"],params=dict(enforce_pot=strict)))
            self.assertEqual(next(c["status"] for c in result["checks"] if c["name"]=="POT"),status)
        raw = (ASSETS/engine.PAIRS[0][1]).read_bytes()
        leaf = self.call("assets/upload",dict(workspace=self.ws,filename="leaf2.png",asset_type="foliage_rgba",
            data_b64=base64.b64encode(raw).decode()))["asset"]
        for threshold in (.02,.25):
            result = self.call("validate-asset",dict(workspace=self.ws,asset_id=leaf["asset_id"],params=dict(halo_max=threshold)))
            for n in (0,2,4):
                check = next(c for c in result["checks"] if c["name"]==f"Mip{n} white halo")
                self.assertEqual(check["status"]=="PASS",result["metrics"][f"mip{n}_edge_delta"]<=threshold)

    def test_mesh_upload(self):
        positions = struct.pack("<9f",0,0,0,1,0,0,0,1,1)
        gltf = dict(asset={"version":"2.0"}, scene=0, scenes=[{"nodes":[0]}], nodes=[{"mesh":0}],
            meshes=[{"primitives":[{"attributes":{"POSITION":0}}]}], buffers=[{"byteLength":len(positions)}],
            bufferViews=[{"buffer":0,"byteLength":len(positions),"target":34962}],
            accessors=[{"bufferView":0,"componentType":5126,"count":3,"type":"VEC3","min":[0,0,0],"max":[1,1,1]}])
        chunk = json.dumps(gltf).encode()
        chunk += b" " * (-len(chunk)%4)
        glb = (struct.pack("<4sII",b"glTF",2,28+len(chunk)+len(positions)) +
            struct.pack("<I4s",len(chunk),b"JSON") + chunk +
            struct.pack("<I4s",len(positions),b"BIN\0") + positions)
        row = self.call("assets/upload",dict(workspace=self.ws,filename="triangle.glb",
            data_b64=base64.b64encode(glb).decode()))["asset"]
        self.assertEqual(row["metadata"]["total_triangles"],1)
        self.assertTrue(row["metadata"]["blender_version"].startswith("4.5.14"))
        with urllib.request.urlopen(self.url+row["preview_url"]) as res, Image.open(io.BytesIO(res.read())) as sheet:
            self.assertEqual(sheet.size,(768,768))
            sheet.verify()
        live = self.call("blender/inspect", dict(workspace=self.ws, asset_id=row["asset_id"], render_multiview=True))
        self.assertEqual(live["total_triangles"], 1)
        with urllib.request.urlopen(self.url+live["sheet_url"]) as res, Image.open(io.BytesIO(res.read())) as sheet:
            self.assertEqual(sheet.size, (768, 768))
            sheet.verify()
        print("Uploaded GLB",row["metadata"]["blender_version"],row["metadata"]["total_vertices"],"vertices,",row["metadata"]["total_triangles"],"triangle")

    def test_batch_bundle(self):
        raw,row = self.image()
        args = dict(workspace=self.ws,asset_ids=[row["asset_id"]])
        report = self.call("batch/validate",args)
        self.assertEqual(report["summary"]["WARN"],1)
        self.assertGreater(report["results"][0]["elapsed_ms"],0)
        delivery = self.call("export/bundle",args)
        with urllib.request.urlopen(self.url+delivery["download_url"]) as res:
            archive = res.read()
        self.assertEqual(delivery["size_kb"],len(archive)/1024)
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.read("assets/"+row["asset_id"]),raw)
            self.assertEqual(json.loads(z.read("qa_report.json"))["summary"],report["summary"])
            self.assertEqual(json.loads(z.read("manifest_subset.json"))["assets"][0]["sha256"],row["sha256"])
            self.assertIn("docs/01_workspace_spec.md",z.namelist())
            self.assertEqual(delivery["file_count"],len(z.namelist()))
        print("HTTP bundle bytes",len(archive),"files",delivery["file_count"])


    def library(self, route, body=None, **filters):
        return self.call("library/"+route+"?"+urllib.parse.urlencode(dict(workspace=self.ws, **filters)), body)

    def test_library_query(self):
        raw, row = self.image()
        key = row["asset_id"]
        query = lambda **kw: self.library("query", **kw)["items"]
        for filters in (dict(q="leaf"), dict(q="leaf", search_mode="ai"), dict(folder="uploads"),
                        dict(date_range="today"), dict(date_range="7d"), dict(date_range="30d"),
                        dict(size_bucket="under_1k"), dict(fmt="PNG", asset_type="foliage_rgba"),
                        dict(color_hex="#235f1e")):
            with self.subTest(filters=filters):
                self.assertEqual([r["asset_id"] for r in query(**filters)], [key])
        self.assertGreater(query(q="leaf", search_mode="ai")[0]["ai_score"], 0)
        self.assertEqual(query(size_bucket="2k_plus"), [])
        self.assertEqual(query(folder="models"), [])
        self.assertEqual(query(annotated="yes"), [])
        self.call("annotate?workspace="+self.ws,dict(asset_id=key,annotations=[
            dict(type="rect",bbox_norm=[.1,.1,.5,.6],label="leaf edge",severity="note")]))
        response = self.library("query", annotated="yes")
        self.assertEqual(response["items"][0]["annotation_count"],1)
        mark = response["annotations_by_asset"][key][0]
        self.assertEqual(mark["label"],"leaf edge")
        self.assertEqual(urllib.request.urlopen(self.url+mark["annotated_url"]).read(8), bytes.fromhex("89504e470d0a1a0a"))
        self.assertEqual(query(annotated="no"),[])
        self.assertEqual(len(query(scope="annotated")),1)
        before = self.call("library/query?workspace="+server.ws.PROP)
        self.assertNotIn(key,before["annotations_by_asset"])
        for field,attr in (("title","title"),("size_bytes","size_bytes"),("pixels","pixel_area")):
            for direction in ("asc","desc"):
                items=self.call("library/query?workspace="+server.ws.PROP+"&sort_by="+field+"&sort_dir="+direction)["items"]
                values=[r[attr].casefold() if field=="title" else r[attr] for r in items]
                self.assertEqual(values,sorted(values,reverse=direction=="desc"))

    def test_library_bookmarks_meta_and_notes(self):
        _, row = self.image()
        key=row["asset_id"]
        self.library("favorite",dict(asset_id=key,enabled=True))
        self.assertEqual(self.library("query",scope="favorites")["items"][0]["asset_id"],key)
        self.library("folder-favorite",dict(folder="uploads",enabled=True))
        self.library("shortcut",dict(action="add",kind="asset",target=key,label="Pinned"))
        self.library("meta",dict(asset_id=key,custom_tags=["edge"],description="Review"))
        self.library("meta",dict(asset_id=key,description="Reviewed"))
        notes=self.library("note",dict(action="add",asset_id=key,text="Keep alpha"))["notes"][key]
        q=self.library("query")
        item=q["items"][0]
        self.assertEqual((item["custom_tags"],item["description"],item["notes"][0]["text"]),(["edge"],"Reviewed","Keep alpha"))
        self.assertEqual(q["library_state"]["favorite_folders"],["uploads"])
        self.assertEqual(q["library_state"]["shortcuts"][0]["label"],"Pinned")
        self.library("note",dict(action="delete",asset_id=key,note_id=notes[0]["note_id"]))
        self.library("favorite",dict(asset_id=key,enabled=False))
        self.library("folder-favorite",dict(folder="uploads",enabled=False))
        self.library("shortcut",dict(action="remove",target=key))
        state=self.library("query")["library_state"]
        for k in ("favorites","favorite_folders","shortcuts"):
            self.assertEqual(state[k],[])
        self.assertEqual(state["notes"][key],[])
        with self.assertRaises(urllib.error.HTTPError):
            self.library("favorite",dict(asset_id=NORMAL,enabled=True))

    def test_library_agent_reference(self):
        _, row=self.image()
        key=row["asset_id"]
        self.library("note",dict(action="add",asset_id=key,text="Review alpha"))
        items=[dict(kind="asset",target=key),dict(kind="folder",target="uploads")]
        added=self.library("agent-ref",dict(action="add",items=items))
        ref=self.library("agent-ref",dict(action="build"))["reference"]
        self.assertEqual(added["reference"],ref)
        self.assertEqual(ref["at_refs"],["@asset:"+key,"@folder:uploads"])
        for snippet in (key,row["sha256"],"Review alpha","assetspark-studio"):
            self.assertIn(snippet,ref["markdown"])
        rpc=ref["mcp_rpc_example"]
        self.assertEqual(rpc["params"],dict(name="as_validate_asset",arguments=dict(asset_id=key)))
        reply=self.call("mcp/rpc?workspace="+self.ws,rpc)
        self.assertIn("result",reply)
        self.assertFalse(reply["result"].get("isError"))
        self.assertEqual(len(self.library("agent-ref",dict(action="remove",**items[0]))["agent_tray"]),1)
        self.assertEqual(self.library("agent-ref",dict(action="clear"))["reference"]["ref_count"],0)

    def test_library_versions(self):
        self.assertEqual(self.library("versions")["chains"],[])
        _,row=self.image()
        ticket=self.call("tickets?workspace="+self.ws)["tickets"][0]
        self.call("tickets",dict(workspace=self.ws,ticket_id=ticket["ticket_id"],action="submit_revision"))
        history=self.library("versions")["chains"]
        evidence=next(c for c in history if c["kind"]=="ticket")["revisions"][-1]["assets"][0]
        self.assertEqual(evidence["sha256"],row["sha256"])
        pairs=self.call("library/versions?workspace="+server.ws.PROP)["chains"]
        pair=next(c for c in pairs if c["kind"]=="pair" and c["revisions"][0]["asset_id"]==NORMAL)
        self.assertTrue(pair["before_url"] and pair["after_url"])
        original=urllib.request.urlopen(self.url+pair["rollback_url"]).read()
        self.assertEqual(hashlib.sha256(original).hexdigest(),pair["revisions"][0]["sha256"])


    def test_library_generated_repair_history(self):
        raw=(ASSETS / LEAF).read_bytes()
        uploaded=self.call("assets/upload",dict(workspace=self.ws,filename="leaf.png",asset_type="foliage_rgba",
                           data_b64=base64.b64encode(raw).decode()))
        repaired=self.call("validate-asset",dict(workspace=self.ws,asset_id=uploaded["asset"]["asset_id"],auto_fix=True))
        self.call("tickets",dict(workspace=self.ws,ticket_id=uploaded["ticket_id"],action="submit_revision"))
        chains=self.library("versions")["chains"]
        pair=next(c for c in chains if c["kind"]=="pair")
        self.assertEqual(pair["asset_id"],repaired["repaired_asset"])
        self.assertEqual(pair["gate_status"],repaired["gate_status"])
        with urllib.request.urlopen(self.url+pair["after_url"]) as response:
            self.assertEqual(hashlib.sha256(response.read()).hexdigest(),pair["sha256"])
        with urllib.request.urlopen(self.url+pair["rollback_url"]) as response:
            self.assertEqual(response.read(),raw)
        evidence=next(c for c in chains if c["kind"]=="ticket")["revisions"][-1]["assets"][0]
        self.assertEqual((evidence["before_url"],evidence["after_url"]),(pair["before_url"],pair["after_url"]))

    def test_library_mesh_preview_palette(self):
        # Inspect the staged mesh record using a known five-colour preview in the isolated data root.
        model=next(r for r in server.ws.search(server.ws.PROP)["assets"] if r["ext"]==".glb")
        sheet=self.root/"four_views.png"
        colors=["#235f1e","#c03812","#233e99","#9167bc","#dddddd"]
        img=Image.new("RGB",(50,10))
        for i,color in enumerate(colors):
            img.paste(color,(10*i,0,10*i+10,10))
        img.save(sheet)
        record=dict(model,preview_url=ta._url(sheet),dominant_colors=[])
        with patch.object(server.ws,"search",return_value={"assets":[record.copy()]}):
            result=self.call("library/query?workspace="+server.ws.PROP+"&size_bucket=mesh_3d")
        self.assertEqual(set(result["items"][0]["dominant_colors"]),set(colors))
        self.assertEqual(set(result["facets"]["palette_swatches"]),set(colors))


if __name__=="__main__":
    unittest.main(verbosity=2)
