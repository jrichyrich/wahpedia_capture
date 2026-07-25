import concurrent.futures
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from bs4 import BeautifulSoup, Tag

try:
    from build_sitemap_manifests import manifests_from_sitemap, sitemap_url_for_edition
    from check_wahapedia_updates import FILTERED_OUTPUT_SLUGS
    from datasheet_schema import (
        EXPORT_SCHEMA_VERSION,
        PARSER_VERSION,
        SUPPORTED_WAHAPEDIA_EDITIONS,
        canonical_source_id,
        edition_neutral_source_key,
        edition_neutral_source_key_from_url,
        export_manifest_record,
        normalize_source_url,
        shared_core_payload,
        stable_json_hash,
        text_content_hash,
        wahapedia_datasheet_url_parts,
    )
    from export_datasheet_json import (
        fetch_html,
        parse_datasheet,
        parse_datasheet_from_soup,
    )
    from validate_datasheet_exports import validate_payload
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from build_sitemap_manifests import manifests_from_sitemap, sitemap_url_for_edition
    from check_wahapedia_updates import FILTERED_OUTPUT_SLUGS
    from datasheet_schema import (
        EXPORT_SCHEMA_VERSION,
        PARSER_VERSION,
        SUPPORTED_WAHAPEDIA_EDITIONS,
        canonical_source_id,
        edition_neutral_source_key,
        edition_neutral_source_key_from_url,
        export_manifest_record,
        normalize_source_url,
        shared_core_payload,
        stable_json_hash,
        text_content_hash,
        wahapedia_datasheet_url_parts,
    )
    from export_datasheet_json import (
        fetch_html,
        parse_datasheet,
        parse_datasheet_from_soup,
    )
    from validate_datasheet_exports import validate_payload


REPORT_SCHEMA_VERSION = 1
DEFAULT_BASELINE_EDITION = "wh40k10ed"
DEFAULT_TARGET_EDITION = "wh40k11ed"
DEFAULT_REPORT_PATH = "out/validation/wahapedia-11th-discovery-report.json"
OFFICIAL_SUPPORTING_SOURCES = [
    {
        "label": "Warhammer 40,000 downloads",
        "url": "https://www.warhammer-community.com/en-gb/downloads/warhammer-40000/",
    },
    {
        "label": "Adeptus Custodes 11th-edition faction pack",
        "url": (
            "https://assets.warhammer-community.com/"
            "eng_11-06_warhammer40000_faction_pack_adeptus_custodes-"
            "dntocqoxie-fpdm060c9y.pdf"
        ),
    },
]


TargetFetcher = Callable[
    [str, str],
    tuple[dict[str, object], dict[str, str]],
]


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalized_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value or "")
    return "".join(character.lower() for character in normalized if character.isalnum())


def normalized_comparison_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "")
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return re.sub(r"\s+([,.;:!?])", r"\1", normalized)


def _normalize_comparison_value(value: object) -> object:
    if isinstance(value, str):
        return normalized_comparison_text(value)
    if isinstance(value, list):
        return [_normalize_comparison_value(item) for item in value]
    if isinstance(value, dict):
        return {
            str(key): _normalize_comparison_value(item)
            for key, item in value.items()
        }
    return value


def _semantic_text(value: object) -> str:
    if isinstance(value, str):
        return normalized_comparison_text(value)
    if isinstance(value, list):
        return normalized_comparison_text(
            " ".join(_semantic_text(item) for item in value)
        )
    if isinstance(value, dict):
        return normalized_comparison_text(
            " ".join(
                _semantic_text(value[key])
                for key in sorted(value)
                if key != "type"
            )
        )
    if value is None:
        return ""
    return normalized_comparison_text(str(value))


def edition_comparison_payload(payload: dict[str, object]) -> dict[str, object]:
    core = _normalize_comparison_value(shared_core_payload(payload))
    assert isinstance(core, dict)
    characteristics = core.get("characteristics")
    if isinstance(characteristics, dict):
        canonical_characteristics = {"SV": "Sv", "LD": "Ld"}
        core["characteristics"] = {
            canonical_characteristics.get(str(key).upper(), str(key)): value
            for key, value in characteristics.items()
        }

    for key in ("keywords", "faction_keywords"):
        values = core.get(key)
        if not isinstance(values, list):
            continue
        expanded: list[str] = []
        for value in values:
            expanded.extend(
                normalized_comparison_text(item)
                for item in str(value).split(";")
                if normalized_comparison_text(item)
            )
        core[key] = sorted(set(expanded), key=str.casefold)

    abilities = payload.get("abilities")
    if isinstance(abilities, dict):
        core["abilities"] = {
            str(category): _semantic_text(entries)
            for category, entries in abilities.items()
        }
    core["unit_composition"] = _semantic_text(payload.get("unit_composition"))

    normalized_sections = []
    for section in payload.get("sections", []):
        if not isinstance(section, dict):
            continue
        normalized_sections.append(
            {
                "title": normalized_comparison_text(str(section.get("title") or "")),
                "content": _semantic_text(section.get("entries", [])),
            }
        )
    core["sections"] = sorted(
        normalized_sections,
        key=lambda section: (section["title"], section["content"]),
    )
    return core


def edition_comparison_hash(payload: dict[str, object]) -> str:
    return stable_json_hash(edition_comparison_payload(payload))


def source_book_provenance(card: Tag) -> dict[str, str]:
    image = card.select_one(
        "div.dsPicWide img.logo3[title], div.dsPicNarrow img.logo3[title], img.logo3[title]"
    )
    raw_title = str(image.get("title") or "").strip() if image else ""
    if not raw_title:
        return {}

    result = {"rawTitle": raw_title}
    match = re.match(
        r"^(?P<kind>[^.]+)\.\s*(?P<title>.*?)"
        r"(?:\s+\((?P<edition>\d+)(?:st|nd|rd|th) edition"
        r"(?:,\s*version\s*(?P<version>[^)]+))?\))?$",
        raw_title,
        flags=re.IGNORECASE,
    )
    if not match:
        return result
    for source_key, report_key in (
        ("kind", "kind"),
        ("title", "title"),
        ("edition", "edition"),
        ("version", "version"),
    ):
        value = str(match.group(source_key) or "").strip()
        if value:
            result[report_key] = value
    return result


def fetch_target_datasheet(
    url: str,
    fetch_backend: str,
) -> tuple[dict[str, object], dict[str, str]]:
    normalized_url = normalize_source_url(url)
    try:
        resolved_url, html = fetch_html(
            normalized_url,
            fetch_backend=fetch_backend,
        )
        soup = BeautifulSoup(html, "html.parser")
        card = soup.select_one("div.dsOuterFrame.datasheet")
        if card is None:
            raise ValueError("Datasheet markup not found")
        payload = parse_datasheet_from_soup(
            resolved_url,
            soup,
            fetched_at=utc_now(),
            source_content_hash=text_content_hash(html),
        )
        return payload, source_book_provenance(card)
    except Exception:
        # Preserve the established reader fallback when direct/browser HTML is unavailable.
        return parse_datasheet(normalized_url, fetch_backend=fetch_backend), {}


def validate_target_payload(
    requested_url: str,
    payload: dict[str, object],
) -> None:
    requested_parts = wahapedia_datasheet_url_parts(requested_url)
    source = payload.get("source", {})
    source = source if isinstance(source, dict) else {}
    parsed_url = str(source.get("normalizedUrl") or source.get("url") or requested_url)
    parsed_parts = wahapedia_datasheet_url_parts(parsed_url)
    if requested_parts is None or parsed_parts != requested_parts:
        raise ValueError(
            f"Parsed source identity {parsed_parts!r} does not match requested identity "
            f"{requested_parts!r}"
        )

    quality = payload.get("quality", {})
    quality = quality if isinstance(quality, dict) else {}
    warnings = validate_payload(
        payload,
        raw_section_titles=list(quality.get("rawSectionTitles", [])),
    )
    if warnings:
        raise ValueError("Payload validation failed: " + "; ".join(warnings))


def _inventory_issue(
    *,
    output_slug: str,
    path: Path,
    error: str,
    identity_key: str = "",
    source_faction_slug: str = "",
    datasheet_slug: str = "",
) -> dict[str, object]:
    return {
        "status": "missing-baseline-export",
        "identityKey": identity_key,
        "sourceFactionSlug": source_faction_slug,
        "datasheetSlug": datasheet_slug,
        "outputSlug": output_slug,
        "path": str(path),
        "error": error,
    }


def load_baseline_inventory(
    json_root: Path,
    baseline_edition: str,
) -> dict[str, object]:
    index_paths = sorted(json_root.glob("*/index.json"))
    if not index_paths:
        raise ValueError(f"No local export bundles found in {json_root}")

    groups: dict[str, dict[str, object]] = {}
    unkeyed_issues: list[dict[str, object]] = []
    catalog_record_count = 0

    for index_path in index_paths:
        output_slug = index_path.parent.name
        try:
            indexed_records = json.loads(index_path.read_text(encoding="utf-8"))
        except Exception as error:
            unkeyed_issues.append(
                _inventory_issue(
                    output_slug=output_slug,
                    path=index_path,
                    error=f"Could not load index: {error}",
                )
            )
            continue
        if not isinstance(indexed_records, list):
            unkeyed_issues.append(
                _inventory_issue(
                    output_slug=output_slug,
                    path=index_path,
                    error="Index must contain a JSON list",
                )
            )
            continue

        for position, indexed_payload in enumerate(indexed_records):
            catalog_record_count += 1
            indexed_source = (
                indexed_payload.get("source", {})
                if isinstance(indexed_payload, dict)
                else {}
            )
            indexed_source = indexed_source if isinstance(indexed_source, dict) else {}
            indexed_url = str(
                indexed_source.get("normalizedUrl") or indexed_source.get("url") or ""
            )
            parts = wahapedia_datasheet_url_parts(indexed_url)
            if parts is None:
                unkeyed_issues.append(
                    _inventory_issue(
                        output_slug=output_slug,
                        path=index_path,
                        error=f"Index record {position} has no supported datasheet URL",
                    )
                )
                continue
            edition, source_faction_slug, datasheet_slug = parts
            identity_key = edition_neutral_source_key(
                source_faction_slug,
                datasheet_slug,
            )
            group = groups.setdefault(
                identity_key,
                {
                    "identityKey": identity_key,
                    "sourceFactionSlug": source_faction_slug,
                    "datasheetSlug": datasheet_slug,
                    "members": [],
                    "errors": [],
                },
            )
            if edition != baseline_edition:
                group["errors"].append(
                    _inventory_issue(
                        output_slug=output_slug,
                        path=index_path,
                        identity_key=identity_key,
                        source_faction_slug=source_faction_slug,
                        datasheet_slug=datasheet_slug,
                        error=(
                            f"Expected baseline edition {baseline_edition}, found {edition}"
                        ),
                    )
                )
                continue

            card_path = index_path.parent / f"{datasheet_slug}.json"
            try:
                payload = json.loads(card_path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("Per-card export must be a JSON object")
                source = payload.get("source", {})
                source = source if isinstance(source, dict) else {}
                payload_parts = wahapedia_datasheet_url_parts(
                    str(source.get("normalizedUrl") or source.get("url") or "")
                )
                if payload_parts != parts:
                    raise ValueError(
                        f"Per-card identity {payload_parts!r} does not match index identity {parts!r}"
                    )
                quality = payload.get("quality", {})
                quality = quality if isinstance(quality, dict) else {}
                warnings = validate_payload(
                    payload,
                    raw_section_titles=list(quality.get("rawSectionTitles", [])),
                )
                if warnings:
                    raise ValueError("; ".join(warnings))
                manifest_record = export_manifest_record(payload)
            except Exception as error:
                group["errors"].append(
                    _inventory_issue(
                        output_slug=output_slug,
                        path=card_path,
                        identity_key=identity_key,
                        source_faction_slug=source_faction_slug,
                        datasheet_slug=datasheet_slug,
                        error=str(error),
                    )
                )
                continue

            group["members"].append(
                {
                    "outputSlug": output_slug,
                    "path": str(card_path),
                    "name": str(payload.get("name") or ""),
                    "url": normalize_source_url(
                        str(
                            source.get("normalizedUrl")
                            or source.get("url")
                            or indexed_url
                        )
                    ),
                    "canonicalSourceId": str(
                        manifest_record.get("canonicalSourceId") or ""
                    ),
                    "sharedCoreHash": str(
                        manifest_record.get("sharedCoreHash") or ""
                    ),
                    "editionComparisonHash": edition_comparison_hash(payload),
                }
            )

    for group in groups.values():
        hashes = {
            str(member.get("sharedCoreHash") or "")
            for member in group["members"]
            if str(member.get("sharedCoreHash") or "")
        }
        if len(hashes) > 1:
            group["errors"].append(
                _inventory_issue(
                    output_slug="",
                    path=json_root,
                    identity_key=str(group["identityKey"]),
                    source_faction_slug=str(group["sourceFactionSlug"]),
                    datasheet_slug=str(group["datasheetSlug"]),
                    error="Duplicate catalog exports have different shared-core hashes",
                )
            )
        comparison_hashes = {
            str(member.get("editionComparisonHash") or "")
            for member in group["members"]
            if str(member.get("editionComparisonHash") or "")
        }
        if len(comparison_hashes) > 1:
            group["errors"].append(
                _inventory_issue(
                    output_slug="",
                    path=json_root,
                    identity_key=str(group["identityKey"]),
                    source_faction_slug=str(group["sourceFactionSlug"]),
                    datasheet_slug=str(group["datasheetSlug"]),
                    error=(
                        "Duplicate catalog exports have different "
                        "edition-comparison hashes"
                    ),
                )
            )
        group["members"] = sorted(
            group["members"],
            key=lambda member: str(member["outputSlug"]),
        )
        group["errors"] = sorted(
            group["errors"],
            key=lambda issue: (
                str(issue.get("outputSlug") or ""),
                str(issue.get("path") or ""),
                str(issue.get("error") or ""),
            ),
        )
        group["valid"] = bool(group["members"]) and not group["errors"]
        group["name"] = (
            str(group["members"][0].get("name") or "") if group["members"] else ""
        )
        group["sharedCoreHash"] = (
            str(group["members"][0].get("sharedCoreHash") or "")
            if group["valid"]
            else ""
        )
        group["editionComparisonHash"] = (
            str(group["members"][0].get("editionComparisonHash") or "")
            if group["valid"]
            else ""
        )

    inventory_fingerprint_payload = {
        "edition": baseline_edition,
        "groups": [
            {
                "identityKey": identity_key,
                "members": [
                    {
                        "outputSlug": member["outputSlug"],
                        "url": member["url"],
                        "sharedCoreHash": member["sharedCoreHash"],
                        "editionComparisonHash": member["editionComparisonHash"],
                    }
                    for member in group["members"]
                ],
                "errors": group["errors"],
            }
            for identity_key, group in sorted(groups.items())
        ],
        "unkeyedIssues": unkeyed_issues,
    }
    return {
        "groups": groups,
        "unkeyedIssues": unkeyed_issues,
        "outputSlugs": [path.parent.name for path in index_paths],
        "catalogRecordCount": catalog_record_count,
        "inventoryHash": stable_json_hash(inventory_fingerprint_payload),
    }


def _target_result(
    url: str,
    fetch_backend: str,
    fetcher: TargetFetcher,
) -> tuple[dict[str, object] | None, str | None]:
    try:
        payload, provenance = fetcher(url, fetch_backend)
        validate_target_payload(url, payload)
        manifest_record = export_manifest_record(payload)
        return (
            {
                "name": str(payload.get("name") or ""),
                "url": normalize_source_url(url),
                "canonicalSourceId": str(
                    manifest_record.get("canonicalSourceId") or ""
                ),
                "sharedCoreHash": str(
                    manifest_record.get("sharedCoreHash") or ""
                ),
                "editionComparisonHash": edition_comparison_hash(payload),
                "sourceContentHash": str(
                    manifest_record.get("sourceContentHash") or ""
                ),
                "sourceBook": provenance,
            },
            None,
        )
    except Exception as error:
        return None, str(error)


def prefetch_target_records(
    urls: list[str],
    *,
    fetch_backend: str,
    workers: int,
    fetcher: TargetFetcher = fetch_target_datasheet,
) -> dict[str, tuple[dict[str, object] | None, str | None]]:
    normalized_urls = sorted(
        {normalize_source_url(url) for url in urls if normalize_source_url(url)}
    )
    effective_workers = 1 if fetch_backend == "browser" else max(1, workers)
    results: dict[str, tuple[dict[str, object] | None, str | None]] = {}
    if not normalized_urls:
        return results

    with concurrent.futures.ThreadPoolExecutor(max_workers=effective_workers) as executor:
        futures = {
            executor.submit(
                _target_result,
                url,
                fetch_backend,
                fetcher,
            ): url
            for url in normalized_urls
        }
        progress_every = max(1, min(25, len(futures) // 20 or 1))
        for position, future in enumerate(
            concurrent.futures.as_completed(futures),
            start=1,
        ):
            url = futures[future]
            results[url] = future.result()
            _, error = results[url]
            if (
                position == 1
                or position == len(futures)
                or position % progress_every == 0
                or error
            ):
                parts = wahapedia_datasheet_url_parts(url)
                slug = parts[2] if parts else url
                print(
                    f"[edition-audit {position}/{len(futures)}] "
                    f"{'failed' if error else 'ok'} {slug}",
                    flush=True,
                )
    return results


def _baseline_fields(group: dict[str, object] | None) -> dict[str, object]:
    if not group:
        return {
            "applicableOutputSlugs": [],
            "localSources": [],
            "localSharedCoreHash": "",
            "localEditionComparisonHash": "",
        }
    members = list(group.get("members", []))
    return {
        "applicableOutputSlugs": sorted(
            {str(member["outputSlug"]) for member in members}
        ),
        "localSources": [
            {
                "outputSlug": member["outputSlug"],
                "url": member["url"],
                "canonicalSourceId": member["canonicalSourceId"],
                "sharedCoreHash": member["sharedCoreHash"],
                "editionComparisonHash": member["editionComparisonHash"],
            }
            for member in members
        ],
        "localSharedCoreHash": str(group.get("sharedCoreHash") or ""),
        "localEditionComparisonHash": str(
            group.get("editionComparisonHash") or ""
        ),
    }


def _target_fields(target: dict[str, object] | None, url: str) -> dict[str, object]:
    if not target:
        return {"targetUrl": normalize_source_url(url)}
    return {
        "targetUrl": target["url"],
        "targetCanonicalSourceId": target["canonicalSourceId"],
        "targetSharedCoreHash": target["sharedCoreHash"],
        "targetEditionComparisonHash": target["editionComparisonHash"],
        "targetSourceContentHash": target["sourceContentHash"],
        "sourceBook": target["sourceBook"],
    }


def _record_base(
    identity_key: str,
    source_faction_slug: str,
    datasheet_slug: str,
    name: str,
) -> dict[str, object]:
    return {
        "identityKey": identity_key,
        "sourceFactionSlug": source_faction_slug,
        "datasheetSlug": datasheet_slug,
        "name": name,
    }


def build_report(
    *,
    baseline_edition: str,
    target_edition: str,
    json_root: Path,
    target_sitemap_url: str,
    target_sitemap_xml: str,
    fetch_backend: str,
    workers: int,
    target_fetcher: TargetFetcher = fetch_target_datasheet,
) -> dict[str, object]:
    if baseline_edition not in SUPPORTED_WAHAPEDIA_EDITIONS:
        raise ValueError(f"Unsupported baseline edition: {baseline_edition}")
    if target_edition not in SUPPORTED_WAHAPEDIA_EDITIONS:
        raise ValueError(f"Unsupported target edition: {target_edition}")
    if baseline_edition == target_edition:
        raise ValueError("Baseline and target editions must differ")

    inventory = load_baseline_inventory(json_root, baseline_edition)
    baseline_groups = inventory["groups"]
    managed_source_factions = {
        str(group["sourceFactionSlug"]) for group in baseline_groups.values()
    }
    source_faction_outputs: dict[str, set[str]] = {}
    for group in baseline_groups.values():
        source_faction_outputs.setdefault(
            str(group["sourceFactionSlug"]),
            set(),
        ).update(
            str(member["outputSlug"]) for member in group.get("members", [])
        )

    target_manifests = manifests_from_sitemap(
        target_sitemap_xml,
        edition=target_edition,
    )
    target_by_identity: dict[str, str] = {}
    target_faction_counts: Counter[str] = Counter()
    for faction_slug, items in target_manifests.items():
        for item in items:
            url = normalize_source_url(str(item.get("href") or ""))
            parts = wahapedia_datasheet_url_parts(url)
            if parts is None:
                continue
            _, parsed_faction, datasheet_slug = parts
            identity_key = edition_neutral_source_key(
                parsed_faction,
                datasheet_slug,
            )
            target_by_identity[identity_key] = url
            target_faction_counts[faction_slug] += 1

    relevant_target = {
        identity_key: url
        for identity_key, url in target_by_identity.items()
        if str(wahapedia_datasheet_url_parts(url)[1]) in managed_source_factions
    }
    out_of_scope_counts = {
        faction_slug: count
        for faction_slug, count in sorted(target_faction_counts.items())
        if faction_slug not in managed_source_factions
    }
    target_results = prefetch_target_records(
        list(relevant_target.values()),
        fetch_backend=fetch_backend,
        workers=workers,
        fetcher=target_fetcher,
    )

    baseline_names: dict[tuple[str, str], list[str]] = {}
    for identity_key, group in baseline_groups.items():
        name_key = normalized_name(str(group.get("name") or ""))
        if name_key:
            baseline_names.setdefault(
                (str(group["sourceFactionSlug"]), name_key),
                [],
            ).append(identity_key)

    records: list[dict[str, object]] = []
    handled_baseline: set[str] = set()
    for identity_key, url in sorted(relevant_target.items()):
        parts = wahapedia_datasheet_url_parts(url)
        assert parts is not None
        _, source_faction_slug, datasheet_slug = parts
        group = baseline_groups.get(identity_key)
        if group is not None:
            handled_baseline.add(identity_key)
        target, fetch_error = target_results.get(
            url,
            (None, "Target fetch result was not produced"),
        )
        base = _record_base(
            identity_key,
            source_faction_slug,
            datasheet_slug,
            str((target or {}).get("name") or (group or {}).get("name") or ""),
        )

        if fetch_error or target is None:
            records.append(
                {
                    **base,
                    "status": "fetch-failure",
                    **_baseline_fields(group),
                    "targetUrl": url,
                    "error": fetch_error or "Target fetch result was not produced",
                }
            )
            continue
        if group is not None and not bool(group.get("valid")):
            records.append(
                {
                    **base,
                    "status": "missing-baseline-export",
                    **_baseline_fields(group),
                    **_target_fields(target, url),
                    "errors": list(group.get("errors", [])),
                }
            )
            continue
        if group is not None:
            local_hash = str(group.get("editionComparisonHash") or "")
            target_hash = str(target.get("editionComparisonHash") or "")
            records.append(
                {
                    **base,
                    "status": (
                        "target-unchanged"
                        if local_hash == target_hash
                        else "target-changed"
                    ),
                    **_baseline_fields(group),
                    **_target_fields(target, url),
                }
            )
            continue

        candidate_outputs = sorted(source_faction_outputs.get(source_faction_slug, set()))
        rename_candidates = sorted(
            baseline_names.get(
                (source_faction_slug, normalized_name(str(target["name"]))),
                [],
            )
        )
        new_fields = {
            **base,
            **_target_fields(target, url),
            "candidateOutputSlugs": candidate_outputs,
        }
        if rename_candidates:
            records.append(
                {
                    **new_fields,
                    "status": "possible-rename",
                    "possibleBaselineIdentities": rename_candidates,
                }
            )
        elif (
            source_faction_slug in FILTERED_OUTPUT_SLUGS
            or source_faction_slug not in inventory["outputSlugs"]
        ):
            records.append(
                {
                    **new_fields,
                    "status": "subset-candidate",
                    "action": "review-filtered-membership",
                }
            )
        else:
            records.append(
                {
                    **new_fields,
                    "status": "edition-added",
                    "applicableOutputSlugs": [source_faction_slug],
                }
            )

    for identity_key, group in sorted(baseline_groups.items()):
        if identity_key in handled_baseline:
            continue
        base = _record_base(
            identity_key,
            str(group["sourceFactionSlug"]),
            str(group["datasheetSlug"]),
            str(group.get("name") or ""),
        )
        if bool(group.get("valid")):
            records.append(
                {
                    **base,
                    "status": "carried-forward",
                    **_baseline_fields(group),
                    "reason": "absent-from-partial-target-sitemap",
                }
            )
        else:
            records.append(
                {
                    **base,
                    "status": "missing-baseline-export",
                    **_baseline_fields(group),
                    "errors": list(group.get("errors", [])),
                }
            )

    records = sorted(
        records,
        key=lambda record: (
            str(record["sourceFactionSlug"]),
            str(record["datasheetSlug"]),
        ),
    )
    status_counts = Counter(str(record["status"]) for record in records)
    totals = {
        "targetUnchanged": status_counts["target-unchanged"],
        "targetChanged": status_counts["target-changed"],
        "editionAdded": status_counts["edition-added"],
        "carriedForward": status_counts["carried-forward"],
        "subsetCandidates": status_counts["subset-candidate"],
        "possibleRenames": status_counts["possible-rename"],
        "missingBaselineExports": status_counts["missing-baseline-export"],
        "fetchFailures": status_counts["fetch-failure"],
        "unkeyedInventoryFailures": len(inventory["unkeyedIssues"]),
        "outOfScopeTargetCandidates": sum(out_of_scope_counts.values()),
    }
    review_statuses = {
        "target-changed",
        "edition-added",
        "subset-candidate",
        "possible-rename",
    }
    failures = [
        record
        for record in records
        if record["status"] in {"missing-baseline-export", "fetch-failure"}
    ] + list(inventory["unkeyedIssues"])
    generated_at = utc_now()
    report: dict[str, object] = {
        "reportSchemaVersion": REPORT_SCHEMA_VERSION,
        "reportKind": "wahapedia-edition-discovery",
        "generatedAt": generated_at,
        "authority": "Wahapedia",
        "supportingSources": OFFICIAL_SUPPORTING_SOURCES,
        "exportSchemaVersion": EXPORT_SCHEMA_VERSION,
        "parserVersion": PARSER_VERSION,
        "baseline": {
            "edition": baseline_edition,
            "inventoryRoot": str(json_root),
            "inventoryHash": inventory["inventoryHash"],
            "uniqueIdentityCount": len(baseline_groups),
            "catalogRecordCount": inventory["catalogRecordCount"],
        },
        "target": {
            "edition": target_edition,
            "sitemapUrl": target_sitemap_url,
            "sitemapHash": text_content_hash(target_sitemap_xml),
            "datasheetCandidateCount": len(target_by_identity),
            "managedCandidateCount": len(relevant_target),
            "managedSourceFactions": sorted(managed_source_factions),
            "factionCandidateCounts": dict(sorted(target_faction_counts.items())),
            "outOfScopeFactionCounts": out_of_scope_counts,
        },
        "inventory": {
            "sourceOfTruth": "out/json/*/index.json",
            "outputSlugs": sorted(inventory["outputSlugs"]),
            "outputSlugCount": len(inventory["outputSlugs"]),
            "uniqueLiveRequestCount": len(relevant_target),
            "workers": 1 if fetch_backend == "browser" else max(1, workers),
            "fetchBackend": fetch_backend,
        },
        "totals": totals,
        "hasReviewableUpdates": any(
            str(record["status"]) in review_statuses for record in records
        ),
        "hasReliabilityFailures": bool(failures),
        "records": records,
        "failures": failures,
    }
    fingerprint_payload = {
        key: value
        for key, value in report.items()
        if key not in {"generatedAt", "reportId", "contentFingerprint"}
    }
    report["contentFingerprint"] = stable_json_hash(fingerprint_payload)
    report["reportId"] = hashlib.sha256(
        f"{generated_at}:{report['contentFingerprint']}".encode("utf-8")
    ).hexdigest()[:20]
    return report


def write_report(report: dict[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def print_summary(report: dict[str, object], path: Path) -> None:
    totals = report["totals"]
    baseline = report["baseline"]
    target = report["target"]
    print("Wahapedia cross-edition discovery audit")
    print(f"Report: {path}")
    print(f"Report ID: {report['reportId']}")
    print(
        f"Baseline: {baseline['edition']} "
        f"({baseline['uniqueIdentityCount']} unique identities, "
        f"{baseline['catalogRecordCount']} catalog records)"
    )
    print(
        f"Target: {target['edition']} "
        f"({target['managedCandidateCount']} managed candidates, "
        f"{totals['outOfScopeTargetCandidates']} out of scope)"
    )
    print(
        "Totals: "
        f"targetChanged={totals['targetChanged']} "
        f"targetUnchanged={totals['targetUnchanged']} "
        f"editionAdded={totals['editionAdded']} "
        f"subsetCandidates={totals['subsetCandidates']} "
        f"possibleRenames={totals['possibleRenames']} "
        f"carriedForward={totals['carriedForward']} "
        f"missingBaselineExports={totals['missingBaselineExports']} "
        f"fetchFailures={totals['fetchFailures']}"
    )


def report_exit_code(report: dict[str, object]) -> int:
    if report.get("hasReliabilityFailures"):
        return 2
    return 1 if report.get("hasReviewableUpdates") else 0


def default_target_sitemap_url(target_edition: str) -> str:
    return sitemap_url_for_edition(target_edition)
