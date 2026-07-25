import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bs4 import BeautifulSoup


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "check_wahapedia_editions.py"
spec = importlib.util.spec_from_file_location("check_wahapedia_editions", MODULE_PATH)
edition_check = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(edition_check)


def payload(
    edition: str,
    faction_slug: str,
    datasheet_slug: str,
    *,
    output_slug: str | None = None,
    name: str | None = None,
    strength: str = "4",
) -> dict[str, object]:
    url = (
        f"http://wahapedia.ru/{edition}/factions/"
        f"{faction_slug}/{datasheet_slug}"
    )
    source = {
        "url": url,
        "normalizedUrl": url,
        "canonicalSourceId": edition_check.canonical_source_id(url),
        "faction_slug": faction_slug,
        "datasheet_slug": datasheet_slug,
        "fetchedAt": "2026-07-24T00:00:00+00:00",
        "contentHash": f"content-{edition}-{strength}",
    }
    if output_slug:
        source["output_slug"] = output_slug
    return {
        "exportSchemaVersion": edition_check.EXPORT_SCHEMA_VERSION,
        "parserVersion": edition_check.PARSER_VERSION,
        "source": source,
        "name": name or datasheet_slug.replace("-", " "),
        "base_size": "32mm",
        "characteristics": {
            "M": '6"',
            "T": "4",
            "Sv": "3+",
            "W": "4",
            "Ld": "6+",
            "OC": "1",
        },
        "weapons": {
            "ranged_weapons": [],
            "melee_weapons": [{"name": "Blade", "s": strength}],
        },
        "abilities": {
            "core": [],
            "faction": [],
            "datasheet": [],
            "other": [],
        },
        "unit_composition": [{"type": "list", "items": ["1 model"]}],
        "keywords": ["INFANTRY"],
        "faction_keywords": [faction_slug.upper()],
        "sections": [
            {"title": "ABILITIES", "entries": []},
            {
                "title": "UNIT COMPOSITION",
                "entries": [{"type": "list", "items": ["1 model"]}],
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


def write_catalog(
    json_root: Path,
    output_slug: str,
    payloads: list[dict[str, object]],
    *,
    omit_card_slugs: set[str] | None = None,
) -> None:
    catalog_dir = json_root / output_slug
    catalog_dir.mkdir(parents=True)
    omit_card_slugs = omit_card_slugs or set()
    indexed = []
    for original in payloads:
        item = json.loads(json.dumps(original))
        item["source"]["output_slug"] = output_slug
        indexed.append(item)
        slug = item["source"]["datasheet_slug"]
        if slug not in omit_card_slugs:
            (catalog_dir / f"{slug}.json").write_text(
                json.dumps(item),
                encoding="utf-8",
            )
    (catalog_dir / "index.json").write_text(
        json.dumps(indexed),
        encoding="utf-8",
    )


def sitemap(*urls: str) -> str:
    body = "".join(f"<url><loc>{url}</loc></url>" for url in urls)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{body}</urlset>"
    )


class CheckWahapediaEditionsTests(unittest.TestCase):
    def test_edition_neutral_identity_matches_both_edition_urls(self):
        ten = "https://wahapedia.ru/wh40k10ed/factions/aeldari/Avatar-of-Khaine"
        eleven = "https://wahapedia.ru/wh40k11ed/factions/aeldari/Avatar-of-Khaine"

        self.assertEqual(
            edition_check.edition_neutral_source_key_from_url(ten),
            "wahapedia:aeldari:Avatar-of-Khaine",
        )
        self.assertEqual(
            edition_check.edition_neutral_source_key_from_url(ten),
            edition_check.edition_neutral_source_key_from_url(eleven),
        )
        self.assertNotEqual(
            edition_check.canonical_source_id(ten),
            edition_check.canonical_source_id(eleven),
        )

    def test_source_book_provenance_parses_embedded_book_metadata(self):
        soup = BeautifulSoup(
            """
            <div class="dsOuterFrame datasheet">
              <div class="dsPicWide">
                <img class="logo3"
                     title="Faction Pack. Adeptus Custodes (10th edition, version 1.0)">
              </div>
            </div>
            """,
            "html.parser",
        )

        result = edition_check.source_book_provenance(
            soup.select_one("div.datasheet")
        )

        self.assertEqual(result["kind"], "Faction Pack")
        self.assertEqual(result["title"], "Adeptus Custodes")
        self.assertEqual(result["edition"], "10")
        self.assertEqual(result["version"], "1.0")

    def test_edition_comparison_hash_ignores_markup_only_differences(self):
        local = payload("wh40k10ed", "t-au-empire", "Breacher-Team")
        target = payload("wh40k11ed", "t-au-empire", "Breacher-Team")
        local["keywords"] = ["INFANTRY", "BATTLELINE", "BREACHER TEAM"]
        target["keywords"] = ["INFANTRY ; BATTLELINE ; BREACHER TEAM"]
        local["abilities"]["datasheet"] = [
            {
                "type": "rule",
                "name": "Test",
                "text": "Within range , models have the Feel No Pain 4+ ability.",
            }
        ]
        target["abilities"]["datasheet"] = [
            {
                "type": "rule",
                "name": "Test",
                "text": "Within range, models have the",
            },
            {
                "type": "rule",
                "name": "Feel No Pain 4+",
                "text": "ability.",
            },
        ]
        local["characteristics"]["Sv"] = "3+"
        local["characteristics"]["Ld"] = "6+"
        target["characteristics"]["SV"] = target["characteristics"].pop("Sv")
        target["characteristics"]["LD"] = target["characteristics"].pop("Ld")

        self.assertNotEqual(
            edition_check.export_manifest_record(local)["sharedCoreHash"],
            edition_check.export_manifest_record(target)["sharedCoreHash"],
        )
        self.assertEqual(
            edition_check.edition_comparison_hash(local),
            edition_check.edition_comparison_hash(target),
        )

    def test_hybrid_report_classifies_overlay_and_deduplicates_fetches(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            json_root = Path(tmpdir) / "json"
            avatar = payload(
                "wh40k10ed",
                "aeldari",
                "Avatar-of-Khaine",
                output_slug="aeldari",
            )
            changed = payload(
                "wh40k10ed",
                "aeldari",
                "Changed-Unit",
                output_slug="aeldari",
            )
            carried = payload(
                "wh40k10ed",
                "orks",
                "Existing-Ork",
                output_slug="orks",
            )
            renamed = payload(
                "wh40k10ed",
                "orks",
                "Old-Slug",
                output_slug="orks",
                name="Renamed Hero",
            )
            shared = payload(
                "wh40k10ed",
                "space-marines",
                "Shared-Captain",
                output_slug="space-marines",
            )
            write_catalog(json_root, "aeldari", [avatar, changed])
            write_catalog(json_root, "orks", [carried, renamed])
            write_catalog(json_root, "space-marines", [shared])
            write_catalog(json_root, "ultramarines", [shared])

            target_payloads = {
                "Avatar-of-Khaine": payload(
                    "wh40k11ed", "aeldari", "Avatar-of-Khaine"
                ),
                "Changed-Unit": payload(
                    "wh40k11ed", "aeldari", "Changed-Unit", strength="8"
                ),
                "Bannernob": payload("wh40k11ed", "orks", "Bannernob"),
                "Renamed-Hero": payload(
                    "wh40k11ed",
                    "orks",
                    "Renamed-Hero",
                    name="Renamed Hero",
                ),
                "Shared-Captain": payload(
                    "wh40k11ed", "space-marines", "Shared-Captain"
                ),
                "Crusader-Squad": payload(
                    "wh40k11ed", "space-marines", "Crusader-Squad"
                ),
            }
            calls = []

            def fetcher(url, backend):
                calls.append((url, backend))
                slug = edition_check.wahapedia_datasheet_url_parts(url)[2]
                return target_payloads[slug], {
                    "rawTitle": "Codex. Example (10th edition, version 1.0)",
                    "edition": "10",
                }

            target_xml = sitemap(
                *[
                    (
                        "https://wahapedia.ru/wh40k11ed/factions/"
                        f"{item['source']['faction_slug']}/{slug}"
                    )
                    for slug, item in target_payloads.items()
                ],
                "https://wahapedia.ru/wh40k11ed/factions/aeldari/asuryani",
                "https://wahapedia.ru/wh40k11ed/factions/necrons/New-Necron",
            )
            report = edition_check.build_report(
                baseline_edition="wh40k10ed",
                target_edition="wh40k11ed",
                json_root=json_root,
                target_sitemap_url="https://example.test/11.xml",
                target_sitemap_xml=target_xml,
                fetch_backend="requests",
                workers=4,
                target_fetcher=fetcher,
            )
            second = edition_check.build_report(
                baseline_edition="wh40k10ed",
                target_edition="wh40k11ed",
                json_root=json_root,
                target_sitemap_url="https://example.test/11.xml",
                target_sitemap_xml=target_xml,
                fetch_backend="requests",
                workers=4,
                target_fetcher=fetcher,
            )

        by_identity = {
            record["identityKey"]: record for record in report["records"]
        }
        self.assertEqual(
            by_identity["wahapedia:aeldari:Avatar-of-Khaine"]["status"],
            "target-unchanged",
        )
        self.assertEqual(
            by_identity["wahapedia:aeldari:Changed-Unit"]["status"],
            "target-changed",
        )
        self.assertEqual(
            by_identity["wahapedia:orks:Existing-Ork"]["status"],
            "carried-forward",
        )
        self.assertEqual(
            by_identity["wahapedia:orks:Bannernob"]["status"],
            "edition-added",
        )
        self.assertEqual(
            by_identity["wahapedia:space-marines:Crusader-Squad"]["status"],
            "subset-candidate",
        )
        self.assertEqual(
            by_identity["wahapedia:orks:Renamed-Hero"]["status"],
            "possible-rename",
        )
        self.assertEqual(
            by_identity["wahapedia:space-marines:Shared-Captain"][
                "applicableOutputSlugs"
            ],
            ["space-marines", "ultramarines"],
        )
        self.assertEqual(report["target"]["outOfScopeFactionCounts"], {"necrons": 1})
        self.assertEqual(report["totals"]["outOfScopeTargetCandidates"], 1)
        self.assertEqual(report["inventory"]["uniqueLiveRequestCount"], 6)
        self.assertEqual(len(calls), 12)
        self.assertEqual(report["contentFingerprint"], second["contentFingerprint"])
        self.assertEqual(edition_check.report_exit_code(report), 1)
        self.assertNotIn('"removed"', json.dumps(report))

    def test_failures_take_precedence_over_reviewable_changes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            json_root = Path(tmpdir) / "json"
            missing = payload(
                "wh40k10ed",
                "aeldari",
                "Missing-Card",
                output_slug="aeldari",
            )
            good = payload(
                "wh40k10ed",
                "aeldari",
                "Fetch-Fails",
                output_slug="aeldari",
            )
            write_catalog(
                json_root,
                "aeldari",
                [missing, good],
                omit_card_slugs={"Missing-Card"},
            )

            target_xml = sitemap(
                "https://wahapedia.ru/wh40k11ed/factions/aeldari/Fetch-Fails"
            )

            def failing_fetcher(url, backend):
                raise RuntimeError("network unavailable")

            report = edition_check.build_report(
                baseline_edition="wh40k10ed",
                target_edition="wh40k11ed",
                json_root=json_root,
                target_sitemap_url="https://example.test/11.xml",
                target_sitemap_xml=target_xml,
                fetch_backend="requests",
                workers=2,
                target_fetcher=failing_fetcher,
            )

        statuses = {record["status"] for record in report["records"]}
        self.assertIn("missing-baseline-export", statuses)
        self.assertIn("fetch-failure", statuses)
        self.assertTrue(report["hasReliabilityFailures"])
        self.assertEqual(edition_check.report_exit_code(report), 2)

    def test_unchanged_and_carried_forward_only_exit_zero(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            json_root = Path(tmpdir) / "json"
            compared = payload(
                "wh40k10ed",
                "aeldari",
                "Compared",
                output_slug="aeldari",
            )
            carried = payload(
                "wh40k10ed",
                "aeldari",
                "Carried",
                output_slug="aeldari",
            )
            write_catalog(json_root, "aeldari", [compared, carried])
            report = edition_check.build_report(
                baseline_edition="wh40k10ed",
                target_edition="wh40k11ed",
                json_root=json_root,
                target_sitemap_url="https://example.test/11.xml",
                target_sitemap_xml=sitemap(
                    "https://wahapedia.ru/wh40k11ed/factions/aeldari/Compared"
                ),
                fetch_backend="requests",
                workers=1,
                target_fetcher=lambda url, backend: (
                    payload("wh40k11ed", "aeldari", "Compared"),
                    {},
                ),
            )

        self.assertFalse(report["hasReviewableUpdates"])
        self.assertFalse(report["hasReliabilityFailures"])
        self.assertEqual(edition_check.report_exit_code(report), 0)

    def test_write_report_is_the_only_requested_output(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            json_root = root / "json"
            local = payload(
                "wh40k10ed",
                "aeldari",
                "Compared",
                output_slug="aeldari",
            )
            write_catalog(json_root, "aeldari", [local])
            before = {
                path.relative_to(root): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file()
            }
            report = edition_check.build_report(
                baseline_edition="wh40k10ed",
                target_edition="wh40k11ed",
                json_root=json_root,
                target_sitemap_url="https://example.test/11.xml",
                target_sitemap_xml=sitemap(
                    "https://wahapedia.ru/wh40k11ed/factions/aeldari/Compared"
                ),
                fetch_backend="requests",
                workers=1,
                target_fetcher=lambda url, backend: (
                    payload("wh40k11ed", "aeldari", "Compared"),
                    {},
                ),
            )
            report_path = root / "validation" / "edition-report.json"
            edition_check.write_report(report, report_path)
            after = {
                path.relative_to(root): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file() and path != report_path
            }

        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
