import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "compose_edition_dataset.py"
spec = importlib.util.spec_from_file_location("compose_edition_dataset", MODULE_PATH)
compose = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(compose)


def payload(edition, faction, slug, output_slug, strength):
    url = f"http://wahapedia.ru/{edition}/factions/{faction}/{slug}"
    return {
        "exportSchemaVersion": 1,
        "parserVersion": "test",
        "source": {
            "url": url,
            "normalizedUrl": url,
            "canonicalSourceId": f"{edition}:{faction}:{slug}",
            "faction_slug": faction,
            "datasheet_slug": slug,
            "output_slug": output_slug,
        },
        "name": slug.replace("-", " "),
        "characteristics": {"M": "6", "T": "4", "Sv": "3+", "W": "2", "Ld": "6+", "OC": "1"},
        "weapons": {"ranged_weapons": [{"name": "Gun", "s": strength}], "melee_weapons": []},
        "abilities": {"core": [], "faction": [], "datasheet": [], "other": []},
        "unit_composition": [],
        "keywords": [],
        "faction_keywords": [],
        "sections": [],
        "quality": {"rawSectionTitles": []},
    }


class ComposeEditionDatasetTests(unittest.TestCase):
    def test_target_overrides_baseline_and_unmatched_baseline_is_carried(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            baseline_json = root / "baseline-json"
            baseline_cards = root / "baseline-cards"
            native_root = root / "native"
            output_root = root / "composite"

            baseline_payloads = [
                payload("wh40k10ed", "aeldari", "Avatar", "aeldari", "10"),
                payload("wh40k10ed", "orks", "Old-Ork", "orks", "8"),
                payload("wh40k10ed", "space-marines", "Captain", "ultramarines", "6"),
                payload("wh40k10ed", "space-marines", "Marine", "space-marines", "5"),
            ]
            for item in baseline_payloads:
                output_slug = item["source"]["output_slug"]
                faction_dir = baseline_json / output_slug
                faction_dir.mkdir(parents=True, exist_ok=True)
                slug = item["source"]["datasheet_slug"]
                (faction_dir / f"{slug}.json").write_text(json.dumps(item), encoding="utf-8")
                card_dir = baseline_cards / output_slug
                card_dir.mkdir(parents=True, exist_ok=True)
                (card_dir / f"{slug}.png").write_bytes(b"png")
            for faction_dir in baseline_json.iterdir():
                cards = [
                    json.loads(path.read_text(encoding="utf-8"))
                    for path in faction_dir.glob("*.json")
                ]
                (faction_dir / "index.json").write_text(json.dumps(cards), encoding="utf-8")
            compose.write_export_manifest(baseline_json)

            native_payloads = [
                payload("wh40k11ed", "aeldari", "Avatar", "aeldari", "12"),
                payload("wh40k11ed", "necrons", "New-Necron", "necrons", "9"),
                payload("wh40k11ed", "space-marines", "Crusader-Squad", "space-marines", "7"),
            ]
            manifest_records = []
            for item in native_payloads:
                faction = item["source"]["faction_slug"]
                slug = item["source"]["datasheet_slug"]
                json_path = native_root / "json" / faction / f"{slug}.json"
                png_path = native_root / "factions" / faction / f"{slug}.png"
                json_path.parent.mkdir(parents=True, exist_ok=True)
                png_path.parent.mkdir(parents=True, exist_ok=True)
                json_path.write_text(json.dumps(item), encoding="utf-8")
                png_path.write_bytes(b"png")
                manifest_records.append(
                    {
                        "sourceFactionSlug": faction,
                        "datasheetSlug": slug,
                        "url": item["source"]["url"],
                        "jsonPath": str(json_path.relative_to(native_root)),
                        "pngPath": str(png_path.relative_to(native_root)),
                    }
                )
            (native_root / "native-manifest.json").write_text(
                json.dumps(
                    {
                        "targetEdition": "wh40k11ed",
                        "sitemapHash": "sitemap",
                        "nativeCardCount": len(manifest_records),
                        "records": manifest_records,
                    }
                ),
                encoding="utf-8",
            )

            manifest = compose.build_composite(
                baseline_json_root=baseline_json,
                baseline_cards_root=baseline_cards,
                native_root=native_root,
                output_root=output_root,
                enforce_snapshot_counts=False,
            )
            avatar = json.loads(
                (output_root / "json" / "aeldari" / "Avatar.json").read_text(encoding="utf-8")
            )

        self.assertEqual(avatar["weapons"]["ranged_weapons"][0]["s"], "12")
        self.assertEqual(avatar["editionMetadata"]["editionStatus"], "native-target")
        self.assertEqual(manifest["statusCounts"]["carried-forward"], 3)
        self.assertEqual(manifest["statusCounts"]["native-added"], 1)
        self.assertEqual(manifest["candidateCount"], 1)
        self.assertEqual(manifest["candidates"][0]["datasheetSlug"], "Crusader-Squad")


if __name__ == "__main__":
    unittest.main()
