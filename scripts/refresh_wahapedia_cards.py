import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

from PIL import Image

try:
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
    apply_parser.add_argument("--screenshot-delay", type=float, default=90.0)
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


def capture_and_stage_pngs(
    records: list[dict[str, object]],
    stage_cards_root: Path,
    raw_root: Path,
    *,
    delay: float,
    timeout: int,
    attempts: int,
) -> None:
    by_url: dict[str, list[dict[str, object]]] = {}
    for record in records:
        by_url.setdefault(normalize_source_url(str(record["url"])), []).append(record)

    for index, (url, url_records) in enumerate(sorted(by_url.items()), start=1):
        slug = str(url_records[0]["datasheetSlug"])
        raw_path = raw_root / f"{index:04d}-{slug}.png"
        cropped_path = raw_root / f"{index:04d}-{slug}-cropped.png"
        raw_path.parent.mkdir(parents=True, exist_ok=True)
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
        if index < len(by_url) and delay > 0:
            time.sleep(delay)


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
        capture_and_stage_pngs(
            records,
            stage_cards_root,
            raw_root,
            delay=max(0.0, args.screenshot_delay),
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


def main() -> int:
    args = parse_args()
    try:
        if args.command == "check":
            return run_check(args)
        return run_apply(args)
    except Exception as error:
        print(f"Wahapedia datacard refresh failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
