import argparse
import concurrent.futures
import json
import os
import shutil
import sys
import time
from pathlib import Path

from PIL import Image

try:
    import check_wahapedia_editions as edition_checker
    import check_wahapedia_updates as update_checker
    from build_builder_catalog import (
        build_all,
        publish_docs_data,
        publish_source_cards,
    )
    from build_sitemap_manifests import fetch_sitemap_xml, manifests_from_sitemap
    from capture_wahapedia_dom_screenshots import (
        crop_datasheet_screenshot,
        fetch_jina_screenshot,
    )
    from datasheet_schema import (
        EXPORT_SCHEMA_VERSION,
        PARSER_VERSION,
        canonical_source_id,
        export_manifest_record,
        normalize_source_url,
        text_content_hash,
        wahapedia_datasheet_url_parts,
    )
    from export_datasheet_json import (
        load_existing_faction_bundle,
        parse_datasheet,
        sync_duplicate_canonical_exports,
        write_export_manifest,
    )
    from validate_datasheet_exports import validate_local_exports, validate_payload
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import check_wahapedia_editions as edition_checker
    import check_wahapedia_updates as update_checker
    from build_builder_catalog import (
        build_all,
        publish_docs_data,
        publish_source_cards,
    )
    from build_sitemap_manifests import fetch_sitemap_xml, manifests_from_sitemap
    from capture_wahapedia_dom_screenshots import (
        crop_datasheet_screenshot,
        fetch_jina_screenshot,
    )
    from datasheet_schema import (
        EXPORT_SCHEMA_VERSION,
        PARSER_VERSION,
        canonical_source_id,
        export_manifest_record,
        normalize_source_url,
        text_content_hash,
        wahapedia_datasheet_url_parts,
    )
    from export_datasheet_json import (
        load_existing_faction_bundle,
        parse_datasheet,
        sync_duplicate_canonical_exports,
        write_export_manifest,
    )
    from validate_datasheet_exports import validate_local_exports, validate_payload


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT_PATH = "out/validation/wahapedia-update-report.json"
REGRESSION_KEYS = (
    "missingStatsCount",
    "manualSelectionCount",
    "manualWargearCount",
    "renderIssueCount",
)


class RefreshError(RuntimeError):
    pass


def add_common_paths(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source-dir", default="out/source")
    parser.add_argument("--json-root", default="out/json")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Review-gated Wahapedia datacard audit and refresh."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_parser = subparsers.add_parser(
        "check",
        help="Audit local datacards against live Wahapedia and write a report.",
    )
    add_common_paths(check_parser)
    check_parser.add_argument("--report-path", default=DEFAULT_REPORT_PATH)
    check_parser.add_argument("--output-slug", action="append", default=[])
    check_parser.add_argument(
        "--fetch-backend",
        choices=("auto", "requests", "browser"),
        default="auto",
    )
    check_parser.add_argument(
        "--workers",
        type=int,
        default=8,
        help="Concurrent live datasheet requests.",
    )
    check_parser.add_argument(
        "--sitemap-url",
        default=update_checker.DEFAULT_SITEMAP_URL,
    )

    edition_parser = subparsers.add_parser(
        "check-edition",
        help="Audit a partial target-edition overlay against the local baseline.",
    )
    edition_parser.add_argument("--json-root", default="out/json")
    edition_parser.add_argument(
        "--baseline-edition",
        choices=sorted(edition_checker.SUPPORTED_WAHAPEDIA_EDITIONS),
        default=edition_checker.DEFAULT_BASELINE_EDITION,
    )
    edition_parser.add_argument(
        "--target-edition",
        choices=sorted(edition_checker.SUPPORTED_WAHAPEDIA_EDITIONS),
        default=edition_checker.DEFAULT_TARGET_EDITION,
    )
    edition_parser.add_argument(
        "--target-sitemap-url",
        help="Override the target edition's derived sitemap URL.",
    )
    edition_parser.add_argument(
        "--report-path",
        default=edition_checker.DEFAULT_REPORT_PATH,
    )
    edition_parser.add_argument(
        "--fetch-backend",
        choices=("auto", "requests", "browser"),
        default="auto",
    )
    edition_parser.add_argument(
        "--workers",
        type=int,
        default=8,
        help="Concurrent target datasheet requests. Browser mode always uses one.",
    )

    apply_edition_parser = subparsers.add_parser(
        "apply-edition",
        help=(
            "Pull reviewed target-edition JSON and PNG assets into an isolated "
            "edition overlay."
        ),
    )
    apply_edition_parser.add_argument(
        "--report-path",
        default=edition_checker.DEFAULT_REPORT_PATH,
    )
    apply_edition_parser.add_argument("--json-root", default="out/json")
    apply_edition_parser.add_argument("--source-cards-root", default="out/factions")
    apply_edition_parser.add_argument(
        "--edition-root",
        default="out/editions/wh40k11ed",
        help="Destination for the complete target-edition overlay.",
    )
    apply_edition_parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Exclude output-slug:datasheet-slug from this application. Repeat as needed.",
    )
    apply_edition_parser.add_argument(
        "--fetch-backend",
        choices=("auto", "requests", "browser"),
        default="auto",
    )
    apply_edition_parser.add_argument(
        "--screenshot-backend",
        choices=("browser", "jina"),
        default="browser",
    )
    apply_edition_parser.add_argument("--screenshot-delay", type=float)
    apply_edition_parser.add_argument("--screenshot-timeout", type=int, default=90)
    apply_edition_parser.add_argument("--screenshot-attempts", type=int, default=3)
    apply_edition_parser.add_argument(
        "--staging-root",
        default="out/refresh-staging",
        help="Root for staged assets and retained failure diagnostics.",
    )

    pull_edition_parser = subparsers.add_parser(
        "pull-edition",
        help="Pull every native datasheet published on a Wahapedia edition route.",
    )
    pull_edition_parser.add_argument(
        "--target-edition",
        choices=sorted(edition_checker.SUPPORTED_WAHAPEDIA_EDITIONS),
        default=edition_checker.DEFAULT_TARGET_EDITION,
    )
    pull_edition_parser.add_argument(
        "--scope",
        choices=("all",),
        default="all",
        help="Pull every faction represented by the target sitemap.",
    )
    pull_edition_parser.add_argument(
        "--sitemap-url",
        help="Override the target edition's derived sitemap URL.",
    )
    pull_edition_parser.add_argument(
        "--output-root",
        default="out/editions/wh40k11ed/native",
    )
    pull_edition_parser.add_argument("--baseline-json-root", default="out/json")
    pull_edition_parser.add_argument(
        "--fetch-backend",
        choices=("auto", "requests", "browser"),
        default="auto",
    )
    pull_edition_parser.add_argument("--workers", type=int, default=8)
    pull_edition_parser.add_argument(
        "--screenshot-backend",
        choices=("browser", "jina"),
        default="browser",
    )
    pull_edition_parser.add_argument("--screenshot-delay", type=float)
    pull_edition_parser.add_argument("--screenshot-timeout", type=int, default=90)
    pull_edition_parser.add_argument("--screenshot-attempts", type=int, default=3)
    pull_edition_parser.add_argument(
        "--resume",
        action="store_true",
        help="Reuse validated JSON and PNG checkpoints from an interrupted pull.",
    )
    pull_edition_parser.add_argument(
        "--staging-root",
        default="out/refresh-staging",
    )

    apply_parser = subparsers.add_parser(
        "apply",
        help="Apply every reviewed added/changed record from a saved report.",
    )
    add_common_paths(apply_parser)
    apply_parser.add_argument("--report-path", default=DEFAULT_REPORT_PATH)
    apply_parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Exclude output-slug:datasheet-slug from this application. Repeat as needed.",
    )
    apply_parser.add_argument(
        "--fetch-backend",
        choices=("auto", "requests", "browser"),
        default="auto",
    )
    apply_parser.add_argument("--source-cards-root", default="out/factions")
    apply_parser.add_argument("--builder-root", default="out/builder")
    apply_parser.add_argument("--docs-data-root", default="docs/builder/data")
    apply_parser.add_argument("--faction-rules-root", default="out/faction_rules")
    apply_parser.add_argument(
        "--screenshot-backend",
        choices=("browser", "jina"),
        default="browser",
        help="Capture the selected card DOM directly, or use the rate-limited Jina fallback.",
    )
    apply_parser.add_argument(
        "--screenshot-delay",
        type=float,
        help="Delay between screenshots. Defaults to 0 for browser and 90 seconds for Jina.",
    )
    apply_parser.add_argument("--screenshot-timeout", type=int, default=90)
    apply_parser.add_argument("--screenshot-attempts", type=int, default=3)
    apply_parser.add_argument(
        "--staging-root",
        default="out/refresh-staging",
        help="Root for staged assets and retained failure diagnostics.",
    )
    return parser.parse_args()


def resolve_repo_path(value: str | Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def load_report(path: Path) -> dict[str, object]:
    if not path.exists():
        raise RefreshError(f"Update report not found: {path}")
    report = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(report, dict):
        raise RefreshError(f"Update report must be a JSON object: {path}")
    return report


def validate_report_compatibility(report: dict[str, object]) -> None:
    if report.get("reportKind") == "wahapedia-edition-discovery":
        raise RefreshError(
            "Cross-edition discovery reports are audit-only and cannot be applied."
        )
    if report.get("reportSchemaVersion") != update_checker.REPORT_SCHEMA_VERSION:
        raise RefreshError(
            "Unsupported update report schema: "
            f"expected {update_checker.REPORT_SCHEMA_VERSION}, "
            f"got {report.get('reportSchemaVersion')}"
        )
    if report.get("exportSchemaVersion") != EXPORT_SCHEMA_VERSION:
        raise RefreshError("The report export schema no longer matches this checkout.")
    if report.get("parserVersion") != PARSER_VERSION:
        raise RefreshError("The report parser version no longer matches this checkout.")
    if not report.get("contentCompared"):
        raise RefreshError("Manifest-only reports cannot be applied.")
    totals = report.get("totals", {})
    totals = totals if isinstance(totals, dict) else {}
    if int(totals.get("fetchFailures", 0)) > 0:
        raise RefreshError("The report contains live fetch failures; run a clean check first.")
    if int(totals.get("missingLocalExport", 0)) > 0:
        raise RefreshError("The report contains missing local exports; repair them before applying.")
    if not str(report.get("reportId") or "").strip():
        raise RefreshError("The update report has no report ID.")


def validate_edition_report_compatibility(report: dict[str, object]) -> None:
    if report.get("reportKind") != "wahapedia-edition-discovery":
        raise RefreshError("apply-edition requires a cross-edition discovery report.")
    if report.get("reportSchemaVersion") != edition_checker.REPORT_SCHEMA_VERSION:
        raise RefreshError(
            "Unsupported edition report schema: "
            f"expected {edition_checker.REPORT_SCHEMA_VERSION}, "
            f"got {report.get('reportSchemaVersion')}"
        )
    if report.get("exportSchemaVersion") != EXPORT_SCHEMA_VERSION:
        raise RefreshError("The edition report export schema no longer matches this checkout.")
    if report.get("parserVersion") != PARSER_VERSION:
        raise RefreshError("The edition report parser version no longer matches this checkout.")
    totals = report.get("totals", {})
    totals = totals if isinstance(totals, dict) else {}
    if int(totals.get("fetchFailures", 0)) > 0:
        raise RefreshError("The edition report contains target fetch failures.")
    if int(totals.get("missingBaselineExports", 0)) > 0:
        raise RefreshError("The edition report contains missing baseline exports.")
    if int(totals.get("unkeyedInventoryFailures", 0)) > 0:
        raise RefreshError("The edition report contains unkeyed baseline exports.")
    if not str(report.get("reportId") or "").strip():
        raise RefreshError("The edition report has no report ID.")


def parse_exclusions(values: list[str]) -> set[tuple[str, str]]:
    exclusions: set[tuple[str, str]] = set()
    for value in values:
        output_slug, separator, datasheet_slug = value.strip().partition(":")
        if not separator or not output_slug or not datasheet_slug:
            raise RefreshError(
                f"Invalid exclusion {value!r}; expected output-slug:datasheet-slug"
            )
        exclusions.add((output_slug, datasheet_slug))
    return exclusions


def selected_refresh_records(
    report: dict[str, object],
    exclusions: set[tuple[str, str]],
) -> list[dict[str, object]]:
    records = report.get("refreshableRecords", [])
    if not isinstance(records, list):
        raise RefreshError("Report refreshableRecords must be a list.")
    selected = []
    seen: set[tuple[str, str]] = set()
    for record in records:
        if not isinstance(record, dict) or record.get("status") not in {"added", "changed"}:
            continue
        output_slug = str(record.get("outputSlug") or "").strip()
        datasheet_slug = str(record.get("datasheetSlug") or "").strip()
        key = (output_slug, datasheet_slug)
        if not all(key):
            raise RefreshError(f"Refresh record is missing its output/card identity: {record}")
        if key in exclusions or key in seen:
            continue
        selected.append(record)
        seen.add(key)
    return sorted(
        selected,
        key=lambda record: (
            str(record["outputSlug"]),
            str(record["datasheetSlug"]),
        ),
    )


def selected_edition_records(
    report: dict[str, object],
    exclusions: set[tuple[str, str]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    records = report.get("records", [])
    if not isinstance(records, list):
        raise RefreshError("Edition report records must be a list.")

    direct: list[dict[str, object]] = []
    candidates: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for source_record in records:
        if not isinstance(source_record, dict):
            continue
        status = str(source_record.get("status") or "")
        if status not in {"target-changed", "edition-added", "subset-candidate"}:
            continue
        datasheet_slug = str(source_record.get("datasheetSlug") or "").strip()
        target_url = str(source_record.get("targetUrl") or "").strip()
        source_faction = str(source_record.get("sourceFactionSlug") or "").strip()
        if not datasheet_slug or not target_url or not source_faction:
            raise RefreshError(f"Edition record is missing its target identity: {source_record}")

        if status == "subset-candidate":
            candidates.append(
                {
                    **source_record,
                    "outputSlug": f"candidates/{source_faction}",
                    "url": target_url,
                    "canonicalSourceId": source_record.get("targetCanonicalSourceId", ""),
                    "liveSharedCoreHash": source_record.get("targetSharedCoreHash", ""),
                }
            )
            continue

        outputs = source_record.get("applicableOutputSlugs", [])
        if not isinstance(outputs, list) or not outputs:
            raise RefreshError(
                f"Edition record has no applicable output catalog: {source_record}"
            )
        for output_slug_value in outputs:
            output_slug = str(output_slug_value).strip()
            key = (output_slug, datasheet_slug)
            if not output_slug or key in exclusions or key in seen:
                continue
            direct.append(
                {
                    **source_record,
                    "outputSlug": output_slug,
                    "url": target_url,
                    "canonicalSourceId": source_record.get("targetCanonicalSourceId", ""),
                    "liveSharedCoreHash": source_record.get("targetSharedCoreHash", ""),
                }
            )
            seen.add(key)

    sort_key = lambda record: (
        str(record["outputSlug"]),
        str(record["datasheetSlug"]),
    )
    return sorted(direct, key=sort_key), sorted(candidates, key=sort_key)


def validate_edition_local_report_state(
    report: dict[str, object],
    json_root: Path,
) -> None:
    baseline = report.get("baseline", {})
    baseline = baseline if isinstance(baseline, dict) else {}
    baseline_edition = str(baseline.get("edition") or "")
    inventory = edition_checker.load_baseline_inventory(json_root, baseline_edition)
    expected_hash = str(baseline.get("inventoryHash") or "")
    if not expected_hash or inventory.get("inventoryHash") != expected_hash:
        raise RefreshError(
            "Stale edition report: the baseline inventory changed after the audit."
        )


def validate_staged_edition_payload(
    payload: dict[str, object],
    record: dict[str, object],
) -> None:
    edition_checker.validate_target_payload(str(record["url"]), payload)
    source = payload.get("source", {})
    source = source if isinstance(source, dict) else {}
    normalized_url = normalize_source_url(
        str(source.get("normalizedUrl") or source.get("url") or "")
    )
    expected_url = normalize_source_url(str(record["url"]))
    if normalized_url != expected_url:
        raise RefreshError(
            f"Target URL changed for {record['outputSlug']}:{record['datasheetSlug']}."
        )
    actual_source_id = str(
        source.get("canonicalSourceId") or canonical_source_id(normalized_url)
    )
    expected_source_id = str(record.get("targetCanonicalSourceId") or "")
    if expected_source_id and actual_source_id != expected_source_id:
        raise RefreshError(
            f"Target source identity changed for "
            f"{record['outputSlug']}:{record['datasheetSlug']}."
        )
    actual_hash = str(export_manifest_record(payload).get("sharedCoreHash") or "")
    expected_hash = str(record.get("targetSharedCoreHash") or "")
    if not expected_hash or actual_hash != expected_hash:
        raise RefreshError(
            f"Target shared content changed after review for "
            f"{record['outputSlug']}:{record['datasheetSlug']}."
        )
    actual_comparison_hash = edition_checker.edition_comparison_hash(payload)
    expected_comparison_hash = str(record.get("targetEditionComparisonHash") or "")
    if not expected_comparison_hash or actual_comparison_hash != expected_comparison_hash:
        raise RefreshError(
            f"Target edition content changed after review for "
            f"{record['outputSlug']}:{record['datasheetSlug']}."
        )


def fetch_and_stage_edition_payloads(
    records: list[dict[str, object]],
    stage_json_root: Path,
    stage_candidates_root: Path,
    fetch_backend: str,
) -> dict[str, dict[str, object]]:
    live_payloads: dict[str, dict[str, object]] = {}
    for record in records:
        url = normalize_source_url(str(record["url"]))
        if url not in live_payloads:
            live_payloads[url] = parse_datasheet(url, fetch_backend=fetch_backend)
        payload = json.loads(json.dumps(live_payloads[url]))
        validate_staged_edition_payload(payload, record)
        output_slug = str(record["outputSlug"])
        is_candidate = output_slug.startswith("candidates/")
        if is_candidate:
            relative_output = output_slug.removeprefix("candidates/")
            destination = (
                stage_candidates_root
                / relative_output
                / f"{record['datasheetSlug']}.json"
            )
            payload.setdefault("source", {})["output_slug"] = relative_output
        else:
            destination = (
                stage_json_root / output_slug / f"{record['datasheetSlug']}.json"
            )
            payload.setdefault("source", {})["output_slug"] = output_slug
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return live_payloads


def validate_local_report_state(
    records: list[dict[str, object]],
    json_root: Path,
) -> None:
    current_records = update_checker.load_export_records(json_root)
    for record in records:
        output_slug = str(record["outputSlug"])
        datasheet_slug = str(record["datasheetSlug"])
        current = current_records.get((output_slug, datasheet_slug))
        if record["status"] == "added":
            if current is not None:
                raise RefreshError(
                    f"Stale report: {output_slug}:{datasheet_slug} now exists locally."
                )
            continue
        if current is None:
            raise RefreshError(
                f"Stale report: {output_slug}:{datasheet_slug} no longer exists locally."
            )
        expected_hash = str(record.get("localSharedCoreHash") or "")
        current_hash = str(current.get("sharedCoreHash") or "")
        if expected_hash != current_hash:
            raise RefreshError(
                f"Stale report: local hash changed for {output_slug}:{datasheet_slug}."
            )


def validate_staged_payload(
    payload: dict[str, object],
    record: dict[str, object],
) -> None:
    source = payload.get("source", {})
    source = source if isinstance(source, dict) else {}
    normalized_url = normalize_source_url(str(source.get("normalizedUrl") or source.get("url") or ""))
    expected_url = normalize_source_url(str(record.get("url") or ""))
    if normalized_url != expected_url:
        raise RefreshError(
            f"Live source URL changed for {record['outputSlug']}:{record['datasheetSlug']}."
        )
    expected_source_id = str(record.get("canonicalSourceId") or "")
    actual_source_id = str(source.get("canonicalSourceId") or canonical_source_id(normalized_url))
    if expected_source_id and actual_source_id != expected_source_id:
        raise RefreshError(
            f"Canonical source identity changed for {record['outputSlug']}:{record['datasheetSlug']}."
        )
    actual_slug = str(source.get("datasheet_slug") or "")
    if actual_slug != str(record["datasheetSlug"]):
        raise RefreshError(
            f"Live datasheet slug changed from {record['datasheetSlug']} to {actual_slug}."
        )

    live_record = export_manifest_record(payload)
    expected_hash = str(record.get("liveSharedCoreHash") or "")
    actual_hash = str(live_record.get("sharedCoreHash") or "")
    if not expected_hash or actual_hash != expected_hash:
        raise RefreshError(
            f"Live content changed after review for {record['outputSlug']}:{record['datasheetSlug']}."
        )

    quality = payload.get("quality", {})
    quality = quality if isinstance(quality, dict) else {}
    raw_titles = list(quality.get("rawSectionTitles", []))
    warnings = validate_payload(payload, raw_section_titles=raw_titles)
    if warnings:
        raise RefreshError(
            f"Strict export validation failed for {record['outputSlug']}:{record['datasheetSlug']}: "
            + "; ".join(warnings)
        )


def fetch_and_stage_payloads(
    records: list[dict[str, object]],
    stage_json_root: Path,
    fetch_backend: str,
) -> dict[str, dict[str, object]]:
    live_payloads: dict[str, dict[str, object]] = {}
    for record in records:
        url = normalize_source_url(str(record["url"]))
        if url not in live_payloads:
            live_payloads[url] = parse_datasheet(url, fetch_backend=fetch_backend)
        payload = json.loads(json.dumps(live_payloads[url]))
        validate_staged_payload(payload, record)
        payload.setdefault("source", {})["output_slug"] = str(record["outputSlug"])
        destination = (
            stage_json_root
            / str(record["outputSlug"])
            / f"{record['datasheetSlug']}.json"
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return live_payloads


def validate_png(path: Path) -> None:
    with Image.open(path) as image:
        image.verify()
    with Image.open(path) as image:
        if image.format != "PNG" or image.width < 100 or image.height < 100:
            raise RefreshError(f"Captured image is not a usable PNG: {path}")


def browser_capture_tools():
    try:
        from capture_faction_cards import build_driver, capture_datasheet
    except ModuleNotFoundError:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from capture_faction_cards import build_driver, capture_datasheet
    return build_driver, capture_datasheet


def capture_and_stage_pngs(
    records: list[dict[str, object]],
    stage_cards_root: Path,
    raw_root: Path,
    *,
    backend: str,
    delay: float,
    timeout: int,
    attempts: int,
    skip_valid_existing: bool = False,
) -> None:
    by_url: dict[str, list[dict[str, object]]] = {}
    for record in records:
        by_url.setdefault(normalize_source_url(str(record["url"])), []).append(record)

    if skip_valid_existing:
        pending_by_url: dict[str, list[dict[str, object]]] = {}
        for url, url_records in by_url.items():
            destinations = [
                stage_cards_root
                / str(record["outputSlug"])
                / f"{record['datasheetSlug']}.png"
                for record in url_records
            ]
            try:
                for destination in destinations:
                    validate_png(destination)
            except (FileNotFoundError, OSError, RefreshError):
                pending_by_url[url] = url_records
        skipped = len(by_url) - len(pending_by_url)
        if skipped:
            print(f"[image resume] reused {skipped} validated PNG checkpoints")
        by_url = pending_by_url

    if not by_url:
        return

    driver = None
    wait = None
    capture_datasheet = None
    if backend == "browser":
        build_driver, capture_datasheet = browser_capture_tools()
        driver, wait = build_driver()

    try:
        for index, (url, url_records) in enumerate(sorted(by_url.items()), start=1):
            slug = str(url_records[0]["datasheetSlug"])
            raw_path = raw_root / f"{index:04d}-{slug}.png"
            cropped_path = raw_root / f"{index:04d}-{slug}-cropped.png"
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            if backend == "browser":
                assert driver is not None and wait is not None and capture_datasheet is not None
                capture_datasheet(driver, wait, url, slug, [], cropped_path)
            else:
                raw_path.write_bytes(
                    fetch_jina_screenshot(
                        url,
                        mode="pageshot",
                        timeout=timeout,
                        attempts=attempts,
                    )
                )
                crop_datasheet_screenshot(raw_path, cropped_path)
            validate_png(cropped_path)
            for record in url_records:
                destination = (
                    stage_cards_root
                    / str(record["outputSlug"])
                    / f"{record['datasheetSlug']}.png"
                )
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cropped_path, destination)
            print(
                f"[image {index}/{len(by_url)}] captured {slug} via {backend}",
                flush=True,
            )
            if index < len(by_url) and delay > 0:
                time.sleep(delay)
    finally:
        if driver is not None:
            driver.quit()


def rebuild_bundle_files(json_root: Path, output_slugs: set[str]) -> None:
    for output_slug in sorted(output_slugs):
        faction_dir = json_root / output_slug
        bundle = load_existing_faction_bundle(faction_dir)
        (faction_dir / "index.json").write_text(
            json.dumps(bundle, indent=2),
            encoding="utf-8",
        )
    write_export_manifest(json_root)
    sync_duplicate_canonical_exports(json_root)


def stage_source_manifests(
    records: list[dict[str, object]],
    source_dir: Path,
    json_root: Path,
    stage_source_dir: Path,
) -> list[tuple[Path, Path]]:
    added_by_output: dict[str, list[dict[str, object]]] = {}
    for record in records:
        if record["status"] == "added":
            added_by_output.setdefault(str(record["outputSlug"]), []).append(record)

    staged: list[tuple[Path, Path]] = []
    for output_slug, additions in sorted(added_by_output.items()):
        items, _ = update_checker.load_local_manifest(output_slug, source_dir, json_root)
        url_map = {
            normalize_source_url(str(item.get("href") or "")): {
                "name": str(item.get("name") or ""),
                "href": normalize_source_url(str(item.get("href") or "")),
            }
            for item in items
            if normalize_source_url(str(item.get("href") or ""))
        }
        for record in additions:
            url = normalize_source_url(str(record["url"]))
            url_map[url] = {"name": "", "href": url}
        destination = stage_source_dir / f"{output_slug}-links.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(
                [url_map[url] for url in sorted(url_map)],
                indent=2,
            ),
            encoding="utf-8",
        )
        staged.append((destination, source_dir / destination.name))
    return staged


def write_edition_source_manifests(
    json_root: Path,
    source_root: Path,
) -> None:
    source_root.mkdir(parents=True, exist_ok=True)
    for faction_dir in sorted(path for path in json_root.iterdir() if path.is_dir()):
        items = []
        for path in sorted(faction_dir.glob("*.json")):
            if path.name == "index.json":
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            source = payload.get("source", {})
            source = source if isinstance(source, dict) else {}
            url = normalize_source_url(
                str(source.get("normalizedUrl") or source.get("url") or "")
            )
            if not url:
                continue
            items.append(
                {
                    "name": str(payload.get("name") or ""),
                    "href": url,
                }
            )
        (source_root / f"{faction_dir.name}-links.json").write_text(
            json.dumps(items, indent=2),
            encoding="utf-8",
        )


def write_edition_overlay_manifest(
    report: dict[str, object],
    destination: Path,
    direct_records: list[dict[str, object]],
    candidate_records: list[dict[str, object]],
) -> None:
    manifest = {
        "manifestSchemaVersion": 1,
        "reportId": report.get("reportId"),
        "contentFingerprint": report.get("contentFingerprint"),
        "generatedAt": report.get("generatedAt"),
        "baselineEdition": report.get("baseline", {}).get("edition"),
        "targetEdition": report.get("target", {}).get("edition"),
        "totals": report.get("totals", {}),
        "appliedCatalogRecords": [
            {
                "status": record.get("status"),
                "identityKey": record.get("identityKey"),
                "outputSlug": record.get("outputSlug"),
                "datasheetSlug": record.get("datasheetSlug"),
                "targetUrl": record.get("targetUrl"),
                "targetSharedCoreHash": record.get("targetSharedCoreHash"),
                "targetEditionComparisonHash": record.get(
                    "targetEditionComparisonHash"
                ),
                "sourceBook": record.get("sourceBook", {}),
            }
            for record in direct_records
        ],
        "candidates": [
            {
                "status": record.get("status"),
                "identityKey": record.get("identityKey"),
                "sourceFactionSlug": record.get("sourceFactionSlug"),
                "datasheetSlug": record.get("datasheetSlug"),
                "targetUrl": record.get("targetUrl"),
                "candidateOutputSlugs": record.get("candidateOutputSlugs", []),
                "sourceBook": record.get("sourceBook", {}),
            }
            for record in candidate_records
        ],
    }
    destination.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def validate_edition_overlay(
    edition_root: Path,
    direct_records: list[dict[str, object]],
    candidate_records: list[dict[str, object]],
) -> None:
    json_root = edition_root / "json"
    cards_root = edition_root / "factions"
    validation = validate_local_exports(json_root, [], [])
    if int(validation.get("failureCount", 0)) > 0:
        raise RefreshError("Edition overlay export validation reported failures.")
    if validation.get("driftRecords"):
        raise RefreshError("Edition overlay contains duplicate canonical-source drift.")

    missing: list[str] = []
    for record in direct_records:
        output_slug = str(record["outputSlug"])
        slug = str(record["datasheetSlug"])
        for path in (
            json_root / output_slug / f"{slug}.json",
            cards_root / output_slug / f"{slug}.png",
        ):
            if not path.exists():
                missing.append(str(path))
    for record in candidate_records:
        faction = str(record["sourceFactionSlug"])
        slug = str(record["datasheetSlug"])
        for path in (
            edition_root / "candidates" / faction / f"{slug}.json",
            edition_root / "candidates" / faction / f"{slug}.png",
        ):
            if not path.exists():
                missing.append(str(path))
    if missing:
        raise RefreshError(
            "Edition overlay is missing staged JSON/PNG pairs: " + ", ".join(missing)
        )

    for path in cards_root.glob("*/*.png"):
        validate_png(path)
    for path in (edition_root / "candidates").glob("*/*.png"):
        validate_png(path)


def promote_edition_overlay(
    staged_edition_root: Path,
    final_edition_root: Path,
    backup_root: Path,
) -> None:
    previous: Path | None = None
    if final_edition_root.exists():
        backup_root.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(final_edition_root), str(backup_root))
        previous = backup_root
    try:
        final_edition_root.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staged_edition_root), str(final_edition_root))
    except Exception:
        if final_edition_root.exists():
            failed = staged_edition_root.parent / "failed-promoted-edition"
            shutil.move(str(final_edition_root), str(failed))
        if previous is not None and previous.exists():
            shutil.move(str(previous), str(final_edition_root))
        raise


def create_source_card_overlay(
    source_cards_root: Path,
    staged_cards_root: Path,
    overlay_root: Path,
) -> None:
    overlay_root.mkdir(parents=True, exist_ok=True)
    if source_cards_root.exists():
        for faction_dir in sorted(path for path in source_cards_root.iterdir() if path.is_dir()):
            overlay_faction = overlay_root / faction_dir.name
            overlay_faction.mkdir(parents=True, exist_ok=True)
            for path in faction_dir.glob("*.png"):
                os.symlink(path.resolve(), overlay_faction / path.name)
    if staged_cards_root.exists():
        for path in staged_cards_root.glob("*/*.png"):
            destination = overlay_root / path.parent.name / path.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.is_symlink() or destination.exists():
                destination.unlink()
            shutil.copy2(path, destination)


def load_builder_totals(builder_root: Path) -> dict[str, int]:
    manifest_path = builder_root / "manifest.json"
    if not manifest_path.exists():
        return {key: 0 for key in REGRESSION_KEYS}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    totals = manifest.get("report", {}).get("totals", {})
    return {key: int(totals.get(key, 0) or 0) for key in REGRESSION_KEYS}


def validate_regression_totals(
    before: dict[str, int],
    after: dict[str, int],
) -> None:
    regressions = [
        f"{key}: {after.get(key, 0)} > {before.get(key, 0)}"
        for key in REGRESSION_KEYS
        if after.get(key, 0) > before.get(key, 0)
    ]
    if regressions:
        raise RefreshError("Builder warning counts regressed: " + "; ".join(regressions))


def normalize_staged_builder_paths(
    builder_root: Path,
    *,
    staged_json_root: Path,
    final_json_root: Path,
    staged_cards_root: Path,
    final_cards_root: Path,
) -> None:
    replacements = {
        str(staged_json_root.resolve()): str(final_json_root.resolve()),
        str(staged_cards_root.resolve()): str(final_cards_root.resolve()),
    }
    for path in (
        builder_root / "manifest.json",
        builder_root / "reports" / "build-report.json",
        builder_root / "reports" / "build-report.md",
    ):
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        for source, destination in replacements.items():
            text = text.replace(source, destination)
        path.write_text(text, encoding="utf-8")


def prepare_staged_build(
    *,
    stage_json_root: Path,
    stage_cards_root: Path,
    overlay_root: Path,
    stage_builder_root: Path,
    stage_docs_root: Path,
    final_json_root: Path,
    final_cards_root: Path,
    current_builder_root: Path,
    faction_rules_root: Path,
) -> dict[str, object]:
    local_validation = validate_local_exports(stage_json_root, [], [])
    if int(local_validation.get("failureCount", 0)) > 0:
        raise RefreshError("Staged local export validation reported failures.")
    if local_validation.get("driftRecords"):
        raise RefreshError("Staged exports contain duplicate canonical-source drift.")

    create_source_card_overlay(final_cards_root, stage_cards_root, overlay_root)
    before_totals = load_builder_totals(current_builder_root)
    manifest = build_all(
        source_root=stage_json_root,
        output_root=stage_builder_root,
        clean=True,
        source_cards_root=overlay_root,
        faction_rules_root=faction_rules_root,
    )
    after_totals = {
        key: int(manifest["report"]["totals"].get(key, 0) or 0)
        for key in REGRESSION_KEYS
    }
    validate_regression_totals(before_totals, after_totals)
    normalize_staged_builder_paths(
        stage_builder_root,
        staged_json_root=stage_json_root,
        final_json_root=final_json_root,
        staged_cards_root=overlay_root,
        final_cards_root=final_cards_root,
    )
    publish_docs_data(stage_builder_root, stage_docs_root)
    publish_source_cards(stage_docs_root, overlay_root)
    return manifest


def _move_with_backup(
    staged: Path,
    target: Path,
    backup_root: Path,
    actions: list[tuple[Path, Path | None, Path]],
) -> None:
    relative = Path(str(target.resolve()).lstrip(os.sep))
    backup = backup_root / relative
    backup.parent.mkdir(parents=True, exist_ok=True)
    previous: Path | None = None
    if target.exists() or target.is_symlink():
        shutil.move(str(target), str(backup))
        previous = backup
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(staged), str(target))
    actions.append((target, previous, staged))


def promote_staged_assets(
    *,
    stage_root: Path,
    stage_json_root: Path,
    final_json_root: Path,
    stage_builder_root: Path,
    final_builder_root: Path,
    stage_docs_root: Path,
    final_docs_root: Path,
    staged_cards_root: Path,
    final_cards_root: Path,
    staged_manifests: list[tuple[Path, Path]],
) -> None:
    backup_root = stage_root / "backups"
    failed_root = stage_root / "failed-promoted"
    actions: list[tuple[Path, Path | None, Path]] = []
    staged_to_target = [
        (stage_json_root, final_json_root),
        (stage_builder_root, final_builder_root),
        (stage_docs_root, final_docs_root),
        *[
            (path, final_cards_root / path.parent.name / path.name)
            for path in sorted(staged_cards_root.glob("*/*.png"))
        ],
        *staged_manifests,
    ]
    try:
        for staged, target in staged_to_target:
            _move_with_backup(staged, target, backup_root, actions)
    except Exception:
        for target, previous, original_staged in reversed(actions):
            if target.exists() or target.is_symlink():
                failed = failed_root / Path(str(target.resolve()).lstrip(os.sep))
                failed.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(target), str(failed))
            if previous is not None and previous.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(previous), str(target))
            if failed_root.exists():
                recovered = failed_root / Path(str(target.resolve()).lstrip(os.sep))
                if recovered.exists() and not original_staged.exists():
                    original_staged.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(recovered), str(original_staged))
        raise


def write_diagnostics(
    stage_root: Path,
    *,
    report: dict[str, object],
    records: list[dict[str, object]],
    status: str,
    error: str | None = None,
) -> None:
    stage_root.mkdir(parents=True, exist_ok=True)
    diagnostics = {
        "status": status,
        "reportId": report.get("reportId"),
        "selectedRecords": records,
    }
    if error:
        diagnostics["error"] = error
    (stage_root / "diagnostics.json").write_text(
        json.dumps(diagnostics, indent=2),
        encoding="utf-8",
    )


def run_check(args: argparse.Namespace) -> int:
    source_dir = resolve_repo_path(args.source_dir)
    json_root = resolve_repo_path(args.json_root)
    output_slugs = update_checker.discover_output_slugs(
        source_dir,
        args.output_slug,
        json_root=json_root,
    )
    live_manifests = manifests_from_sitemap(fetch_sitemap_xml(args.sitemap_url))
    report = update_checker.build_report(
        output_slugs=output_slugs,
        source_dir=source_dir,
        json_root=json_root,
        live_manifests=live_manifests,
        content=True,
        fetch_backend=args.fetch_backend,
        workers=max(1, args.workers),
    )
    report_path = resolve_repo_path(args.report_path)
    update_checker.write_report(report, report_path)
    update_checker.print_summary(report, report_path)
    return update_checker.report_exit_code(report)


def run_check_edition(args: argparse.Namespace) -> int:
    target_sitemap_url = (
        str(args.target_sitemap_url)
        if args.target_sitemap_url
        else edition_checker.default_target_sitemap_url(args.target_edition)
    )
    target_sitemap_xml = fetch_sitemap_xml(target_sitemap_url)
    report = edition_checker.build_report(
        baseline_edition=args.baseline_edition,
        target_edition=args.target_edition,
        json_root=resolve_repo_path(args.json_root),
        target_sitemap_url=target_sitemap_url,
        target_sitemap_xml=target_sitemap_xml,
        fetch_backend=args.fetch_backend,
        workers=max(1, args.workers),
    )
    report_path = resolve_repo_path(args.report_path)
    edition_checker.write_report(report, report_path)
    edition_checker.print_summary(report, report_path)
    return edition_checker.report_exit_code(report)


def run_apply(args: argparse.Namespace) -> int:
    report_path = resolve_repo_path(args.report_path)
    report = load_report(report_path)
    validate_report_compatibility(report)
    exclusions = parse_exclusions(args.exclude)
    records = selected_refresh_records(report, exclusions)
    if not records:
        print("No reviewed added or changed datacards remain after exclusions.")
        return 0

    source_dir = resolve_repo_path(args.source_dir)
    json_root = resolve_repo_path(args.json_root)
    source_cards_root = resolve_repo_path(args.source_cards_root)
    builder_root = resolve_repo_path(args.builder_root)
    docs_data_root = resolve_repo_path(args.docs_data_root)
    faction_rules_root = resolve_repo_path(args.faction_rules_root)
    staging_parent = resolve_repo_path(args.staging_root)
    stage_root = staging_parent / str(report["reportId"])
    if stage_root.exists():
        shutil.rmtree(stage_root)
    stage_root.mkdir(parents=True)
    write_diagnostics(stage_root, report=report, records=records, status="staging")

    stage_json_root = stage_root / "json"
    stage_cards_root = stage_root / "cards"
    raw_root = stage_root / "raw"
    stage_source_dir = stage_root / "source"
    overlay_root = stage_root / "source-card-overlay"
    stage_builder_root = stage_root / "builder"
    stage_docs_root = stage_root / "docs-data"

    try:
        validate_local_report_state(records, json_root)
        shutil.copytree(json_root, stage_json_root)
        fetch_and_stage_payloads(records, stage_json_root, args.fetch_backend)
        screenshot_backend = str(getattr(args, "screenshot_backend", "browser"))
        requested_screenshot_delay = getattr(args, "screenshot_delay", None)
        screenshot_delay = (
            float(requested_screenshot_delay)
            if requested_screenshot_delay is not None
            else (90.0 if screenshot_backend == "jina" else 0.0)
        )
        capture_and_stage_pngs(
            records,
            stage_cards_root,
            raw_root,
            backend=screenshot_backend,
            delay=max(0.0, screenshot_delay),
            timeout=max(1, args.screenshot_timeout),
            attempts=max(1, args.screenshot_attempts),
        )
        affected_outputs = {str(record["outputSlug"]) for record in records}
        rebuild_bundle_files(stage_json_root, affected_outputs)
        staged_manifests = stage_source_manifests(
            records,
            source_dir,
            stage_json_root,
            stage_source_dir,
        )
        prepare_staged_build(
            stage_json_root=stage_json_root,
            stage_cards_root=stage_cards_root,
            overlay_root=overlay_root,
            stage_builder_root=stage_builder_root,
            stage_docs_root=stage_docs_root,
            final_json_root=json_root,
            final_cards_root=source_cards_root,
            current_builder_root=builder_root,
            faction_rules_root=faction_rules_root,
        )
        write_diagnostics(stage_root, report=report, records=records, status="validated")
        promote_staged_assets(
            stage_root=stage_root,
            stage_json_root=stage_json_root,
            final_json_root=json_root,
            stage_builder_root=stage_builder_root,
            final_builder_root=builder_root,
            stage_docs_root=stage_docs_root,
            final_docs_root=docs_data_root,
            staged_cards_root=stage_cards_root,
            final_cards_root=source_cards_root,
            staged_manifests=staged_manifests,
        )
    except Exception as error:
        write_diagnostics(
            stage_root,
            report=report,
            records=records,
            status="failed",
            error=str(error),
        )
        print(f"Refresh staging failed; diagnostics retained at {stage_root}", file=sys.stderr)
        raise

    shutil.rmtree(stage_root, ignore_errors=True)
    print(
        f"Applied {len(records)} reviewed datacard refreshes from report {report['reportId']}."
    )
    print("Run the check command again to confirm there are no remaining refreshable changes.")
    return 0


def native_sitemap_records(
    sitemap_xml: str,
    target_edition: str,
) -> list[dict[str, object]]:
    manifests = manifests_from_sitemap(sitemap_xml, edition=target_edition)
    records: list[dict[str, object]] = []
    for faction_slug, items in sorted(manifests.items()):
        for item in items:
            url = normalize_source_url(str(item.get("href") or ""))
            parts = wahapedia_datasheet_url_parts(url)
            if parts is None or parts[0] != target_edition or parts[1] != faction_slug:
                continue
            records.append(
                {
                    "status": "native-target",
                    "outputSlug": faction_slug,
                    "sourceFactionSlug": faction_slug,
                    "datasheetSlug": parts[2],
                    "url": url,
                }
            )
    return sorted(
        records,
        key=lambda record: (
            str(record["outputSlug"]),
            str(record["datasheetSlug"]),
        ),
    )


def load_pull_state(
    path: Path,
    *,
    target_edition: str,
    sitemap_hash: str,
) -> dict[str, object]:
    if not path.exists():
        return {
            "stateSchemaVersion": 1,
            "targetEdition": target_edition,
            "sitemapHash": sitemap_hash,
            "completed": {},
            "failures": {},
        }
    state = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(state, dict)
        or state.get("targetEdition") != target_edition
        or state.get("sitemapHash") != sitemap_hash
    ):
        raise RefreshError("Pull checkpoint does not match the current target sitemap.")
    state.setdefault("completed", {})
    state.setdefault("failures", {})
    return state


def write_pull_state(path: Path, state: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    temporary.replace(path)


def native_json_path(
    json_root: Path,
    record: dict[str, object],
) -> Path:
    return (
        json_root
        / str(record["outputSlug"])
        / f"{record['datasheetSlug']}.json"
    )


def load_valid_native_checkpoint(
    path: Path,
    record: dict[str, object],
) -> dict[str, object] | None:
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        edition_checker.validate_target_payload(str(record["url"]), payload)
        return payload
    except Exception:
        return None


def fetch_and_stage_native_payloads(
    records: list[dict[str, object]],
    stage_json_root: Path,
    state_path: Path,
    state: dict[str, object],
    *,
    fetch_backend: str,
    workers: int,
    resume: bool,
) -> None:
    completed = state.setdefault("completed", {})
    failures = state.setdefault("failures", {})
    assert isinstance(completed, dict)
    assert isinstance(failures, dict)

    pending: list[dict[str, object]] = []
    resumed = 0
    for record in records:
        path = native_json_path(stage_json_root, record)
        url = str(record["url"])
        payload = load_valid_native_checkpoint(path, record) if resume else None
        checkpoint = completed.get(url)
        if payload is not None and isinstance(checkpoint, dict):
            resumed += 1
            continue
        pending.append(record)
    if resumed:
        print(f"[json resume] reused {resumed} validated JSON checkpoints")

    effective_workers = 1 if fetch_backend == "browser" else max(1, workers)
    errors: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=effective_workers
    ) as executor:
        futures = {
            executor.submit(
                edition_checker.fetch_target_datasheet,
                str(record["url"]),
                fetch_backend,
            ): record
            for record in pending
        }
        for position, future in enumerate(
            concurrent.futures.as_completed(futures),
            start=1,
        ):
            record = futures[future]
            url = str(record["url"])
            slug = str(record["datasheetSlug"])
            try:
                payload, provenance = future.result()
                edition_checker.validate_target_payload(url, payload)
                payload.setdefault("source", {})["output_slug"] = str(
                    record["outputSlug"]
                )
                destination = native_json_path(stage_json_root, record)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(
                    json.dumps(payload, indent=2),
                    encoding="utf-8",
                )
                manifest_record = export_manifest_record(payload)
                completed[url] = {
                    "outputSlug": record["outputSlug"],
                    "datasheetSlug": slug,
                    "sharedCoreHash": manifest_record.get("sharedCoreHash"),
                    "editionComparisonHash": (
                        edition_checker.edition_comparison_hash(payload)
                    ),
                    "sourceBook": provenance,
                }
                failures.pop(url, None)
                status = "ok"
            except Exception as error:
                failures[url] = str(error)
                errors.append(f"{slug}: {error}")
                status = "failed"
            write_pull_state(state_path, state)
            print(
                f"[native-json {position}/{len(pending)}] {status} {slug}",
                flush=True,
            )
    if errors:
        raise RefreshError(
            f"{len(errors)} native JSON fetches failed; rerun with --resume. "
            + "; ".join(errors[:5])
        )


def write_native_manifest(
    *,
    destination: Path,
    target_edition: str,
    sitemap_url: str,
    sitemap_hash: str,
    records: list[dict[str, object]],
    json_root: Path,
    state: dict[str, object],
    baseline_inventory_hash: str,
) -> dict[str, object]:
    completed = state.get("completed", {})
    completed = completed if isinstance(completed, dict) else {}
    manifest_records = []
    for record in records:
        url = str(record["url"])
        payload = json.loads(
            native_json_path(json_root, record).read_text(encoding="utf-8")
        )
        export_record = export_manifest_record(payload)
        checkpoint = completed.get(url, {})
        checkpoint = checkpoint if isinstance(checkpoint, dict) else {}
        manifest_records.append(
            {
                "sourceFactionSlug": record["sourceFactionSlug"],
                "datasheetSlug": record["datasheetSlug"],
                "name": payload.get("name"),
                "url": url,
                "canonicalSourceId": export_record.get("canonicalSourceId"),
                "sharedCoreHash": export_record.get("sharedCoreHash"),
                "editionComparisonHash": (
                    edition_checker.edition_comparison_hash(payload)
                ),
                "sourceContentHash": export_record.get("sourceContentHash"),
                "sourceBook": checkpoint.get("sourceBook", {}),
                "jsonPath": (
                    f"json/{record['outputSlug']}/{record['datasheetSlug']}.json"
                ),
                "pngPath": (
                    f"factions/{record['outputSlug']}/{record['datasheetSlug']}.png"
                ),
            }
        )
    faction_counts: dict[str, int] = {}
    for record in manifest_records:
        faction = str(record["sourceFactionSlug"])
        faction_counts[faction] = faction_counts.get(faction, 0) + 1
    manifest = {
        "manifestSchemaVersion": 1,
        "generatedAt": edition_checker.utc_now(),
        "targetEdition": target_edition,
        "sitemapUrl": sitemap_url,
        "sitemapHash": sitemap_hash,
        "baselineInventoryHash": baseline_inventory_hash,
        "nativeCardCount": len(manifest_records),
        "factionCount": len(faction_counts),
        "factionCardCounts": dict(sorted(faction_counts.items())),
        "records": manifest_records,
    }
    destination.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def validate_native_collection(
    root: Path,
    records: list[dict[str, object]],
    *,
    target_edition: str,
    sitemap_hash: str,
) -> None:
    manifest = json.loads(
        (root / "native-manifest.json").read_text(encoding="utf-8")
    )
    if manifest.get("targetEdition") != target_edition:
        raise RefreshError("Native manifest target edition is incorrect.")
    if manifest.get("sitemapHash") != sitemap_hash:
        raise RefreshError("Native manifest sitemap hash is incorrect.")
    if int(manifest.get("nativeCardCount", 0)) != len(records):
        raise RefreshError("Native manifest count does not match the sitemap.")

    expected_urls = {str(record["url"]) for record in records}
    actual_urls: set[str] = set()
    for record in records:
        json_path = native_json_path(root / "json", record)
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        edition_checker.validate_target_payload(str(record["url"]), payload)
        source = payload.get("source", {})
        source = source if isinstance(source, dict) else {}
        actual_urls.add(
            normalize_source_url(
                str(source.get("normalizedUrl") or source.get("url") or "")
            )
        )
        validate_png(
            root
            / "factions"
            / str(record["outputSlug"])
            / f"{record['datasheetSlug']}.png"
        )
    if actual_urls != expected_urls:
        raise RefreshError("Native collection URLs do not exactly match the sitemap.")

    json_cards = [
        path
        for path in (root / "json").glob("*/*.json")
        if path.name != "index.json"
    ]
    png_cards = list((root / "factions").glob("*/*.png"))
    if len(json_cards) != len(records) or len(png_cards) != len(records):
        raise RefreshError(
            "Native JSON/PNG counts do not exactly match the sitemap inventory."
        )


def run_pull_edition(args: argparse.Namespace) -> int:
    target_edition = str(args.target_edition)
    sitemap_url = (
        str(args.sitemap_url)
        if args.sitemap_url
        else edition_checker.default_target_sitemap_url(target_edition)
    )
    sitemap_xml = fetch_sitemap_xml(sitemap_url)
    sitemap_hash = text_content_hash(sitemap_xml)
    records = native_sitemap_records(sitemap_xml, target_edition)
    if not records:
        raise RefreshError("The target sitemap contains no datasheet-shaped URLs.")

    baseline_json_root = resolve_repo_path(args.baseline_json_root)
    baseline_inventory = edition_checker.load_baseline_inventory(
        baseline_json_root,
        edition_checker.DEFAULT_BASELINE_EDITION,
    )
    baseline_hash = str(baseline_inventory["inventoryHash"])
    final_root = resolve_repo_path(args.output_root)
    staging_parent = resolve_repo_path(args.staging_root)
    stage_root = (
        staging_parent
        / f"pull-{target_edition}-{sitemap_hash[:12]}"
    )
    if stage_root.exists() and not args.resume:
        shutil.rmtree(stage_root)
    stage_root.mkdir(parents=True, exist_ok=True)
    staged_native_root = stage_root / "native"
    stage_json_root = staged_native_root / "json"
    stage_cards_root = staged_native_root / "factions"
    raw_root = stage_root / "raw"
    state_path = stage_root / "pull-state.json"
    state = load_pull_state(
        state_path,
        target_edition=target_edition,
        sitemap_hash=sitemap_hash,
    )
    state.update(
        {
            "sitemapUrl": sitemap_url,
            "candidateCount": len(records),
            "status": "staging",
        }
    )
    write_pull_state(state_path, state)

    try:
        fetch_and_stage_native_payloads(
            records,
            stage_json_root,
            state_path,
            state,
            fetch_backend=args.fetch_backend,
            workers=max(1, args.workers),
            resume=bool(args.resume),
        )
        screenshot_backend = str(args.screenshot_backend)
        requested_delay = args.screenshot_delay
        screenshot_delay = (
            float(requested_delay)
            if requested_delay is not None
            else (90.0 if screenshot_backend == "jina" else 0.0)
        )
        capture_and_stage_pngs(
            records,
            stage_cards_root,
            raw_root,
            backend=screenshot_backend,
            delay=max(0.0, screenshot_delay),
            timeout=max(1, args.screenshot_timeout),
            attempts=max(1, args.screenshot_attempts),
            skip_valid_existing=bool(args.resume),
        )
        affected_outputs = {str(record["outputSlug"]) for record in records}
        rebuild_bundle_files(stage_json_root, affected_outputs)
        write_edition_source_manifests(
            stage_json_root,
            staged_native_root / "source",
        )
        write_native_manifest(
            destination=staged_native_root / "native-manifest.json",
            target_edition=target_edition,
            sitemap_url=sitemap_url,
            sitemap_hash=sitemap_hash,
            records=records,
            json_root=stage_json_root,
            state=state,
            baseline_inventory_hash=baseline_hash,
        )
        validate_native_collection(
            staged_native_root,
            records,
            target_edition=target_edition,
            sitemap_hash=sitemap_hash,
        )
        after_inventory = edition_checker.load_baseline_inventory(
            baseline_json_root,
            edition_checker.DEFAULT_BASELINE_EDITION,
        )
        if after_inventory.get("inventoryHash") != baseline_hash:
            raise RefreshError("The baseline inventory changed during the native pull.")
        state["status"] = "validated"
        write_pull_state(state_path, state)
        promote_edition_overlay(
            staged_native_root,
            final_root,
            stage_root / "previous-native",
        )
    except Exception as error:
        state["status"] = "failed"
        state["error"] = str(error)
        write_pull_state(state_path, state)
        print(
            f"Native edition pull failed; resumable staging retained at {stage_root}",
            file=sys.stderr,
        )
        raise

    shutil.rmtree(stage_root, ignore_errors=True)
    print(
        f"Pulled {len(records)} native {target_edition} JSON/PNG pairs into {final_root}."
    )
    print("The baseline and reviewed transition overlay were not modified.")
    return 0


def run_apply_edition(args: argparse.Namespace) -> int:
    report_path = resolve_repo_path(args.report_path)
    report = load_report(report_path)
    validate_edition_report_compatibility(report)
    exclusions = parse_exclusions(args.exclude)
    direct_records, candidate_records = selected_edition_records(report, exclusions)
    all_records = direct_records + candidate_records
    if not all_records:
        print("No changed, added, or candidate edition datacards remain after exclusions.")
        return 0

    json_root = resolve_repo_path(args.json_root)
    source_cards_root = resolve_repo_path(args.source_cards_root)
    final_edition_root = resolve_repo_path(args.edition_root)
    staging_parent = resolve_repo_path(args.staging_root)
    stage_root = staging_parent / f"{report['reportId']}-edition"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    stage_root.mkdir(parents=True)
    write_diagnostics(stage_root, report=report, records=all_records, status="staging")

    staged_edition_root = stage_root / "edition"
    stage_json_root = staged_edition_root / "json"
    stage_cards_root = staged_edition_root / "factions"
    stage_candidates_root = staged_edition_root / "candidates"
    raw_root = stage_root / "raw"
    try:
        validate_edition_local_report_state(report, json_root)
        shutil.copytree(json_root, stage_json_root)
        shutil.copytree(source_cards_root, stage_cards_root)
        fetch_and_stage_edition_payloads(
            all_records,
            stage_json_root,
            stage_candidates_root,
            args.fetch_backend,
        )

        screenshot_backend = str(getattr(args, "screenshot_backend", "browser"))
        requested_delay = getattr(args, "screenshot_delay", None)
        screenshot_delay = (
            float(requested_delay)
            if requested_delay is not None
            else (90.0 if screenshot_backend == "jina" else 0.0)
        )
        capture_and_stage_pngs(
            direct_records,
            stage_cards_root,
            raw_root / "catalogs",
            backend=screenshot_backend,
            delay=max(0.0, screenshot_delay),
            timeout=max(1, args.screenshot_timeout),
            attempts=max(1, args.screenshot_attempts),
        )
        capture_and_stage_pngs(
            candidate_records,
            staged_edition_root,
            raw_root / "candidates",
            backend=screenshot_backend,
            delay=max(0.0, screenshot_delay),
            timeout=max(1, args.screenshot_timeout),
            attempts=max(1, args.screenshot_attempts),
        )

        affected_outputs = {
            str(record["outputSlug"]) for record in direct_records
        }
        rebuild_bundle_files(stage_json_root, affected_outputs)
        write_edition_source_manifests(
            stage_json_root,
            staged_edition_root / "source",
        )
        write_edition_overlay_manifest(
            report,
            staged_edition_root / "edition-manifest.json",
            direct_records,
            candidate_records,
        )
        validate_edition_overlay(
            staged_edition_root,
            direct_records,
            candidate_records,
        )
        write_diagnostics(
            stage_root,
            report=report,
            records=all_records,
            status="validated",
        )
        promote_edition_overlay(
            staged_edition_root,
            final_edition_root,
            stage_root / "previous-edition",
        )
    except Exception as error:
        write_diagnostics(
            stage_root,
            report=report,
            records=all_records,
            status="failed",
            error=str(error),
        )
        print(
            f"Edition refresh staging failed; diagnostics retained at {stage_root}",
            file=sys.stderr,
        )
        raise

    shutil.rmtree(stage_root, ignore_errors=True)
    print(
        f"Pulled {len(direct_records)} target catalog JSON/PNG pairs and "
        f"{len(candidate_records)} review candidate pairs into {final_edition_root}."
    )
    print("The baseline 10th-edition exports were not modified.")
    return 0


def main() -> int:
    args = parse_args()
    try:
        if args.command == "check":
            return run_check(args)
        if args.command == "check-edition":
            return run_check_edition(args)
        if args.command == "apply":
            return run_apply(args)
        if args.command == "apply-edition":
            return run_apply_edition(args)
        if args.command == "pull-edition":
            return run_pull_edition(args)
        raise RefreshError(f"Unknown command: {args.command}")
    except Exception as error:
        print(f"Wahapedia datacard refresh failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
