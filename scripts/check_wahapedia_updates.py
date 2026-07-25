import argparse
import concurrent.futures
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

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
REPORT_SCHEMA_VERSION = 2
FILTERED_OUTPUT_SLUGS = {
    "blood-angels",
    "dark-angels",
    "officio-assassinorum",
    "space-marines",
    "space-wolves",
    "ultramarines",
}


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
        help="Faction output slug to check. Repeat as needed. Defaults to every out/json bundle.",
    )
    parser.add_argument(
        "--fetch-backend",
        choices=("auto", "requests", "browser"),
        default="auto",
        help="Fetch backend for live datasheet content.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=8,
        help="Concurrent live datasheet requests. Browser mode always uses one worker.",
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


def discover_output_slugs(
    source_dir: Path,
    requested_slugs: list[str],
    json_root: Path | None = None,
) -> list[str]:
    cleaned = sorted({slug.strip() for slug in requested_slugs if slug.strip()})
    if cleaned:
        return cleaned

    if json_root is not None and json_root.exists():
        bundle_slugs = sorted(
            path.name
            for path in json_root.iterdir()
            if path.is_dir() and (path / "index.json").exists()
        )
        if bundle_slugs:
            return bundle_slugs

    return sorted(
        path.name[: -len("-links.json")]
        for path in source_dir.glob("*-links.json")
        if path.name.endswith("-links.json")
    )


def manifest_items_from_bundle(bundle_path: Path) -> list[dict[str, str]]:
    cards = json.loads(bundle_path.read_text(encoding="utf-8"))
    if not isinstance(cards, list):
        raise ValueError(f"Bundle must be a JSON list: {bundle_path}")

    items: list[dict[str, str]] = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        source = card.get("source", {})
        source = source if isinstance(source, dict) else {}
        url = normalize_source_url(str(source.get("normalizedUrl") or source.get("url") or ""))
        if url:
            items.append({"name": str(card.get("name") or ""), "href": url})
    return sorted(items, key=lambda item: item["href"])


def load_local_manifest(
    output_slug: str,
    source_dir: Path,
    json_root: Path,
) -> tuple[list[dict[str, str]], str]:
    manifest_path = source_dir / f"{output_slug}-links.json"
    if manifest_path.exists():
        return load_manifest(manifest_path), "source-manifest"

    bundle_path = json_root / output_slug / "index.json"
    if not bundle_path.exists():
        raise FileNotFoundError(
            f"Neither source manifest nor export bundle exists for {output_slug}"
        )
    items = manifest_items_from_bundle(bundle_path)
    if not items:
        raise ValueError(f"No source URLs found in bundle: {bundle_path}")
    return items, "export-bundle"


def load_export_records(json_root: Path) -> dict[tuple[str, str], dict[str, object]]:
    manifest_path = json_root / "export-manifest.json"
    records: list[dict[str, object]] = []
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        raw_records = manifest.get("records", []) if isinstance(manifest, dict) else []
        records = [record for record in raw_records if isinstance(record, dict)]
    else:
        for faction_dir in sorted(path for path in json_root.iterdir() if path.is_dir()):
            for path in sorted(faction_dir.glob("*.json")):
                if path.name == "index.json":
                    continue
                payload = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    continue
                payload.setdefault("source", {}).setdefault("output_slug", faction_dir.name)
                records.append(export_manifest_record(payload))

    result = {}
    for record in records:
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
            {
                "status": "added",
                "outputSlug": output_slug,
                "datasheetSlug": slug_from_url(url),
                "url": url,
            }
            for url in sorted(live_urls - local_urls)
        ],
        "removed": [
            {
                "status": "removed",
                "outputSlug": output_slug,
                "datasheetSlug": slug_from_url(url),
                "url": url,
                "action": "keep-and-flag",
            }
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


def source_faction_slugs(items: list[dict[str, str]]) -> set[str]:
    slugs: set[str] = set()
    for url in normalized_urls(items):
        parts = [part for part in urlsplit(url).path.split("/") if part]
        if "factions" not in parts:
            continue
        index = parts.index("factions")
        if index + 1 < len(parts):
            slugs.add(parts[index + 1])
    return slugs


def parent_manifest_for_subset(
    local_items: list[dict[str, str]],
    live_manifests: dict[str, list[dict[str, str]]],
) -> tuple[str, list[dict[str, str]]] | None:
    source_slugs = source_faction_slugs(local_items)
    if len(source_slugs) != 1:
        return None
    parent_slug = next(iter(source_slugs))
    parent_items = live_manifests.get(parent_slug)
    if parent_items is None:
        return None
    return parent_slug, parent_items


def subset_candidate_additions(
    output_slug: str,
    local_items: list[dict[str, str]],
    live_manifests: dict[str, list[dict[str, str]]],
) -> list[dict[str, str]]:
    parent_manifest = parent_manifest_for_subset(local_items, live_manifests)
    if parent_manifest is None:
        return []
    parent_slug, parent_items = parent_manifest
    candidate_urls = normalized_urls(parent_items) - normalized_urls(local_items)
    return [
        {
            "status": "subset-candidate",
            "outputSlug": output_slug,
            "parentOutputSlug": parent_slug,
            "datasheetSlug": slug_from_url(url),
            "url": url,
            "action": "regenerate-filtered-manifest",
        }
        for url in sorted(candidate_urls)
    ]


def _fetch_live_record(
    url: str,
    fetch_backend: str,
    live_cache: dict[str, tuple[dict[str, object] | None, str | None]],
) -> tuple[dict[str, object] | None, str | None]:
    normalized_url = normalize_source_url(url)
    if normalized_url not in live_cache:
        try:
            live_payload = parse_datasheet(normalized_url, fetch_backend=fetch_backend)
            live_cache[normalized_url] = (export_manifest_record(live_payload), None)
        except Exception as error:
            live_cache[normalized_url] = (None, str(error))
    return live_cache[normalized_url]


def prefetch_live_records(
    urls: set[str],
    fetch_backend: str,
    workers: int,
) -> dict[str, tuple[dict[str, object] | None, str | None]]:
    normalized_urls_to_fetch = sorted(
        {normalize_source_url(url) for url in urls if normalize_source_url(url)}
    )
    cache: dict[str, tuple[dict[str, object] | None, str | None]] = {}
    if not normalized_urls_to_fetch:
        return cache

    effective_workers = 1 if fetch_backend == "browser" else max(1, workers)
    progress_every = max(1, min(25, len(normalized_urls_to_fetch) // 20 or 1))

    def fetch_one(url: str) -> tuple[str, dict[str, object] | None, str | None]:
        try:
            payload = parse_datasheet(url, fetch_backend=fetch_backend)
            return url, export_manifest_record(payload), None
        except Exception as error:
            return url, None, str(error)

    with concurrent.futures.ThreadPoolExecutor(max_workers=effective_workers) as executor:
        futures = {
            executor.submit(fetch_one, url): url
            for url in normalized_urls_to_fetch
        }
        for index, future in enumerate(concurrent.futures.as_completed(futures), start=1):
            url, record, error = future.result()
            cache[url] = (record, error)
            if (
                index == 1
                or index == len(normalized_urls_to_fetch)
                or index % progress_every == 0
                or error
            ):
                status = "failed" if error else "ok"
                print(
                    f"[audit {index}/{len(normalized_urls_to_fetch)}] {status} {slug_from_url(url)}",
                    flush=True,
                )
    return cache


def compare_live_content(
    output_slug: str,
    common_items: list[dict[str, str]],
    export_records: dict[tuple[str, str], dict[str, object]],
    fetch_backend: str,
    live_cache: dict[str, tuple[dict[str, object] | None, str | None]] | None = None,
) -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    changed = []
    unchanged = []
    missing_local_export = []
    fetch_failures = []
    cache = live_cache if live_cache is not None else {}

    for item in common_items:
        datasheet_slug = str(item["datasheetSlug"])
        url = normalize_source_url(str(item["url"]))
        local_record = export_records.get((output_slug, datasheet_slug))
        if local_record is None:
            missing_local_export.append(
                {
                    "status": "missing-local-export",
                    "outputSlug": output_slug,
                    "datasheetSlug": datasheet_slug,
                    "url": url,
                }
            )
            continue

        live_record, error = _fetch_live_record(url, fetch_backend, cache)
        if error or live_record is None:
            fetch_failures.append(
                {
                    "status": "fetch-failure",
                    "outputSlug": output_slug,
                    "datasheetSlug": datasheet_slug,
                    "url": url,
                    "error": error or "Live record was not produced",
                }
            )
            continue

        local_hash = str(local_record.get("sharedCoreHash") or "")
        live_hash = str(live_record.get("sharedCoreHash") or "")
        record = {
            "status": "changed" if live_hash != local_hash else "unchanged",
            "outputSlug": output_slug,
            "datasheetSlug": datasheet_slug,
            "canonicalSourceId": str(
                local_record.get("canonicalSourceId")
                or live_record.get("canonicalSourceId")
                or ""
            ),
            "url": url,
            "localSharedCoreHash": local_hash,
            "liveSharedCoreHash": live_hash,
            "liveSourceContentHash": str(live_record.get("sourceContentHash") or ""),
        }
        if live_hash != local_hash:
            changed.append(record)
        else:
            unchanged.append(record)

    return changed, unchanged, missing_local_export, fetch_failures


def enrich_added_records(
    records: list[dict[str, object]],
    fetch_backend: str,
    live_cache: dict[str, tuple[dict[str, object] | None, str | None]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    added: list[dict[str, object]] = []
    failures: list[dict[str, object]] = []
    for record in records:
        live_record, error = _fetch_live_record(str(record["url"]), fetch_backend, live_cache)
        if error or live_record is None:
            failures.append(
                {
                    **record,
                    "status": "fetch-failure",
                    "error": error or "Live record was not produced",
                }
            )
            continue
        added.append(
            {
                **record,
                "canonicalSourceId": str(live_record.get("canonicalSourceId") or ""),
                "liveSharedCoreHash": str(live_record.get("sharedCoreHash") or ""),
                "liveSourceContentHash": str(live_record.get("sourceContentHash") or ""),
            }
        )
    return added, failures


def _report_id(report: dict[str, object]) -> str:
    encoded = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:20]


def build_report(
    *,
    output_slugs: list[str],
    source_dir: Path,
    json_root: Path,
    live_manifests: dict[str, list[dict[str, str]]],
    content: bool,
    fetch_backend: str,
    workers: int = 1,
) -> dict[str, object]:
    export_records = load_export_records(json_root) if content else {}
    faction_contexts: list[dict[str, object]] = []
    urls_to_fetch: set[str] = set()
    factions = []

    for output_slug in output_slugs:
        local_items, local_inventory_source = load_local_manifest(
            output_slug,
            source_dir,
            json_root,
        )
        live_items = live_manifests.get(output_slug)
        candidate_additions: list[dict[str, str]] = []
        if live_items is None or output_slug in FILTERED_OUTPUT_SLUGS:
            parent_manifest = parent_manifest_for_subset(local_items, live_manifests)
            if parent_manifest is None:
                manifest_source = "filtered-subset-local-baseline"
                comparison = compare_manifest_urls(
                    output_slug,
                    local_items,
                    local_items,
                )
            else:
                parent_slug, parent_items = parent_manifest
                manifest_source = "filtered-subset-parent-sitemap"
                comparison = compare_manifest_urls(
                    output_slug,
                    local_items,
                    parent_items,
                )
                candidate_additions = [
                    {
                        **record,
                        "status": "subset-candidate",
                        "parentOutputSlug": parent_slug,
                        "action": "regenerate-filtered-manifest",
                    }
                    for record in comparison["added"]
                ]
                comparison["added"] = []
        else:
            manifest_source = "sitemap"
            comparison = compare_manifest_urls(output_slug, local_items, live_items)
        faction_contexts.append(
            {
                "outputSlug": output_slug,
                "localInventorySource": local_inventory_source,
                "manifestSource": manifest_source,
                "candidateAdditions": candidate_additions,
                "comparison": comparison,
            }
        )
        if content:
            urls_to_fetch.update(
                str(item["url"])
                for item in comparison["common"]
                if (
                    output_slug,
                    str(item["datasheetSlug"]),
                )
                in export_records
            )
            urls_to_fetch.update(str(item["url"]) for item in comparison["added"])

    live_cache = (
        prefetch_live_records(urls_to_fetch, fetch_backend, workers)
        if content
        else {}
    )

    for context in faction_contexts:
        output_slug = str(context["outputSlug"])
        local_inventory_source = str(context["localInventorySource"])
        manifest_source = str(context["manifestSource"])
        candidate_additions = list(context["candidateAdditions"])
        comparison = context["comparison"]
        changed: list[dict[str, object]] = []
        unchanged: list[dict[str, object]] = []
        missing_local_export: list[dict[str, object]] = []
        fetch_failures: list[dict[str, object]] = []
        added: list[dict[str, object]] = list(comparison["added"])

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
                live_cache,
            )
            added, added_failures = enrich_added_records(
                list(comparison["added"]),
                fetch_backend,
                live_cache,
            )
            fetch_failures.extend(added_failures)

        counts = {
            "added": len(added),
            "removed": len(comparison["removed"]),
            "changed": len(changed),
            "unchanged": len(unchanged),
            "missingLocalExport": len(missing_local_export),
            "fetchFailures": len(fetch_failures),
            "candidateAdditions": len(candidate_additions),
        }
        factions.append(
            {
                "outputSlug": output_slug,
                "localInventorySource": local_inventory_source,
                "manifestSource": manifest_source,
                "membershipDiscovery": (
                    "canonical-sitemap"
                    if manifest_source == "sitemap"
                    else (
                        "parent-sitemap-removals-with-filtered-additions"
                        if manifest_source == "filtered-subset-parent-sitemap"
                        else "content-only-filtered-subset"
                    )
                ),
                "counts": counts,
                "added": added,
                "removed": comparison["removed"],
                "changed": changed,
                "unchanged": unchanged,
                "missingLocalExport": missing_local_export,
                "fetchFailures": fetch_failures,
                "candidateAdditions": candidate_additions,
            }
        )

    total_keys = (
        "added",
        "removed",
        "changed",
        "unchanged",
        "missingLocalExport",
        "fetchFailures",
        "candidateAdditions",
    )
    totals = {
        key: sum(int(faction["counts"][key]) for faction in factions)
        for key in total_keys
    }
    refreshable_records = [
        record
        for faction in factions
        for key in ("added", "changed")
        for record in faction[key]
    ]
    generated_at = utc_now()
    has_refreshable_updates = bool(refreshable_records)
    has_warnings = any(
        totals[key] > 0 for key in ("removed", "missingLocalExport", "fetchFailures")
    )
    report: dict[str, object] = {
        "reportSchemaVersion": REPORT_SCHEMA_VERSION,
        "generatedAt": generated_at,
        "exportSchemaVersion": EXPORT_SCHEMA_VERSION,
        "parserVersion": PARSER_VERSION,
        "contentCompared": content,
        "fetchBackend": fetch_backend,
        "inventory": {
            "sourceOfTruth": "out/json/*/index.json",
            "outputSlugs": output_slugs,
            "outputSlugCount": len(output_slugs),
            "uniqueLiveUrlCount": len(live_cache),
            "workers": 1 if fetch_backend == "browser" else max(1, workers),
        },
        "totals": totals,
        "hasRefreshableUpdates": has_refreshable_updates,
        "hasWarnings": has_warnings,
        # Backward-compatible broad drift flag. Use hasRefreshableUpdates for apply/exit behavior.
        "hasUpdates": has_refreshable_updates or has_warnings,
        "refreshableRecords": refreshable_records,
        "factions": factions,
    }
    report["reportId"] = _report_id(report)
    return report


def write_report(report: dict[str, object], report_path: Path) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def print_summary(report: dict[str, object], report_path: Path) -> None:
    totals = report["totals"]
    print("Wahapedia update check")
    print(f"Report: {report_path}")
    print(f"Report ID: {report.get('reportId', 'legacy')}")
    print(
        "Totals: "
        f"added={totals['added']} removed={totals['removed']} "
        f"changed={totals['changed']} unchanged={totals['unchanged']} "
        f"missingLocalExport={totals['missingLocalExport']} "
        f"fetchFailures={totals['fetchFailures']} "
        f"candidateAdditions={totals['candidateAdditions']}"
    )
    for faction in report["factions"]:
        counts = faction["counts"]
        print(
            f"- {faction['outputSlug']}: "
            f"added={counts['added']} removed={counts['removed']} "
            f"changed={counts['changed']} unchanged={counts['unchanged']} "
            f"missingLocalExport={counts['missingLocalExport']} "
            f"fetchFailures={counts['fetchFailures']} "
            f"candidateAdditions={counts['candidateAdditions']}"
        )


def report_exit_code(report: dict[str, object]) -> int:
    totals = report.get("totals", {})
    if int(totals.get("fetchFailures", 0)) or int(
        totals.get("missingLocalExport", 0)
    ):
        return 2
    return 1 if report.get("hasRefreshableUpdates") else 0


def main() -> int:
    args = parse_args()
    report_path = Path(args.report_path)
    try:
        source_dir = Path(args.source_dir)
        json_root = Path(args.json_root)
        output_slugs = discover_output_slugs(
            source_dir,
            args.output_slug,
            json_root=json_root,
        )
        if not output_slugs:
            raise ValueError(f"No local export bundles found in {json_root}")
        live_manifests = manifests_from_sitemap(fetch_sitemap_xml(args.sitemap_url))
        report = build_report(
            output_slugs=output_slugs,
            source_dir=source_dir,
            json_root=json_root,
            live_manifests=live_manifests,
            content=args.content,
            fetch_backend=args.fetch_backend,
            workers=max(1, int(getattr(args, "workers", 1))),
        )
        write_report(report, report_path)
        print_summary(report, report_path)
        return report_exit_code(report)
    except Exception as error:
        print(f"Wahapedia update check failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
