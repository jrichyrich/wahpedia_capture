import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "refresh_wahapedia_cards.py"
spec = importlib.util.spec_from_file_location("refresh_wahapedia_cards", MODULE_PATH)
refresh = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(refresh)


def card_payload(
    *,
    output_slug="aeldari",
    datasheet_slug="Avatar-of-Khaine",
    strength="14",
):
    url = f"http://wahapedia.ru/wh40k10ed/factions/aeldari/{datasheet_slug}"
    payload = {
        "exportSchemaVersion": refresh.EXPORT_SCHEMA_VERSION,
        "parserVersion": refresh.PARSER_VERSION,
        "source": {
            "url": url,
            "normalizedUrl": url,
            "canonicalSourceId": refresh.canonical_source_id(url),
            "faction_slug": "aeldari",
            "datasheet_slug": datasheet_slug,
            "output_slug": output_slug,
            "fetchedAt": "2026-07-24T00:00:00+00:00",
            "contentHash": f"content-{strength}",
        },
        "name": datasheet_slug.replace("-", " "),
        "base_size": None,
        "characteristics": {
            "M": "7",
            "T": "12",
            "Sv": "2+",
            "W": "14",
            "Ld": "6+",
            "OC": "5",
        },
        "weapons": {
            "ranged_weapons": [],
            "melee_weapons": [{"name": "Strike", "s": strength}],
        },
        "abilities": {"core": [], "faction": [], "datasheet": [], "other": []},
        "unit_composition": [{"type": "list", "items": ["1 Avatar of Khaine"]}],
        "keywords": ["MONSTER"],
        "faction_keywords": ["AELDARI"],
        "sections": [
            {"title": "ABILITIES", "entries": []},
            {
                "title": "UNIT COMPOSITION",
                "entries": [{"type": "list", "items": ["1 Avatar of Khaine"]}],
            },
        ],
        "quality": {
            "rawSectionTitles": ["ABILITIES", "UNIT COMPOSITION"],
            "exportedSectionTitles": ["ABILITIES", "UNIT COMPOSITION"],
            "missingExpectedSections": [],
            "warnings": [],
            "keywordColumnCount": 2,
        },
    }
    return payload


def changed_record(local_payload, live_payload):
    local_record = refresh.export_manifest_record(local_payload)
    live_record = refresh.export_manifest_record(live_payload)
    return {
        "status": "changed",
        "outputSlug": local_payload["source"]["output_slug"],
        "datasheetSlug": local_payload["source"]["datasheet_slug"],
        "canonicalSourceId": local_record["canonicalSourceId"],
        "url": local_record["normalizedSourceUrl"],
        "localSharedCoreHash": local_record["sharedCoreHash"],
        "liveSharedCoreHash": live_record["sharedCoreHash"],
        "liveSourceContentHash": live_record["sourceContentHash"],
    }


def target_edition_payload(payload):
    updated = json.loads(json.dumps(payload))
    source = updated["source"]
    url = source["url"].replace("/wh40k10ed/", "/wh40k11ed/")
    source["url"] = url
    source["normalizedUrl"] = url
    source["canonicalSourceId"] = refresh.canonical_source_id(url)
    return updated


def report_for(records):
    return {
        "reportSchemaVersion": refresh.update_checker.REPORT_SCHEMA_VERSION,
        "reportId": "report-123",
        "generatedAt": "2026-07-24T00:00:00+00:00",
        "exportSchemaVersion": refresh.EXPORT_SCHEMA_VERSION,
        "parserVersion": refresh.PARSER_VERSION,
        "contentCompared": True,
        "totals": {
            "added": sum(record["status"] == "added" for record in records),
            "removed": 0,
            "changed": sum(record["status"] == "changed" for record in records),
            "unchanged": 0,
            "missingLocalExport": 0,
            "fetchFailures": 0,
        },
        "refreshableRecords": records,
        "factions": [],
    }


class RefreshWahapediaCardsTests(unittest.TestCase):
    def test_check_edition_command_defaults_to_10th_baseline_and_11th_target(self):
        with mock.patch(
            "sys.argv",
            [
                "refresh_wahapedia_cards.py",
                "check-edition",
                "--report-path",
                "custom-report.json",
            ],
        ):
            args = refresh.parse_args()

        self.assertEqual(args.command, "check-edition")
        self.assertEqual(args.baseline_edition, "wh40k10ed")
        self.assertEqual(args.target_edition, "wh40k11ed")
        self.assertEqual(args.report_path, "custom-report.json")

    def test_apply_edition_command_uses_isolated_default_root(self):
        with mock.patch(
            "sys.argv",
            [
                "refresh_wahapedia_cards.py",
                "apply-edition",
                "--report-path",
                "edition-report.json",
            ],
        ):
            args = refresh.parse_args()

        self.assertEqual(args.command, "apply-edition")
        self.assertEqual(args.report_path, "edition-report.json")
        self.assertEqual(args.edition_root, "out/editions/wh40k11ed")

    def test_pull_edition_command_defaults_to_all_native_cards(self):
        with mock.patch(
            "sys.argv",
            [
                "refresh_wahapedia_cards.py",
                "pull-edition",
                "--resume",
            ],
        ):
            args = refresh.parse_args()

        self.assertEqual(args.command, "pull-edition")
        self.assertEqual(args.target_edition, "wh40k11ed")
        self.assertEqual(args.scope, "all")
        self.assertEqual(args.output_root, "out/editions/wh40k11ed/native")
        self.assertTrue(args.resume)

    def test_native_sitemap_records_include_unmanaged_factions_and_skip_landings(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://wahapedia.ru/wh40k11ed/factions/necrons/Imotekh-The-Stormlord</loc></url>
          <url><loc>https://wahapedia.ru/wh40k11ed/factions/aeldari/Avatar-of-Khaine</loc></url>
          <url><loc>https://wahapedia.ru/wh40k11ed/factions/aeldari/datasheets.html</loc></url>
          <url><loc>https://wahapedia.ru/wh40k11ed/factions/aeldari/asuryani</loc></url>
        </urlset>
        """

        records = refresh.native_sitemap_records(xml, "wh40k11ed")

        self.assertEqual(
            [
                (record["outputSlug"], record["datasheetSlug"])
                for record in records
            ],
            [
                ("aeldari", "Avatar-of-Khaine"),
                ("necrons", "Imotekh-The-Stormlord"),
            ],
        )

    def test_native_json_resume_reuses_valid_checkpoint(self):
        payload = target_edition_payload(card_payload(strength="16"))
        record = {
            "status": "native-target",
            "outputSlug": "aeldari",
            "sourceFactionSlug": "aeldari",
            "datasheetSlug": "Avatar-of-Khaine",
            "url": payload["source"]["url"],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            json_path = refresh.native_json_path(root / "json", record)
            json_path.parent.mkdir(parents=True)
            json_path.write_text(json.dumps(payload), encoding="utf-8")
            state = {
                "completed": {
                    record["url"]: {
                        "sharedCoreHash": refresh.export_manifest_record(payload)[
                            "sharedCoreHash"
                        ]
                    }
                },
                "failures": {},
            }
            with mock.patch.object(
                refresh.edition_checker,
                "fetch_target_datasheet",
            ) as fetcher:
                refresh.fetch_and_stage_native_payloads(
                    [record],
                    root / "json",
                    root / "pull-state.json",
                    state,
                    fetch_backend="requests",
                    workers=2,
                    resume=True,
                )

        fetcher.assert_not_called()

    def test_native_image_resume_skips_valid_png(self):
        record = {
            "outputSlug": "aeldari",
            "datasheetSlug": "Avatar-of-Khaine",
            "url": (
                "http://wahapedia.ru/wh40k11ed/factions/"
                "aeldari/Avatar-of-Khaine"
            ),
        }
        driver_factory = mock.Mock()
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            destination = (
                root / "cards" / "aeldari" / "Avatar-of-Khaine.png"
            )
            destination.parent.mkdir(parents=True)
            refresh.Image.new("RGB", (200, 200), "white").save(destination)
            with mock.patch.object(
                refresh,
                "browser_capture_tools",
                return_value=(driver_factory, mock.Mock()),
            ):
                refresh.capture_and_stage_pngs(
                    [record],
                    root / "cards",
                    root / "raw",
                    backend="browser",
                    delay=0,
                    timeout=1,
                    attempts=1,
                    skip_valid_existing=True,
                )

        driver_factory.assert_not_called()

    def test_select_edition_records_expands_catalogs_and_keeps_candidate_separate(self):
        report = {
            "records": [
                {
                    "status": "target-changed",
                    "identityKey": "wahapedia:space-marines:Shared-Unit",
                    "sourceFactionSlug": "space-marines",
                    "datasheetSlug": "Shared-Unit",
                    "targetUrl": (
                        "http://wahapedia.ru/wh40k11ed/factions/"
                        "space-marines/Shared-Unit"
                    ),
                    "applicableOutputSlugs": ["space-marines", "ultramarines"],
                },
                {
                    "status": "subset-candidate",
                    "identityKey": "wahapedia:space-marines:Crusader-Squad",
                    "sourceFactionSlug": "space-marines",
                    "datasheetSlug": "Crusader-Squad",
                    "targetUrl": (
                        "http://wahapedia.ru/wh40k11ed/factions/"
                        "space-marines/Crusader-Squad"
                    ),
                },
            ]
        }

        direct, candidates = refresh.selected_edition_records(
            report,
            {("ultramarines", "Shared-Unit")},
        )

        self.assertEqual(
            [(record["outputSlug"], record["datasheetSlug"]) for record in direct],
            [("space-marines", "Shared-Unit")],
        )
        self.assertEqual(candidates[0]["outputSlug"], "candidates/space-marines")

    def test_stage_edition_payload_revalidates_comparison_hash(self):
        live = target_edition_payload(card_payload(strength="16"))
        manifest_record = refresh.export_manifest_record(live)
        record = {
            "status": "target-changed",
            "identityKey": "wahapedia:aeldari:Avatar-of-Khaine",
            "sourceFactionSlug": "aeldari",
            "outputSlug": "aeldari",
            "datasheetSlug": "Avatar-of-Khaine",
            "url": live["source"]["url"],
            "targetCanonicalSourceId": manifest_record["canonicalSourceId"],
            "targetSharedCoreHash": manifest_record["sharedCoreHash"],
            "targetEditionComparisonHash": (
                refresh.edition_checker.edition_comparison_hash(live)
            ),
        }

        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.object(
            refresh,
            "parse_datasheet",
            return_value=live,
        ):
            root = Path(tmpdir)
            refresh.fetch_and_stage_edition_payloads(
                [record],
                root / "json",
                root / "candidates",
                "requests",
            )
            staged = json.loads(
                root.joinpath(
                    "json",
                    "aeldari",
                    "Avatar-of-Khaine.json",
                ).read_text(encoding="utf-8")
            )

        self.assertIn("/wh40k11ed/", staged["source"]["url"])
        self.assertEqual(staged["source"]["output_slug"], "aeldari")

    def test_select_records_applies_report_with_exclusions(self):
        local = card_payload()
        live = card_payload(strength="16")
        record = changed_record(local, live)
        added = {
            **record,
            "status": "added",
            "datasheetSlug": "New-Unit",
            "localSharedCoreHash": "",
        }
        removed = {**record, "status": "removed", "datasheetSlug": "Old-Unit"}
        report = report_for([record, added, removed])

        selected = refresh.selected_refresh_records(
            report,
            {("aeldari", "New-Unit")},
        )

        self.assertEqual(
            [(item["status"], item["datasheetSlug"]) for item in selected],
            [("changed", "Avatar-of-Khaine")],
        )

    def test_validate_report_rejects_manifest_only_or_failed_audits(self):
        report = report_for([])
        report["contentCompared"] = False
        with self.assertRaisesRegex(refresh.RefreshError, "Manifest-only"):
            refresh.validate_report_compatibility(report)

        report["contentCompared"] = True
        report["totals"]["fetchFailures"] = 1
        with self.assertRaisesRegex(refresh.RefreshError, "fetch failures"):
            refresh.validate_report_compatibility(report)

    def test_apply_rejects_cross_edition_discovery_report(self):
        report = {
            "reportKind": "wahapedia-edition-discovery",
            "reportSchemaVersion": refresh.update_checker.REPORT_SCHEMA_VERSION,
        }

        with self.assertRaisesRegex(refresh.RefreshError, "audit-only"):
            refresh.validate_report_compatibility(report)

    def test_stale_local_hash_is_rejected(self):
        local = card_payload()
        live = card_payload(strength="16")
        record = changed_record(local, live)

        with tempfile.TemporaryDirectory() as tmpdir:
            json_root = Path(tmpdir)
            json_root.joinpath("export-manifest.json").write_text(
                json.dumps(
                    {
                        "records": [
                            {
                                **refresh.export_manifest_record(local),
                                "sharedCoreHash": "different-now",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(refresh.RefreshError, "local hash changed"):
                refresh.validate_local_report_state([record], json_root)

    def test_fetch_stage_revalidates_live_hash_and_writes_output_slug(self):
        local = card_payload()
        live = card_payload(strength="16")
        record = changed_record(local, live)

        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.object(
            refresh,
            "parse_datasheet",
            return_value=live,
        ) as parse_datasheet:
            stage_root = Path(tmpdir)
            refresh.fetch_and_stage_payloads([record], stage_root, "requests")
            staged = json.loads(
                stage_root.joinpath("aeldari", "Avatar-of-Khaine.json").read_text(
                    encoding="utf-8"
                )
            )

        parse_datasheet.assert_called_once()
        self.assertEqual(staged["source"]["output_slug"], "aeldari")
        self.assertEqual(staged["weapons"]["melee_weapons"][0]["s"], "16")

    def test_source_manifest_adds_new_card_without_removing_old_card(self):
        local = card_payload(datasheet_slug="Old-Unit")
        new = card_payload(datasheet_slug="New-Unit")
        live_record = refresh.export_manifest_record(new)
        added = {
            "status": "added",
            "outputSlug": "aeldari",
            "datasheetSlug": "New-Unit",
            "canonicalSourceId": live_record["canonicalSourceId"],
            "url": live_record["normalizedSourceUrl"],
            "liveSharedCoreHash": live_record["sharedCoreHash"],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source_dir = root / "source"
            json_root = root / "json"
            stage_source = root / "stage-source"
            source_dir.mkdir()
            faction_dir = json_root / "aeldari"
            faction_dir.mkdir(parents=True)
            faction_dir.joinpath("index.json").write_text(
                json.dumps([local]),
                encoding="utf-8",
            )
            staged = refresh.stage_source_manifests(
                [added],
                source_dir,
                json_root,
                stage_source,
            )
            items = json.loads(staged[0][0].read_text(encoding="utf-8"))

        self.assertEqual(len(items), 2)
        self.assertEqual(
            {Path(item["href"]).name for item in items},
            {"Old-Unit", "New-Unit"},
        )

    def test_browser_capture_fetches_shared_card_once_and_stages_duplicates(self):
        first = changed_record(card_payload(), card_payload(strength="16"))
        second = {
            **first,
            "outputSlug": "craftworld-subset",
        }
        driver = mock.Mock()
        wait = object()

        def capture(_driver, _wait, _url, _slug, _filters, destination):
            refresh.Image.new("RGB", (200, 200), "white").save(destination)

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            with mock.patch.object(
                refresh,
                "browser_capture_tools",
                return_value=(mock.Mock(return_value=(driver, wait)), capture),
            ) as capture_tools:
                refresh.capture_and_stage_pngs(
                    [first, second],
                    root / "cards",
                    root / "raw",
                    backend="browser",
                    delay=0,
                    timeout=1,
                    attempts=1,
                )

            first_png = root / "cards" / "aeldari" / "Avatar-of-Khaine.png"
            second_png = (
                root
                / "cards"
                / "craftworld-subset"
                / "Avatar-of-Khaine.png"
            )
            self.assertTrue(first_png.exists())
            self.assertTrue(second_png.exists())

        capture_tools.assert_called_once()
        driver.quit.assert_called_once()

    def test_capture_failure_leaves_local_assets_unchanged_and_diagnostics(self):
        local = card_payload()
        live = card_payload(strength="16")
        record = changed_record(local, live)
        report = report_for([record])

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            json_root = root / "json"
            faction_dir = json_root / "aeldari"
            faction_dir.mkdir(parents=True)
            original_path = faction_dir / "Avatar-of-Khaine.json"
            original_path.write_text(json.dumps(local), encoding="utf-8")
            faction_dir.joinpath("index.json").write_text(
                json.dumps([local]),
                encoding="utf-8",
            )
            json_root.joinpath("export-manifest.json").write_text(
                json.dumps({"records": [refresh.export_manifest_record(local)]}),
                encoding="utf-8",
            )
            report_path = root / "report.json"
            report_path.write_text(json.dumps(report), encoding="utf-8")
            args = SimpleNamespace(
                report_path=str(report_path),
                exclude=[],
                source_dir=str(root / "source"),
                json_root=str(json_root),
                source_cards_root=str(root / "cards"),
                builder_root=str(root / "builder"),
                docs_data_root=str(root / "docs-data"),
                faction_rules_root=str(root / "rules"),
                staging_root=str(root / "staging"),
                fetch_backend="requests",
                screenshot_delay=0,
                screenshot_timeout=1,
                screenshot_attempts=1,
            )

            with mock.patch.object(
                refresh,
                "fetch_and_stage_payloads",
            ), mock.patch.object(
                refresh,
                "capture_and_stage_pngs",
                side_effect=RuntimeError("capture failed"),
            ):
                with self.assertRaisesRegex(RuntimeError, "capture failed"):
                    refresh.run_apply(args)

            current = json.loads(original_path.read_text(encoding="utf-8"))
            diagnostics = json.loads(
                root.joinpath(
                    "staging",
                    report["reportId"],
                    "diagnostics.json",
                ).read_text(encoding="utf-8")
            )

        self.assertEqual(current["weapons"]["melee_weapons"][0]["s"], "14")
        self.assertEqual(diagnostics["status"], "failed")
        self.assertIn("capture failed", diagnostics["error"])

    def test_builder_regression_counts_may_improve_but_not_increase(self):
        refresh.validate_regression_totals(
            {
                "missingStatsCount": 0,
                "manualSelectionCount": 1,
                "manualWargearCount": 6,
                "renderIssueCount": 0,
            },
            {
                "missingStatsCount": 0,
                "manualSelectionCount": 0,
                "manualWargearCount": 5,
                "renderIssueCount": 0,
            },
        )
        with self.assertRaisesRegex(refresh.RefreshError, "regressed"):
            refresh.validate_regression_totals(
                {
                    "missingStatsCount": 0,
                    "manualSelectionCount": 1,
                    "manualWargearCount": 6,
                    "renderIssueCount": 0,
                },
                {
                    "missingStatsCount": 1,
                    "manualSelectionCount": 1,
                    "manualWargearCount": 6,
                    "renderIssueCount": 0,
                },
            )

    def test_promotion_replaces_prepared_assets_after_validation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            stage = root / "stage"
            final = root / "final"
            stage_json = stage / "json"
            stage_builder = stage / "builder"
            stage_docs = stage / "docs"
            stage_cards = stage / "cards"
            staged_manifest = stage / "source" / "aeldari-links.json"
            final_json = final / "json"
            final_builder = final / "builder"
            final_docs = final / "docs"
            final_cards = final / "cards"
            final_manifest = final / "source" / "aeldari-links.json"

            for directory, value in (
                (stage_json, "new-json"),
                (stage_builder, "new-builder"),
                (stage_docs, "new-docs"),
                (final_json, "old-json"),
                (final_builder, "old-builder"),
                (final_docs, "old-docs"),
            ):
                directory.mkdir(parents=True)
                directory.joinpath("value.txt").write_text(value, encoding="utf-8")
            stage_cards.joinpath("aeldari").mkdir(parents=True)
            stage_cards.joinpath("aeldari", "One.png").write_bytes(b"new-png")
            final_cards.joinpath("aeldari").mkdir(parents=True)
            final_cards.joinpath("aeldari", "One.png").write_bytes(b"old-png")
            staged_manifest.parent.mkdir(parents=True)
            staged_manifest.write_text("new-manifest", encoding="utf-8")
            final_manifest.parent.mkdir(parents=True)
            final_manifest.write_text("old-manifest", encoding="utf-8")

            refresh.promote_staged_assets(
                stage_root=stage,
                stage_json_root=stage_json,
                final_json_root=final_json,
                stage_builder_root=stage_builder,
                final_builder_root=final_builder,
                stage_docs_root=stage_docs,
                final_docs_root=final_docs,
                staged_cards_root=stage_cards,
                final_cards_root=final_cards,
                staged_manifests=[(staged_manifest, final_manifest)],
            )

            self.assertEqual(
                final_json.joinpath("value.txt").read_text(encoding="utf-8"),
                "new-json",
            )
            self.assertEqual(
                final_cards.joinpath("aeldari", "One.png").read_bytes(),
                b"new-png",
            )
            self.assertEqual(
                final_manifest.read_text(encoding="utf-8"),
                "new-manifest",
            )

    def test_promotion_rolls_back_when_a_later_move_fails(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            stage = root / "stage"
            final = root / "final"
            stage_json = stage / "json"
            stage_builder = stage / "builder"
            stage_docs = stage / "docs"
            stage_cards = stage / "cards"
            final_json = final / "json"
            final_builder = final / "builder"
            final_docs = final / "docs"
            final_cards = final / "cards"

            for directory, value in (
                (stage_json, "new-json"),
                (stage_builder, "new-builder"),
                (stage_docs, "new-docs"),
                (final_json, "old-json"),
                (final_builder, "old-builder"),
                (final_docs, "old-docs"),
            ):
                directory.mkdir(parents=True)
                directory.joinpath("value.txt").write_text(value, encoding="utf-8")
            stage_cards.mkdir(parents=True)
            final_cards.mkdir(parents=True)

            original_move = refresh._move_with_backup
            call_count = 0

            def fail_second_move(staged, target, backup_root, actions):
                nonlocal call_count
                call_count += 1
                if call_count == 2:
                    raise RuntimeError("promotion interrupted")
                return original_move(staged, target, backup_root, actions)

            with mock.patch.object(
                refresh,
                "_move_with_backup",
                side_effect=fail_second_move,
            ):
                with self.assertRaisesRegex(RuntimeError, "promotion interrupted"):
                    refresh.promote_staged_assets(
                        stage_root=stage,
                        stage_json_root=stage_json,
                        final_json_root=final_json,
                        stage_builder_root=stage_builder,
                        final_builder_root=final_builder,
                        stage_docs_root=stage_docs,
                        final_docs_root=final_docs,
                        staged_cards_root=stage_cards,
                        final_cards_root=final_cards,
                        staged_manifests=[],
                    )

            self.assertEqual(
                final_json.joinpath("value.txt").read_text(encoding="utf-8"),
                "old-json",
            )
            self.assertEqual(
                stage_json.joinpath("value.txt").read_text(encoding="utf-8"),
                "new-json",
            )


if __name__ == "__main__":
    unittest.main()
