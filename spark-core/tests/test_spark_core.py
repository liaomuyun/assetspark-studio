"""Integration tests use real images, files, validators and live stdio pipes."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

import numpy as np
from PIL import Image, ImageChops

from spark_core import (
    AssetValidatorRegistry, ControlledVocab, GateCheck, GateReport, MCPServerKernel,
    PROTOCOL_VERSION, ProjectManifest, aggregate_audit_report, build_client_config,
    burn_annotations, check_text_truncation, check_viewport_clipping, create_annotation_packet,
    decode_image_input, inspect_media_file, load_canvas, load_windows_font,
    rect_overlap_metrics, resolve_active_context, save_canvas, sha256_file, summarize_checks,
    validate_canvas, wcag_contrast_ratio,
)

ROOT = Path(__file__).resolve().parents[1]


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def image(self, name="robot/pose_a.png", color="#415672"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (121, 81), color).save(path)
        return path


class ManifestTests(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.vocab = ControlledVocab({"role": ["hero", "prop"], "stage": ["draft"]})
        self.manifest = ProjectManifest(self.root, "catalog.json", self.vocab)

    def test_vocabulary_strict_and_lenient(self):
        raw = {"role": ["hero", "hero", "alien"], "unused": "anything", "stage": "draft"}
        tags, errors = self.vocab.validate(raw)
        self.assertEqual(tags, {"role": ["hero"], "stage": ["draft"]})
        self.assertEqual(len(errors), 2)
        self.assertEqual(self.vocab.validate(raw, strict=False), (tags, []))
        self.assertTrue(self.vocab.validate({"stage": None})[1])
        self.vocab.to_dict()["role"].append("alien")
        self.assertTrue(self.vocab.validate({"role": "alien"})[1])

    def test_measured_image_and_missing_file(self):
        path = self.image()
        info = inspect_media_file(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(info, dict(exists=True, bytes=len(path.read_bytes()), sha256=digest,
                                    sha256_short=digest[:12], width=121, height=81, format="PNG", ext=".png"))
        self.assertEqual(sha256_file(path), digest)
        path.unlink()
        self.assertFalse(inspect_media_file(path)["exists"])

    def test_non_image_and_corrupt_image_handling(self):
        for ext in ("json", "glb", "fbx", "blend", "psd", "png"):
            with self.subTest(ext=ext):
                path = self.root / ("asset." + ext)
                content = b'{"nodes":[]}' if ext == "json" else b"unrecognized format"
                path.write_bytes(content)
                info = inspect_media_file(path)
                self.assertEqual(info["sha256"], hashlib.sha256(content).hexdigest())
                self.assertIsNone(info["width"])
                self.assertIsNone(info["height"])

    def test_manifest_round_trip_filters_and_redaction(self):
        first = self.image()
        second = self.image("robot/pose_b.png", "#557651")
        m = self.manifest
        partner = m.upsert_asset(second, tags={"role": "prop"})
        row = m.upsert_asset(first, title="Private robot", redacted_title="机械 A", version="V1",
                             tags={"role": ["hero"], "stage": "draft"}, preview_url="/assets/a.png",
                             provenance={"source": "capture", "script": "render.py", "params": {"frame": 3}},
                             compare_pair_id=partner["asset_id"], metadata={"camera": [1, 2, 3]})
        self.assertEqual(row["asset_id"], "robot/pose_a.png")
        self.assertEqual(row["asset_id"], row["rel_path"])
        self.assertTrue(row["provenance"]["updated_at"])
        m.update_gate_status(first, "WARN", {"checks": ["contrast"]})
        filtered = m.search("ROBOT", {"role": ["hero", "prop"], "stage": "draft"}, "WARN")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["asset_id"], row["asset_id"])
        self.assertEqual(m.search(limit=0), [])
        self.assertEqual(len(m.search(limit=1)), 1)
        self.assertEqual(m.search(tags={"unknown": "tag"}), [])
        self.assertEqual(m.list_facets()["role"], {"hero": 1, "prop": 1})
        redacted = m.to_dict(True)
        self.assertTrue(redacted["redacted"])
        self.assertEqual(redacted["assets"][0]["title"], "机械 A")
        self.assertEqual(m.get(first)["title"], "Private robot")
        m.save()
        other = ProjectManifest(self.root, "catalog.json", self.vocab).load()
        self.assertEqual(m.to_dict(), other.to_dict())
        self.assertEqual(other.get(first)["compare_pair_id"], "robot/pose_b.png")
        other.upsert_asset(first, compare_pair_id=None, preview_url=None)
        self.assertIsNone(other.get(first)["compare_pair_id"])
        self.assertIsNone(other.get(first)["preview_url"])

    def test_upsert_reinspection_invalidates_stale_evidence(self):
        path = self.image()
        self.manifest.upsert_asset(path, title="Keep", gate_status="PASS", qa_summary={"ok": True})
        self.assertEqual(self.manifest.upsert_asset(path)["gate_status"], "PASS")
        self.image(color="#000000")
        updated = self.manifest.upsert_asset(path)
        self.assertEqual(updated["gate_status"], "UNVERIFIED")
        self.assertEqual(updated["qa_summary"], {})
        self.assertEqual(updated["title"], "Keep")

    def test_failed_edits_preserve_manifest(self):
        path = self.image()
        old = self.manifest.upsert_asset(path)
        for kwargs in ({"tags": {"role": "unknown"}}, {"metadata": {"bad": float("nan")}}, {"gate_status": "FAIL"}):
            with self.assertRaises(ValueError):
                self.manifest.upsert_asset(path, **kwargs)
        with self.assertRaises(ValueError):
            self.manifest.get("../outside.png")
        self.assertEqual(self.manifest.get(path), old)
        self.manifest.save()
        data = self.manifest.to_dict()
        data["assets"] *= 2
        self.manifest.manifest_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.manifest.load()
        self.assertEqual(self.manifest.get(path), old)


class AnnotationTests(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.path = self.image()
        self.marks = [
            dict(type="rect", bbox_norm=[.5,.5,.1,.25], label="边缘", severity="blocker"),
            dict(type="arrow", from_norm=[.9,.7], to_norm=[.6,0], label="Align", severity="warn", index=2),
            dict(type="pin", point_norm=[1,1], label="点", severity="note"),
        ]

    def test_image_sources_and_burned_geometry(self):
        data = base64.b64encode(self.path.read_bytes()).decode()
        original = decode_image_input(image_b64="data:image/png;base64," + data)
        self.assertEqual(original.tobytes(), decode_image_input(image_path=self.path).tobytes())
        self.assertEqual(original.tobytes(), decode_image_input(data).tobytes())
        content = original.tobytes()
        for mark in self.marks:
            drawn = burn_annotations(original, [mark])
            self.assertEqual(drawn.mode, "RGB")
            self.assertIsNotNone(ImageChops.difference(original.convert("RGB"), drawn).getbbox())
            if mark["type"] == "rect":
                self.assertEqual(drawn.getpixel((50, 40)), (255, 72, 109))
            if mark["type"] == "arrow":
                self.assertEqual(drawn.getpixel((72, 0)), (255, 195, 90))
        self.assertEqual(original.tobytes(), content)
        self.assertIsNotNone(load_windows_font(14, True))

    def test_packet_files_digest_directive_and_repeatability(self):
        args = dict(output_dir=self.root/"packets", asset_id="robot/pose_a.png", asset_version="V2",
                    annotations=self.marks, image_path=self.path, media_kind="3d",
                    camera_pose={"eye": [0,1,4]}, note="复核")
        packet = create_annotation_packet(**args)
        png = Path(packet["annotated_path"])
        self.assertEqual(sha256_file(png), packet["annotated_sha256"])
        self.assertEqual(base64.b64decode(packet["annotated_data_url"].split(",")[1]), png.read_bytes())
        with Image.open(png) as image:
            self.assertEqual((image.format, image.size), ("PNG", (121,81)))
        self.assertEqual(packet["annotations"][0]["bbox_px"], [12,20,60,40])
        self.assertEqual(packet["annotations"][1]["bbox_norm"], [.6,0,.9,.7])
        self.assertEqual(packet["annotations"][2]["bbox_px"], [120,80,120,80])
        self.assertEqual(packet["mask_bbox_norm"], [.1,0,1,1])
        directive = json.loads(Path(packet["directive_path"]).read_text(encoding="utf-8"))
        self.assertEqual(packet, directive)
        self.assertEqual(packet["camera_pose"], packet["repair_payload"]["camera_pose"])
        self.assertIn("边缘", packet["prompt_directive"])
        self.assertEqual(create_annotation_packet(**args), packet)
        self.assertEqual(len(list(args["output_dir"].iterdir())), 2)

    def test_invalid_inputs_and_empty_marks(self):
        with self.assertRaises(ValueError):
            decode_image_input()
        with self.assertRaises(ValueError):
            decode_image_input("bad!", self.path)
        with self.assertRaises(ValueError):
            decode_image_input("bad!")
        with self.assertRaises(ValueError):
            burn_annotations(Image.new("RGB",(1,1)), [dict(type="pin", point_norm=[2,0])])
        empty = create_annotation_packet(self.root, "a", "1", [], image_path=self.path)
        self.assertIsNone(empty["mask_bbox_norm"])


class GateTests(unittest.TestCase):
    def setUp(self):
        self.registry = AssetValidatorRegistry()

        def layout(asset_id, rect):
            clip = check_viewport_clipping(rect)
            overflow = clip["max_overflow_norm"]
            status = "FAIL" if overflow > .1 else "WARN" if clip["clipped"] else "PASS"
            return GateReport([GateCheck("safe_margin", status, details=clip)], metrics=clip)

        self.registry.register("safe_margin", layout, domain="layout", kind="2d")

    def test_uniform_contract_and_measured_statuses(self):
        for rect, status, counts in [([.1,.1,.9,.9], "PASS", [1,0,0]), ([0,0,1,1], "WARN", [0,1,0]),
                                     ([-.2,0,1,1], "BLOCKED", [0,0,1])]:
            with self.subTest(status=status):
                data = self.registry.run("safe_margin", asset_id="scene", rect=rect)
                expected_keys = ("ok asset_id validator gate_status passed_count warn_count failed_count total_count "
                                 "checks metrics auto_fixable auto_fixed repair_plan repaired_asset elapsed_ms execution_mode")
                self.assertEqual(set(data), set(expected_keys.split()))
                self.assertEqual(data["gate_status"], status)
                self.assertEqual(data["ok"], status != "BLOCKED")
                self.assertEqual([data[k] for k in ("passed_count","warn_count","failed_count")], counts)
                self.assertEqual(data["total_count"], 1)
                self.assertEqual(data["metrics"], check_viewport_clipping(rect))
                self.assertGreaterEqual(data["elapsed_ms"], 0)
                json.dumps(data, allow_nan=False)
        self.assertEqual(self.registry.list_validators(domain="layout", kind="2d"), ["safe_margin"])

    def test_gate_failures_and_precedence(self):
        self.assertEqual(self.registry.run("unknown")["gate_status"], "BLOCKED")
        self.assertEqual(self.registry.run("safe_margin", asset_id="scene", rect=[3])["failed_count"], 1)
        self.assertEqual(summarize_checks([]), "PASS")
        self.assertEqual(summarize_checks([GateCheck("a","WARN"), {"status":"FAIL"}]), "BLOCKED")
        with self.assertRaises(ValueError):
            GateCheck("typo","PASSED")


class CanvasTests(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.data = {"nodes": [
            dict(id="a", type="file", x=-60,y=0,width=50,height=30,file="robot.png",spark={"asset_id":"robot.png"}),
            dict(id="b", type="text", x=20,y=40,width=50,height=30,text="检查"),
            dict(id="c", type="group", x=0,y=-10,width=90,height=80,label="Review"),
            dict(id="d", type="link", x=99,y=10,width=50,height=30,url="https://example.org"),
        ], "edges":[dict(id="ab",fromNode="a",toNode="b",fromSide="right",toSide="left"),
                    dict(id="ca",fromNode="c",toNode="a")],
            "sparkMeta":dict(activeContextId="a",version="1",workspace="studio",updatedAt="2026-01-01"),
            "extra":{"keep":True}}

    def test_round_trip_and_context(self):
        self.assertEqual(validate_canvas(self.data), (True, []))
        path = self.root/"review.canvas"
        self.assertEqual(save_canvas(path,self.data), self.data)
        data = load_canvas(path)
        self.assertEqual(data, self.data)
        ctx = resolve_active_context(data, "a")
        self.assertEqual(ctx, dict(node=data["nodes"][0], spark={"asset_id":"robot.png"}, incoming=["c"], outgoing=["b"]))
        self.assertIsNone(resolve_active_context(data, "missing"))
        self.assertEqual(save_canvas(self.root/"empty.canvas", {}), {"nodes":[], "edges":[]})

    def test_invalid_save_preserves_file(self):
        path = self.root/"review.canvas"
        save_canvas(path, self.data)
        before = path.read_bytes()
        self.data["edges"][0].update(id="a", toNode="absent", toSide="middle")
        self.data["nodes"][0]["width"] = "50"
        self.data["sparkMeta"]["activeContextId"] = "absent"
        valid, errors = validate_canvas(self.data)
        self.assertFalse(valid)
        self.assertGreaterEqual(len(errors), 5)
        with self.assertRaises(ValueError):
            save_canvas(path, self.data)
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(list(self.root.iterdir()), [path])


class LayoutTests(unittest.TestCase):
    def test_overlap_iou_and_zero_area(self):
        metrics = rect_overlap_metrics([0,0,.5,.5],[.25,.25,.75,.75])
        self.assertEqual(metrics["intersection_area"], 1/16)
        self.assertAlmostEqual(metrics["iou"], 1/7)
        self.assertEqual((metrics["overlap_pct_of_a"],metrics["overlap_pct_of_b"]), (25,25))
        self.assertEqual(rect_overlap_metrics([0,0,0,0],[0,0,0,0])["iou"], 0)
        with self.assertRaises(ValueError):
            rect_overlap_metrics([1,1,0,0],[0,0,1,1])

    def test_clipping(self):
        clip = check_viewport_clipping([0,.04,1,1.05])
        self.assertTrue(clip["clipped"])
        self.assertEqual(clip["edges"], ["left","right","bottom"])
        self.assertAlmostEqual(clip["max_overflow_norm"], .08)
        self.assertFalse(check_viewport_clipping([.03,.03,.97,.97])["clipped"])

    def test_exact_luminance_and_worst_pixel(self):
        white, black = (255,255,255), (0,0,0)
        for background, expected in [(black,21), (white,1), ((119,119,119),4.47808945)]:
            self.assertAlmostEqual(wcag_contrast_ratio(white,np.array(background)), expected, places=6)
        self.assertEqual(wcag_contrast_ratio(white,np.array([[black,white]])), 1)
        with self.assertRaises(ValueError):
            wcag_contrast_ratio(white,np.array([256,0,0]))

    def test_wrapping_newlines_and_audit_aggregation(self):
        self.assertFalse(check_text_truncation("abcd",4,1)["truncated"])
        self.assertEqual(check_text_truncation("abcd\n\n你好世界",3,2)["required_lines"], 5)
        self.assertTrue(check_text_truncation("aa bb cc",4,2)["truncated"])
        with self.assertRaises(ValueError):
            check_text_truncation("x",0,1)
        report = aggregate_audit_report("Review",[{"status":"WARN"},{"gate_status":"PASS"},{"status":"FAIL"}])
        self.assertEqual(report["gate_status"], "BLOCKED")
        self.assertEqual(report["counts"], dict(WARN=1,PASS=1,BLOCKED=1,UNVERIFIED=0))
        self.assertEqual(aggregate_audit_report("Empty",[])["gate_status"], "UNVERIFIED")


def rpc(method, params=None, request_id=1):
    msg = {"jsonrpc":"2.0","method":method}
    if request_id is not None:
        msg["id"] = request_id
    if params is not None:
        msg["params"] = params
    return msg


class WorkbenchIntegrationTests(WorkspaceCase):
    def test_bound_asset_review_through_mcp(self):
        source = self.image()
        catalog = ProjectManifest(self.root, "catalog.json", ControlledVocab({"kind":["pose"]}))
        asset = catalog.upsert_asset(source, version="V1", tags={"kind":"pose"})
        graph = save_canvas(self.root/"review.canvas", {
            "nodes":[dict(id="review", type="file", x=0, y=0, width=180, height=120,
                          file=asset["rel_path"], spark={"asset_id":asset["asset_id"]})],
            "sparkMeta":{"activeContextId":"review"}})
        context = resolve_active_context(graph, graph["sparkMeta"]["activeContextId"])
        key = context["spark"]["asset_id"]
        packet = create_annotation_packet(self.root/"review", key, asset["version"],
                                          [dict(type="rect", bbox_norm=[0,.2,.3,.6], label="安全边距")],
                                          image_path=self.root/context["node"]["file"])
        registry = AssetValidatorRegistry()

        def check_mask(asset_id, mask_bbox_norm):
            metrics = check_viewport_clipping(mask_bbox_norm)
            return GateReport([GateCheck("safe_margin", "WARN" if metrics["clipped"] else "PASS")],
                              metrics=metrics)

        registry.register("mask", check_mask, domain="layout", kind="2d")
        server = MCPServerKernel("review", "1")
        server.register_tool("gate", "Measure marked region", {"type":"object"},
                             lambda asset_id, mask_bbox_norm: registry.run(
                                 "mask", asset_id=asset_id, mask_bbox_norm=mask_bbox_norm))
        payload = packet["repair_payload"]
        reply = server.handle_rpc(rpc("tools/call", {"name":"gate","arguments":{
            "asset_id":payload["asset_id"], "mask_bbox_norm":payload["mask_bbox_norm"]}}))
        report = reply["result"]["structuredContent"]
        self.assertEqual(report["metrics"]["edges"], ["left"])
        catalog.update_gate_status(key, report["gate_status"], report)
        catalog.save()
        reopened = ProjectManifest(self.root, "catalog.json", catalog.vocab).load()
        result, = reopened.search(tags={"kind":"pose"}, gate_status="WARN")
        self.assertEqual(result["sha256"], sha256_file(source))
        self.assertEqual(result["qa_summary"]["metrics"]["max_overflow_norm"], .03)


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.server = MCPServerKernel("spark","1.0")
        self.server.register_tool("sha256","Hash UTF-8 text",{"type":"object"},
                                  lambda text: {"sha256":hashlib.sha256(text.encode()).hexdigest()})
        self.server.register_resource("spark://source","Source","Kernel source","text/plain",
                                      lambda: (ROOT/"spark_core/mcp_kernel.py").read_text(encoding="utf-8"))

    def test_discovery_tools_resources_and_notifications(self):
        call = self.server.handle_rpc
        self.assertEqual(call(rpc("initialize"))["result"]["protocolVersion"], PROTOCOL_VERSION)
        self.assertIsNone(call(rpc("notifications/initialized", request_id=None)))
        self.assertEqual(call(rpc("ping"))["result"], {})
        self.assertEqual(call(rpc("tools/list"))["result"]["tools"], self.server.list_tools())
        result = call(rpc("tools/call",{"name":"sha256","arguments":{"text":"你好"}}))["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
        self.assertEqual(result["structuredContent"]["sha256"], hashlib.sha256("你好".encode()).hexdigest())
        uri = call(rpc("resources/list"))["result"]["resources"][0]["uri"]
        content = call(rpc("resources/read",{"uri":uri}))["result"]["contents"][0]
        self.assertEqual(content["text"], (ROOT/"spark_core/mcp_kernel.py").read_text(encoding="utf-8"))

    def test_errors_and_client_config(self):
        call = self.server.handle_rpc
        for message, code in [({},-32600), (rpc("unrecognized"),-32601),
                              (rpc("tools/call",{"name":"missing"}),-32602),
                              (rpc("tools/call",{"name":"sha256","arguments":{}}),-32602),
                              (rpc("resources/read",{"uri":"absent"}),-32002)]:
            self.assertEqual(call(message)["error"]["code"], code)
        broken = call(rpc("tools/call",{"name":"sha256","arguments":{"text":None}}))["result"]
        self.assertTrue(broken["isError"])
        self.assertIn("AttributeError", broken["content"][0]["text"])
        self.assertIsNone(call(rpc("unknown",request_id=None)))
        self.assertEqual(build_client_config("spark",sys.executable,"server.py",str(ROOT))["mcpServers"]["spark"],
                         dict(command=sys.executable,args=["server.py"],cwd=str(ROOT)))

    def test_live_subprocess_line_and_byte_framing(self):
        # -S also verifies that importing and running MCP requires no site packages.
        server = (
            "from spark_core import MCPServerKernel\n"
            "s = MCPServerKernel('stdio', '1')\n"
            "def measure(text):\n"
            "    print('measuring')\n"
            "    return {'text': text, 'bytes': len(text.encode())}\n"
            "s.register_tool('measure','UTF-8 length',{'type':'object'},measure)\n"
            "s.run_stdio()\n"
        )
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        with subprocess.Popen([sys.executable,"-S","-c",server],cwd=ROOT,env=env,
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
            timer = threading.Timer(15,proc.kill)
            timer.start()
            try:
                def send(msg, framed):
                    body = json.dumps(msg,ensure_ascii=False).encode()
                    wire = (b"Content-Length: "+str(len(body)).encode()+b"\r\n\r\n"+body if framed else body+b"\n")
                    proc.stdin.write(wire)
                    proc.stdin.flush()

                def read(framed):
                    line = proc.stdout.readline()
                    if framed:
                        self.assertTrue(line.startswith(b"Content-Length: "), line)
                        length = int(line.split(b":")[1])
                        self.assertEqual(proc.stdout.readline(),b"\r\n")
                        line = proc.stdout.read(length)
                    return json.loads(line)

                for framed in (False, True):
                    send(rpc("initialize",request_id=1),framed)
                    self.assertEqual(read(framed)["result"]["serverInfo"]["name"],"stdio")
                    send(rpc("notifications/initialized",request_id=None),framed)
                    send(rpc("tools/list",request_id=2),framed)
                    self.assertEqual(read(framed)["result"]["tools"][0]["name"],"measure")
                    send(rpc("tools/call",{"name":"measure","arguments":{"text":"资产"}},3),framed)
                    result = read(framed)
                    self.assertEqual(result["id"],3)
                    self.assertEqual(result["result"]["structuredContent"],{"text":"资产","bytes":6})
                proc.stdin.write(b"{\n")
                proc.stdin.flush()
                self.assertEqual(read(False)["error"]["code"], -32700)
                proc.stdin.close()
                self.assertEqual(proc.wait(timeout=5),0)
                self.assertEqual(proc.stdout.read(),b"")
                self.assertIn(b"measuring",proc.stderr.read())
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()


if __name__ == "__main__":
    unittest.main()
