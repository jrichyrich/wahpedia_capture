import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]

CHECK_MODULE_PATH = ROOT / "scripts" / "check_wahapedia_updates.py"
check_spec = importlib.util.spec_from_file_location(
    "check_wahapedia_updates",
    CHECK_MODULE_PATH,
)
check_wahapedia_updates = importlib.util.module_from_spec(check_spec)
assert check_spec.loader is not None
check_spec.loader.exec_module(check_wahapedia_updates)

DATASHEET_SCHEMA_PATH = ROOT / "scripts" / "datasheet_schema.py"
schema_spec = importlib.util.spec_from_file_location(
    "datasheet_schema",
    DATASHEET_SCHEMA_PATH,
)
datasheet_schema = importlib.util.module_from_spec(schema_spec)
assert schema_spec.loader is not None
schema_spec.loader.exec_module(datasheet_schema)


def manifest_item(slug):
    return {
        "name": "",
        "href": f"http://wahapedia.ru/wh40k10ed/factions/aeldari/{slug}",
    }


def payload(output_slug="aeldari", datasheet_slug="Avatar-of-Khaine", strength="14"):
    return {
        "exportSchemaVersion": 1,
        "parserVersion": "test",
        "source": {
            "url": f"http://wahapedia.ru/wh40k10ed/factions/aeldari/{datasheet_slug}",
            "normalizedUrl": f"http://wahapedia.ru/wh40k10ed/factions/aeldari/{datasheet_slug}",
            "canonicalSourceId": f"wahapedia:{datasheet_slug}",
            "faction_slug": "aeldari",
            "datasheet_slug": datasheet_slug,
            "output_slug": output_slug,
            "contentHash": f"source-{datasheet_slug}",
        },
        "name": datasheet_slug.replace("-", " "),
        "base_size": None,
        "characteristics": {"M": "7", "T": "12", "Sv": "2+", "W": "14", "Ld": "6+", "OC": "5"},
        "weapons": {
            "ranged_weapons": [],
            "melee_weapons": [{"name": "Strike", "s": strength}],
        },
        "abilities": {"core": [], "faction": [], "datasheet": [], "other": []},
        "unit_composition": [],
        "keywords": ["MONSTER"],
        "faction_keywords": ["AELDARI"],
        "sections": [{"title": "ABILITIES", "entries": []}],
        "quality": {"exportedSectionTitles": ["ABILITIES"], "warnings": []},
    }


class WahapediaUpdateCheckTests(unittest.TestCase):
    def write_local_state(self, tmpdir, items, records):
        root = Path(tmpdir)
        source_dir = root / "out" / "source"
        json_root = root / "out" / "json"
        source_dir.mkdir(parents=True)
        json_root.mkdir(parents=True)
        (source_dir / "aeldari-links.json").write_text(
            json.dumps(items),
            encoding="utf-8",
        )
        (json_root / "export-manifest.json").write_text(
            json.dumps({"records": records}),
            encoding="utf-8",
        )
        return source_dir, json_root

    def build_report(self, source_dir, json_root, live_items, content=True):
        return check_wahapedia_updates.build_report(
            output_slugs=["aeldari"],
            source_dir=source_dir,
            json_root=json_root,
            live_manifests={"aeldari": live_items},
            content=content,
            fetch_backend="requests",
        )

    def test_no_changes(self):
        local_payload = payload()
        record = datasheet_schema.export_manifest_record(local_payload)

        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir, json_root = self.write_local_state(
                tmpdir,
                [manifest_item("Avatar-of-Khaine")],
                [record],
            )
            with mock.patch.object(
                check_wahapedia_updates,
                "parse_datasheet",
                return_value=local_payload,
            ):
                report = self.build_report(
                    source_dir,
                    json_root,
                    [manifest_item("Avatar-of-Khaine")],
                )

        self.assertFalse(report["hasUpdates"])
        self.assertEqual(report["totals"]["unchanged"], 1)
        self.assertEqual(report["totals"]["changed"], 0)

    def test_added_and_removed_urls_are_reported(self):
        record = datasheet_schema.export_manifest_record(payload(datasheet_slug="Old-Unit"))

        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir, json_root = self.write_local_state(
                tmpdir,
                [manifest_item("Old-Unit")],
                [record],
            )
            report = self.build_report(
                source_dir,
                json_root,
                [manifest_item("New-Unit")],
                content=False,
            )

        self.assertTrue(report["hasUpdates"])
        self.assertEqual(report["totals"]["added"], 1)
        self.assertEqual(report["totals"]["removed"], 1)
        self.assertEqual(report["factions"][0]["added"][0]["datasheetSlug"], "New-Unit")
        self.assertEqual(report["factions"][0]["removed"][0]["datasheetSlug"], "Old-Unit")

    def test_changed_content_hash_is_reported(self):
        local_payload = payload(strength="14")
        live_payload = payload(strength="16")
        record = datasheet_schema.export_manifest_record(local_payload)

        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir, json_root = self.write_local_state(
                tmpdir,
                [manifest_item("Avatar-of-Khaine")],
                [record],
            )
            with mock.patch.object(
                check_wahapedia_updates,
                "parse_datasheet",
                return_value=live_payload,
            ):
                report = self.build_report(
                    source_dir,
                    json_root,
                    [manifest_item("Avatar-of-Khaine")],
                )

        self.assertTrue(report["hasUpdates"])
        self.assertEqual(report["totals"]["changed"], 1)
        self.assertEqual(report["factions"][0]["changed"][0]["datasheetSlug"], "Avatar-of-Khaine")

    def test_missing_local_export_is_reported(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir, json_root = self.write_local_state(
                tmpdir,
                [manifest_item("Avatar-of-Khaine")],
                [],
            )
            report = self.build_report(
                source_dir,
                json_root,
                [manifest_item("Avatar-of-Khaine")],
            )

        self.assertTrue(report["hasUpdates"])
        self.assertEqual(report["totals"]["missingLocalExport"], 1)

    def test_manifest_only_skips_content_fetching(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir, json_root = self.write_local_state(
                tmpdir,
                [manifest_item("Avatar-of-Khaine")],
                [],
            )
            with mock.patch.object(check_wahapedia_updates, "parse_datasheet") as parse_datasheet:
                report = self.build_report(
                    source_dir,
                    json_root,
                    [manifest_item("Avatar-of-Khaine")],
                    content=False,
                )

        parse_datasheet.assert_not_called()
        self.assertFalse(report["hasUpdates"])
        self.assertEqual(report["totals"]["unchanged"], 0)

    def test_main_returns_non_zero_when_updates_exist(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir, json_root = self.write_local_state(
                tmpdir,
                [manifest_item("Old-Unit")],
                [],
            )
            args = SimpleNamespace(
                output_slug=["aeldari"],
                fetch_backend="requests",
                content=False,
                report_path=str(Path(tmpdir) / "report.json"),
                source_dir=str(source_dir),
                json_root=str(json_root),
                sitemap_url="fixture",
            )
            with mock.patch.object(check_wahapedia_updates, "parse_args", return_value=args), mock.patch.object(
                check_wahapedia_updates,
                "fetch_sitemap_xml",
                return_value="<xml />",
            ), mock.patch.object(
                check_wahapedia_updates,
                "manifests_from_sitemap",
                return_value={"aeldari": [manifest_item("New-Unit")]},
            ), mock.patch("builtins.print"):
                exit_code = check_wahapedia_updates.main()

        self.assertEqual(exit_code, 1)

    def test_inventory_discovery_uses_export_bundles_without_source_manifests(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source_dir = root / "out" / "source"
            json_root = root / "out" / "json"
            source_dir.mkdir(parents=True)
            faction_dir = json_root / "death-guard"
            faction_dir.mkdir(parents=True)
            faction_dir.joinpath("index.json").write_text(
                json.dumps([payload(output_slug="death-guard")]),
                encoding="utf-8",
            )

            slugs = check_wahapedia_updates.discover_output_slugs(
                source_dir,
                [],
                json_root=json_root,
            )
            items, inventory_source = check_wahapedia_updates.load_local_manifest(
                "death-guard",
                source_dir,
                json_root,
            )

        self.assertEqual(slugs, ["death-guard"])
        self.assertEqual(inventory_source, "export-bundle")
        self.assertEqual(len(items), 1)
        self.assertIn("Avatar-of-Khaine", items[0]["href"])

    def test_duplicate_source_urls_are_fetched_once_across_output_slugs(self):
        local_payload = payload()
        subset_payload = payload(output_slug="aeldari-subset")
        records = [
            datasheet_schema.export_manifest_record(local_payload),
            datasheet_schema.export_manifest_record(subset_payload),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source_dir = root / "out" / "source"
            json_root = root / "out" / "json"
            source_dir.mkdir(parents=True)
            json_root.mkdir(parents=True)
            for output_slug in ("aeldari", "aeldari-subset"):
                source_dir.joinpath(f"{output_slug}-links.json").write_text(
                    json.dumps([manifest_item("Avatar-of-Khaine")]),
                    encoding="utf-8",
                )
            json_root.joinpath("export-manifest.json").write_text(
                json.dumps({"records": records}),
                encoding="utf-8",
            )

            with mock.patch.object(
                check_wahapedia_updates,
                "parse_datasheet",
                return_value=local_payload,
            ) as parse_datasheet:
                report = check_wahapedia_updates.build_report(
                    output_slugs=["aeldari", "aeldari-subset"],
                    source_dir=source_dir,
                    json_root=json_root,
                    live_manifests={
                        "aeldari": [manifest_item("Avatar-of-Khaine")],
                        "aeldari-subset": [manifest_item("Avatar-of-Khaine")],
                    },
                    content=True,
                    fetch_backend="requests",
                )

        parse_datasheet.assert_called_once()
        self.assertEqual(report["totals"]["unchanged"], 2)
        self.assertEqual(report["inventory"]["uniqueLiveUrlCount"], 1)
        self.assertEqual(report["reportSchemaVersion"], 2)
        self.assertTrue(report["reportId"])

    def test_removed_only_is_retained_warning_not_refreshable_work(self):
        record = datasheet_schema.export_manifest_record(payload(datasheet_slug="Old-Unit"))
        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir, json_root = self.write_local_state(
                tmpdir,
                [manifest_item("Old-Unit")],
                [record],
            )
            report = self.build_report(source_dir, json_root, [], content=False)

        self.assertTrue(report["hasUpdates"])
        self.assertFalse(report["hasRefreshableUpdates"])
        self.assertTrue(report["hasWarnings"])
        self.assertEqual(check_wahapedia_updates.report_exit_code(report), 0)

    def test_filtered_subset_reports_parent_candidates_without_auto_refreshing_them(self):
        local_payload = payload(output_slug="craftworld-subset")
        record = datasheet_schema.export_manifest_record(local_payload)
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source_dir = root / "out" / "source"
            json_root = root / "out" / "json"
            source_dir.mkdir(parents=True)
            json_root.mkdir(parents=True)
            source_dir.joinpath("craftworld-subset-links.json").write_text(
                json.dumps([manifest_item("Avatar-of-Khaine")]),
                encoding="utf-8",
            )
            json_root.joinpath("export-manifest.json").write_text(
                json.dumps({"records": [record]}),
                encoding="utf-8",
            )
            report = check_wahapedia_updates.build_report(
                output_slugs=["craftworld-subset"],
                source_dir=source_dir,
                json_root=json_root,
                live_manifests={
                    "aeldari": [
                        manifest_item("Avatar-of-Khaine"),
                        manifest_item("New-Parent-Unit"),
                    ]
                },
                content=False,
                fetch_backend="requests",
            )

        faction = report["factions"][0]
        self.assertEqual(faction["counts"]["candidateAdditions"], 1)
        self.assertEqual(
            faction["candidateAdditions"][0]["datasheetSlug"],
            "New-Parent-Unit",
        )
        self.assertEqual(report["refreshableRecords"], [])

    def test_filtered_subset_retains_parent_removals_without_fetching_them(self):
        current_payload = payload(output_slug="craftworld-subset")
        removed_payload = payload(
            output_slug="craftworld-subset",
            datasheet_slug="Legacy-Unit",
        )
        records = [
            datasheet_schema.export_manifest_record(current_payload),
            datasheet_schema.export_manifest_record(removed_payload),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source_dir = root / "out" / "source"
            json_root = root / "out" / "json"
            source_dir.mkdir(parents=True)
            json_root.mkdir(parents=True)
            source_dir.joinpath("craftworld-subset-links.json").write_text(
                json.dumps(
                    [
                        manifest_item("Avatar-of-Khaine"),
                        manifest_item("Legacy-Unit"),
                    ]
                ),
                encoding="utf-8",
            )
            json_root.joinpath("export-manifest.json").write_text(
                json.dumps({"records": records}),
                encoding="utf-8",
            )
            with mock.patch.object(
                check_wahapedia_updates,
                "parse_datasheet",
                return_value=current_payload,
            ) as parse_datasheet:
                report = check_wahapedia_updates.build_report(
                    output_slugs=["craftworld-subset"],
                    source_dir=source_dir,
                    json_root=json_root,
                    live_manifests={
                        "aeldari": [
                            manifest_item("Avatar-of-Khaine"),
                            manifest_item("New-Parent-Unit"),
                        ]
                    },
                    content=True,
                    fetch_backend="requests",
                )

        faction = report["factions"][0]
        parse_datasheet.assert_called_once_with(
            manifest_item("Avatar-of-Khaine")["href"],
            fetch_backend="requests",
        )
        self.assertEqual(faction["manifestSource"], "filtered-subset-parent-sitemap")
        self.assertEqual(faction["counts"]["removed"], 1)
        self.assertEqual(faction["removed"][0]["datasheetSlug"], "Legacy-Unit")
        self.assertEqual(faction["counts"]["fetchFailures"], 0)
        self.assertEqual(faction["counts"]["candidateAdditions"], 1)
        self.assertEqual(report["refreshableRecords"], [])

    def test_generic_space_marines_catalog_is_treated_as_filtered(self):
        local_payload = payload(output_slug="space-marines")
        local_payload["source"]["url"] = local_payload["source"]["url"].replace(
            "/aeldari/",
            "/space-marines/",
        )
        local_payload["source"]["normalizedUrl"] = local_payload["source"]["url"]
        record = datasheet_schema.export_manifest_record(local_payload)
        local_item = {
            "name": "",
            "href": local_payload["source"]["url"],
        }
        chapter_item = {
            "name": "",
            "href": "http://wahapedia.ru/wh40k10ed/factions/space-marines/Chapter-Hero",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source_dir = root / "out" / "source"
            json_root = root / "out" / "json"
            source_dir.mkdir(parents=True)
            json_root.mkdir(parents=True)
            source_dir.joinpath("space-marines-links.json").write_text(
                json.dumps([local_item]),
                encoding="utf-8",
            )
            json_root.joinpath("export-manifest.json").write_text(
                json.dumps({"records": [record]}),
                encoding="utf-8",
            )
            report = check_wahapedia_updates.build_report(
                output_slugs=["space-marines"],
                source_dir=source_dir,
                json_root=json_root,
                live_manifests={"space-marines": [local_item, chapter_item]},
                content=False,
                fetch_backend="requests",
            )

        faction = report["factions"][0]
        self.assertEqual(faction["counts"]["added"], 0)
        self.assertEqual(faction["counts"]["candidateAdditions"], 1)
        self.assertEqual(report["refreshableRecords"], [])


if __name__ == "__main__":
    unittest.main()
