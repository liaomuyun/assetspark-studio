import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from spark_core import (
    ControlledVocab, ProjectManifest, WorkspaceLibraryStore, build_agent_reference,
    build_folder_tree, color_distance, color_hex_to_rgb, describe_color_semantics,
    extract_dominant_colors, inspect_media_file, query_library,
)


class FileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_measured_palette_and_cache(self):
        folder = self.root / "art"
        folder.mkdir()
        path = folder / "sample.png"
        img = Image.new("RGBA", (64, 64), "#008844")
        img.paste((255, 255, 255, 31), (0, 0, 32, 64))
        img.paste((220, 30, 40, 32), (0, 0, 8, 64))
        img.save(path)
        palette = ["#008844", "#dc1e28"]
        self.assertEqual(extract_dominant_colors(path), palette)
        info = inspect_media_file(path, include_library=True, workspace_root=self.root)
        self.assertEqual(info["folder"], "art")
        self.assertEqual(info["dominant_colors"], palette)
        self.assertEqual(info["mtime_ts"], path.stat().st_mtime)
        self.assertAlmostEqual(datetime.fromisoformat(info["mtime_iso"]).timestamp(),
                               path.stat().st_mtime, delta=0.000001)
        manifest = ProjectManifest(self.root, "catalog.json", ControlledVocab({}))
        self.assertEqual(manifest.upsert_asset(path)["folder"], "art")
        manifest.save()
        manifest.load()
        with patch("spark_core.manifest.extract_dominant_colors", side_effect=AssertionError):
            self.assertEqual(manifest.upsert_asset(path)["dominant_colors"], palette)
        Image.new("RGBA", (64, 64), (17, 34, 51, 0)).save(path)
        self.assertEqual(manifest.upsert_asset(path)["dominant_colors"], ["#112233"])
        mesh = self.root / "mesh.glb"
        mesh.write_bytes(b"mesh")
        record = manifest.upsert_asset(mesh)
        self.assertEqual((record["folder"], record["dominant_colors"]), ("", []))

    def test_store_transactions(self):
        path = self.root / "state.json"
        store = WorkspaceLibraryStore(path)
        store.set_favorite("a", True)
        store.set_folder_favorite("art/sub", True)
        entry, = store.add_shortcut("asset", "a", "Asset")["shortcuts"]
        store.add_shortcut("folder", "art/sub")
        store.update_asset_meta("a", custom_tags=[" red ", "", "red", "fox"], description=" Art ")
        note, = store.add_note("a", " Remark ")["notes"]["a"]
        store.add_agent_ref("asset", "a")
        store.add_agent_ref("asset", "a")
        store.add_agent_ref("folder", "art/sub")
        saved = WorkspaceLibraryStore(path).load()
        self.assertEqual(saved, json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual(saved["favorites"], ["a"])
        self.assertEqual(saved["favorite_folders"], ["art/sub"])
        self.assertEqual(saved["custom_tags"]["a"], ["red", "fox"])
        self.assertEqual(saved["descriptions"]["a"], "Art")
        self.assertEqual(saved["notes"]["a"][0]["text"], "Remark")
        self.assertEqual(saved["shortcuts"][0]["label"], "Asset")
        self.assertEqual(len(saved["agent_tray"]), 2)
        for invalid in ("tag", [1]):
            with self.assertRaises(ValueError):
                store.update_asset_meta("a", custom_tags=invalid)
        with patch("spark_core.library.atomic_write", side_effect=OSError):
            with self.assertRaises(OSError):
                store.clear_agent_tray()
        self.assertEqual(store.snapshot(), saved)
        store.set_favorite("a", False)
        store.set_folder_favorite("art/sub", False)
        store.remove_shortcut(entry["id"])
        store.remove_shortcut("art/sub")
        store.delete_note("a", note["note_id"])
        self.assertEqual(len(store.remove_agent_ref("a")["agent_tray"]), 1)
        result = store.clear_agent_tray()
        for field in ("favorites", "favorite_folders", "shortcuts", "agent_tray"):
            self.assertEqual(result[field], [])
        self.assertEqual(result["notes"]["a"], [])

    def test_concurrent_store_instances(self):
        path = self.root / "state.json"
        def favorite(i):
            WorkspaceLibraryStore(path).set_favorite(str(i), True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(favorite, range(12)))
        self.assertEqual(len(WorkspaceLibraryStore(path).snapshot()["favorites"]), 12)


DAY = 86400
NOW = 1700000000


class LibraryTests(unittest.TestCase):
    def setUp(self):
        def row(key, path, title, age, size, side, role, color):
            return dict(asset_id=key, rel_path=path, title=title, bytes=size, width=side,
                        height=side, tags={"role": [role]}, dominant_colors=[color] if color else [],
                        mtime_ts=NOW-age*DAY)
        self.rows = [
            row("a", "art/sub/foliage_01.png", "Zulu", 1, 400, 2048, "cutout", "#4f6b2a"),
            row("b", "art/sky.webp", "Bravo", 7, 100, 1024, "sky", "#30aafa"),
            row("c", "artist/box.glb", "Crate", 30, 200, None, "prop", None),
            row("d", "root.jpg", "Amber", 0, 300, 256, "icon", "#517a30"),
        ]
        self.rows[0].update(sha256="a"*64, redacted_title="Confidential", gate_status="WARN")
        self.rows[2]["tags"]["asset_type"] = ["mesh_3d"]
        self.state = dict(favorites=["b"], favorite_folders=["art/sub"], custom_tags={"b": ["Clouds"]},
                          descriptions={"a": "Remove halo"}, notes={"c": [{"text": "Inspect hinge"}]},
                          agent_tray=[dict(kind="asset", target="a")])
        self.marks = {"a": [dict(label="Jagged edge"), dict(label="Outline")], "b": [dict(label="Mask")]}

    def result(self, **kwargs):
        return query_library(self.rows, self.state, annotations_by_asset=self.marks, now_ts=NOW, **kwargs)

    def ids(self, **kwargs):
        return "".join(r["asset_id"] for r in self.result(**kwargs)["items"])

    def test_tree_and_facets(self):
        tree = build_folder_tree(self.rows, self.state)
        self.assertEqual((tree["name"], tree["count"], tree["direct_count"]), ("项目根目录", 4, 1))
        art, artist = tree["children"]
        self.assertEqual((art["path"], art["count"], art["direct_count"]), ("art", 2, 1))
        sub, = art["children"]
        self.assertEqual((sub["path"], sub["count"], sub["is_favorite"]), ("art/sub", 1, True))
        self.assertFalse(artist["is_favorite"])
        result = self.result(scope="favorites")
        self.assertEqual(result["smart_counts"], dict(all=4, recent=3, favorites=1, annotated=2))
        self.assertEqual(result["workspace_total"], 4)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["facets"]["formats"], ["GLB", "JPG", "PNG", "WEBP"])
        self.assertIn("prop", result["facets"]["asset_types"])
        self.assertCountEqual(result["facets"]["palette_swatches"], ["#4f6b2a", "#30aafa", "#517a30"])

    def test_filters(self):
        cases = [
            (dict(scope="favorites"), "b"), (dict(scope="recent"), "dab"),
            (dict(scope="annotated"), "ab"), (dict(folder="art"), "ab"),
            (dict(folder="art/sub"), "a"), (dict(asset_type="prop"), "c"),
            (dict(asset_type="mesh_3d"), "c"), (dict(fmt=".jpeg"), "d"),
            (dict(date_range="today"), "da"), (dict(date_range="7d"), "dab"),
            (dict(date_range="30d"), "dabc"), (dict(annotated="yes"), "abc"),
            (dict(annotated="no"), "d"), (dict(size_bucket="2k_plus"), "a"),
            (dict(size_bucket="1k"), "b"), (dict(size_bucket="under_1k"), "d"),
            (dict(size_bucket="mesh_3d"), "c"),
            (dict(color_hex="#4f6b2a", sort_by="relevance"), "ad"),
            (dict(tickets=[dict(id="t", groups=[dict(asset_ids=["c"])])], ticket_id="t"), "c"),
            (dict(ticket_id="missing", tickets=[]), ""),
            (dict(folder="art", fmt="png", scope="annotated", annotated="yes"), "a"),
        ]
        for filters, expected in cases:
            with self.subTest(filters=filters):
                self.assertEqual(self.ids(**filters), expected)

    def test_recent_fallback(self):
        self.rows = [dict(self.rows[0], asset_id=str(i), mtime_ts=NOW-(40+i)*DAY) for i in range(10)]
        self.assertEqual(self.ids(scope="recent"), "01234567")
        self.assertEqual(self.result()["smart_counts"]["recent"], 8)

    def test_sort_and_enriched_copy(self):
        for order, asc, desc in [("title", "dbca", "acbd"), ("updated_at", "cbad", "dabc"),
                                 ("size_bytes", "bcda", "adcb"), ("pixels", "cdba", "abdc"),
                                 ("annotations", "cdba", "abcd")]:
            with self.subTest(order=order):
                self.assertEqual(self.ids(sort_by=order, sort_dir="asc"), asc)
                self.assertEqual(self.ids(sort_by=order), desc)
        before = deepcopy((self.rows, self.state))
        row, = self.result(fmt="png")["items"]
        self.assertEqual((row["format_badge"], row["pixel_area"], row["size_human"]),
                         ("PNG", 2048**2, "400 B"))
        self.assertTrue(row["in_agent_tray"])
        self.assertEqual(row["mtime_iso"], datetime.fromtimestamp(NOW-DAY, timezone.utc).isoformat())
        row["tags"]["role"].clear()
        self.assertEqual((self.rows, self.state), before)

    def test_keyword_fields(self):
        for needle, key in [("CONFIDENTIAL", "a"), ("zulu", "a"), ("sub", "a"), ("png", "a"),
                            ("cutout", "a"), ("clouds", "b"), ("halo", "a"), ("hinge", "c"),
                            ("jagged", "a"), ("unmatched", "")]:
            with self.subTest(needle=needle):
                self.assertEqual(self.ids(query=needle), key)

    def test_color_semantics_and_boundary(self):
        self.assertEqual(color_hex_to_rgb("#abc"), (170, 187, 204))
        self.assertEqual(color_distance("#000000", "#730000"), 115)
        with self.assertRaises(ValueError):
            color_hex_to_rgb("#xxxxxx")
        self.rows[0]["dominant_colors"] = ["#730000"]
        self.rows[1]["dominant_colors"] = ["#740000"]
        self.assertEqual(self.ids(color_hex="#000000"), "a")
        for color, term in [("#162", "foliage"), ("#f00", "crimson"), ("#178080", "petrol"),
                            ("#ff0", "autumn"), ("#854822", "wood"), ("#fff", "nacre"),
                            ("#000", "dark"), ("#777", "metal")]:
            self.assertIn(term, describe_color_semantics([color]))

    def test_ai_ranking_and_explicit_sort(self):
        query = dict(query="绿色树叶去白边", search_mode="ai")
        hits = self.result(**query)["items"]
        self.assertEqual([r["asset_id"] for r in hits], ["a", "d"])
        self.assertGreater(hits[0]["ai_score"], hits[1]["ai_score"])
        self.assertLessEqual(hits[0]["ai_score"], 1)
        self.assertIn("主色匹配 #4f6b2a", hits[0]["match_reasons"])
        self.assertIn("描述命中", hits[0]["match_reasons"])
        self.assertEqual(self.ids(sort_by="updated_at", **query), "da")
        self.assertEqual(self.ids(query="木箱", search_mode="ai"), "c")

    def test_legacy_record_and_nonstandard_mesh_format(self):
        row = self.rows[2]
        row["rel_path"] = "model.package"
        del row["mtime_ts"]
        stamp = datetime.fromtimestamp(NOW, timezone.utc).isoformat()
        row["provenance"] = {"updated_at": stamp}
        row["bytes"] = 39834
        match, = self.result(size_bucket="mesh_3d", date_range="today")["items"]
        self.assertEqual((match["mtime_ts"], match["folder"], match["size_human"]),
                         (NOW, "", "38.9 KiB"))

    def test_folder_only_reference_and_active_annotations(self):
        args = dict(workspace_name="Art", workspace_root=Path(__file__).resolve().parents[1],
                    mcp_server_name="spark")
        folder = build_agent_reference([dict(kind="folder", path="art")], **args)
        self.assertIsNone(folder["mcp_rpc_example"])
        mesh = dict(self.rows[2], metadata={"triangles": 121})
        marks = {"c": [dict(label="Closed issue", status="resolved"), dict(label="Open issue")]}
        ref = build_agent_reference([mesh], annotations_by_asset=marks, **args)
        self.assertIn("Triangles: 121", ref["markdown"])
        self.assertIn("Open issue", ref["markdown"])
        self.assertNotIn("Closed issue", ref["markdown"])

    def test_reference(self):
        root = Path(__file__).resolve().parents[1]
        item, = self.result(fmt="PNG")["items"]
        ref = build_agent_reference([dict(kind="folder", target="art"), item], workspace_name="Art",
                                    workspace_root=root, mcp_server_name="spark", suggested_tool="inspect",
                                    annotations_by_asset=self.marks, notes_by_asset={"a": [dict(text="Fix it")]})
        self.assertEqual(ref["at_refs"], ["@folder:art", "@asset:art/sub/foliage_01.png"])
        self.assertEqual(ref["ref_count"], 2)
        self.assertEqual(ref["json_payload"]["items"][1]["asset_id"], "a")
        for value in ("a"*64, "2048 × 2048", "Remove halo", "Jagged edge", "Fix it", "WARN",
                      str(root / item["rel_path"]), "#4f6b2a", "cutout", "400 B"):
            self.assertIn(value, ref["markdown"])
        self.assertEqual(json.loads(json.dumps(ref["mcp_rpc_example"])),
                         dict(jsonrpc="2.0", method="tools/call", id=1,
                              params=dict(name="inspect", arguments=dict(asset_id="a"))))

