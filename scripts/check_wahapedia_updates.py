import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from datasheet_schema import (
        EXPORT_SCHEMA_VERSION,
        PARSER_VERSION,
        export_manifest_record,
        normalize_source_url,
    )
    from export_datasheet_json import load_manifest, parse_datasheet, slug_from_url
    from build_sitemap_manifests import fetch_sitemap_xml, manifests_from_sitemap
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from datasheet_schema import (
        EXPORT_SCHEMA_VERSION,
        PARSER_VERSION,
        export_manifest_record,
        normalize_source_url,
    )
    from export_datasheet_json import load_manifest, parse_datasheet, slug_from_url
    from build_sitemap_manifests import fetch_sitemap_xml, manifests_from_sitemap


DEFAULT_SITEMAP_URL = "https://wahapedia.ru/wh40k10ed/SiteMap.xml"
DEFAULT_REPORT_PATH = "out/validation/wahapedia-update-report.json"


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Check live Wahapedia datasheets for drift from local captures."
    )
    parser.add_argument(
        "--output-slug",
        action="append",
        default=[],
        help="Faction output slug to check. Repeat as needed. Defaults to all local manifests.",
    )
    parser.add_argument(
        "--fetch-backend",
        choices=("auto", "requests", "browser"),
        default="auto",
        help="Fetch backend for live datasheet content.",
    )
    parser.add_argument(
        "--content",
        dest="content",
        action="store_true",
        default=True,
        help="Fetch live datasheets and compare parsed content. Enabled by default.",
    )
    parser.add_argument(
        "--manifest-only",
        dest="content",
        action="store_false",
        help="Only compare live and local datasheet URL lists.",
    )
    parser.add_argument(
        "--report-path",
        default=DEFAULT_REPORT_PATH,
        help="Where to write the update report JSON.",
    )
    parser.add_argument(
        "--source-dir",
        default="out/source",
        help="Directory containing local <slug>-links.json manifests.",
    )
    parser.add_argument(
        "--json-root",
        default="out/json",
        help="Root directory containing local exported JSON and export-manifest.json.",
    )
    parser.add_argument(
        "--sitemap-url",
        default=DEFAULT_SITEMAP_URL,
        help="Override the sitemap URL for tests or alternate sources.",
    )
    return parser.parse_args()


def normalized_urls(items: list[dict[str, str]]) -> set[str]:
    urls = set()
    for item in items:
        url = normalize_source_url(str(item.get("href") or item.get("url") or ""))
        if url:
            urls.add(url)
    return urls


def discover_output_slugs(source_dir: Path, requested_slugs: list[str]) -> list[str]:
    cleaned = sorted({slug.strip() for slug in requested_slugs if slug.strip()})
    if cleaned:
        return cleaned
    return sorted(
        path.name[: -len("-links.json")]
        for path in source_dir.glob("*-links.json")
        if path.name.endswith("-links.json")
    )


def load_export_records(json_root: Path) -> dict[tuple[str, str], dict[str, object]]:
    manifest_path = json_root / "export-manifest.json"
    if not manifest_path.exists():
        return {}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    records = manifest.get("records", []) if isinstance(manifest, dict) else []
    result = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        output_slug = str(record.get("outputSlug") or "").strip()
        datasheet_slug = str(record.get("datasheetSlug") or "").strip()
        if output_slug and datasheet_slug:
            result[(output_slug, datasheet_slug)] = record
    return result


def compare_manifest_urls(
    output_slug: str,
    local_items: list[dict[str, str]],
    live_items: list[dict[str, str]],
) -> dict[str, list[dict[str, str]]]:
    local_urls = normalized_urls(local_items)
    live_urls = normalized_urls(live_items)
    return {
        "added": [
            {"datasheetSlug": slug_from_url(url), "url": url}
            for url in sorted(live_urls - local_urls)
        ],
        "removed": [
            {"datasheetSlug": slug_from_url(url), "url": url}
            for url in sorted(local_urls - live_urls)
        ],
        "common": [
            {
                "outputSlug": output_slug,
                "datasheetSlug": slug_from_url(url),
                "url": url,
            }
            for url in sorted(local_urls & live_urls)
        ],
    }


def compare_live_content(
    output_slug: str,
    common_items: list[dict[str, str]],
    export_records: dict[tuple[str, str], dict[str, object]],
    fetch_backend: str,
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    changed = []
    unchanged = []
    missing_local_export = []
    fetch_failures = []

    for item in common_items:
        datasheet_slug = str(item["datasheetSlug"])
        url = str(item["url"])
        local_record = export_records.get((output_slug, datasheet_slug))
        if local_record is None:
            missing_local_export.append({"datasheetSlug": datasheet_slug, "url": url})
            continue

        try:
            live_payload = parse_datasheet(url, fetch_backend=fetch_backend)
            live_record = export_manifest_record(live_payload)
        except Exception as error:
            fetch_failures.append(
                {
                    "datasheetSlug": datasheet_slug,
                    "url": url,
                    "error": str(error),
                }
            )
            continue

        local_hash = str(local_record.get("sharedCoreHash") or "")
        live_hash = str(live_record.get("sharedCoreHash") or "")
        record = {
            "datasheetSlug": datasheet_slug,
            "url": url,
            "localSharedCoreHash": local_hash,
            "liveSharedCoreHash": live_hash,
        }
        if live_hash != local_hash:
            changed.append(record)
        else:
            unchanged.append(
                {
                    "datasheetSlug": datasheet_slug,
                    "url": url,
                    "sharedCoreHash": live_hash,
                }
            )

    return changed, unchanged, missing_local_export, fetch_failures


def build_report(
    *,
    output_slugs: list[str],
    source_dir: Path,
    json_root: Path,
    live_manifests: dict[str, list[dict[str, str]]],
    content: bool,
    fetch_backend: str,
) -> dict[str, object]:
    export_records = load_export_records(json_root) if content else {}
    factions = []

    for output_slug in output_slugs:
        local_manifest_path = source_dir / f"{output_slug}-links.json"
        if not local_manifest_path.exists():
            raise FileNotFoundError(f"Local manifest not found: {local_manifest_path}")
        local_items = load_manifest(local_manifest_path)
        manifest_source = "sitemap"
        live_items = live_manifests.get(output_slug)
        if live_items is None:
            # Filtered subset manifests such as space-wolves are not canonical
            # sitemap factions. They can still be checked for content drift.
            manifest_source = "local-fallback"
            live_items = local_items

        comparison = compare_manifest_urls(
            output_slug,
            local_items,
            live_items,
        )
        changed: list[dict[str, object]] = []
        unchanged: list[dict[str, object]] = []
        missing_local_export: list[dict[str, object]] = []
        fetch_failures: list[dict[str, object]] = []

        if content:
            (
                changed,
                unchanged,
                missing_local_export,
                fetch_failures,
            ) = compare_live_content(
                output_slug,
                comparison["common"],
                export_records,
                fetch_backend,
            )

        counts = {
            "added": len(comparison["added"]),
            "removed": len(comparison["removed"]),
            "changed": len(changed),
            "unchanged": len(unchanged),
            "missingLocalExport": len(missing_local_export),
            "fetchFailures": len(fetch_failures),
        }
        factions.append(
            {
                "outputSlug": output_slug,
                "manifestSource": manifest_source,
                "counts": counts,
                "added": comparison["added"],
                "removed": comparison["removed"],
                "changed": changed,
                "unchanged": unchanged,
                "missingLocalExport": missing_local_export,
                "fetchFailures": fetch_failures,
            }
        )

    totals = {
        key: sum(faction["counts"][key] for faction in factions)
        for key in (
            "added",
            "removed",
            "changed",
            "unchanged",
            "missingLocalExport",
            "fetchFailures",
        )
    }
    has_updates = any(
        totals[key] > 0
        for key in ("added", "removed", "changed", "missingLocalExport", "fetchFailures")
    )
    return {
        "generatedAt": utc_now(),
        "exportSchemaVersion": EXPORT_SCHEMA_VERSION,
        "parserVersion": PARSER_VERSION,
        "contentCompared": content,
        "fetchBackend": fetch_backend,
        "totals": totals,
        "hasUpdates": has_updates,
        "factions": factions,
    }


def write_report(report: dict[str, object], report_path: Path) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def print_summary(report: dict[str, object], report_path: Path) -> None:
    totals = report["totals"]
    print("Wahapedia update check")
    print(f"Report: {report_path}")
    print(
        "Totals: "
        f"added={totals['added']} removed={totals['removed']} "
        f"changed={totals['changed']} unchanged={totals['unchanged']} "
        f"missingLocalExport={totals['missingLocalExport']} "
        f"fetchFailures={totals['fetchFailures']}"
    )
    for faction in report["factions"]:
        counts = faction["counts"]
        print(
            f"- {faction['outputSlug']}: "
            f"added={counts['added']} removed={counts['removed']} "
            f"changed={counts['changed']} unchanged={counts['unchanged']} "
            f"missingLocalExport={counts['missingLocalExport']} "
            f"fetchFailures={counts['fetchFailures']}"
        )


def main() -> int:
    args = parse_args()
    report_path = Path(args.report_path)
    try:
        source_dir = Path(args.source_dir)
        output_slugs = discover_output_slugs(source_dir, args.output_slug)
        if not output_slugs:
            raise ValueError(f"No local source manifests found in {source_dir}")
        live_manifests = manifests_from_sitemap(fetch_sitemap_xml(args.sitemap_url))
        report = build_report(
            output_slugs=output_slugs,
            source_dir=source_dir,
            json_root=Path(args.json_root),
            live_manifests=live_manifests,
            content=args.content,
            fetch_backend=args.fetch_backend,
        )
        write_report(report, report_path)
        print_summary(report, report_path)
        return 1 if report["hasUpdates"] else 0
    except Exception as error:
        print(f"Wahapedia update check failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
