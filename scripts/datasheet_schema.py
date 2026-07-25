import hashlib
import json
from urllib.parse import urlsplit, urlunsplit


EXPORT_SCHEMA_VERSION = 1
PARSER_VERSION = "2026-03-20-builder-fidelity-v2"
SUPPORTED_WAHAPEDIA_EDITIONS = frozenset({"wh40k10ed", "wh40k11ed"})


def normalize_source_url(url: str) -> str:
    value = (url or "").strip()
    if not value:
        return ""
    parts = urlsplit(value)
    scheme = "http" if parts.scheme in {"http", "https"} else (parts.scheme or "http")
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, netloc, path, "", ""))


def canonical_source_id(url: str) -> str:
    normalized = normalize_source_url(url)
    if not normalized:
        return ""
    digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()
    return f"wahapedia:{digest}"


def wahapedia_datasheet_url_parts(url: str) -> tuple[str, str, str] | None:
    """Return (edition, faction slug, datasheet slug) for a supported card URL."""
    normalized = normalize_source_url(url)
    if not normalized:
        return None
    parts = urlsplit(normalized)
    if parts.netloc not in {"wahapedia.ru", "www.wahapedia.ru"}:
        return None
    path_parts = [part for part in parts.path.split("/") if part]
    if len(path_parts) != 4 or path_parts[1] != "factions":
        return None
    edition, _, faction_slug, datasheet_slug = path_parts
    if edition not in SUPPORTED_WAHAPEDIA_EDITIONS:
        return None
    if not faction_slug or not datasheet_slug:
        return None
    return edition, faction_slug, datasheet_slug


def edition_neutral_source_key(faction_slug: str, datasheet_slug: str) -> str:
    faction = (faction_slug or "").strip()
    datasheet = (datasheet_slug or "").strip()
    if not faction or not datasheet:
        return ""
    return f"wahapedia:{faction}:{datasheet}"


def edition_neutral_source_key_from_url(url: str) -> str:
    parts = wahapedia_datasheet_url_parts(url)
    if parts is None:
        return ""
    _, faction_slug, datasheet_slug = parts
    return edition_neutral_source_key(faction_slug, datasheet_slug)


def text_content_hash(value: str) -> str:
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()


def stable_json_hash(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def exported_section_titles(payload: dict[str, object]) -> list[str]:
    titles = []
    for section in payload.get("sections", []):
        title = str(section.get("title", "")).strip()
        if title:
            titles.append(title)
    return titles


def missing_expected_sections(raw_titles: list[str], exported_titles: list[str]) -> list[str]:
    exported = set(exported_titles)
    return [title for title in raw_titles if title not in exported]


def default_quality(
    raw_titles: list[str],
    exported_titles_list: list[str],
    warnings: list[str] | None = None,
) -> dict[str, object]:
    normalized_raw_titles = list(dict.fromkeys(title for title in raw_titles if str(title).strip()))
    normalized_exported_titles = list(
        dict.fromkeys(title for title in exported_titles_list if str(title).strip())
    )
    warning_list: list[str] = []
    for warning in warnings or []:
        if warning not in warning_list:
            warning_list.append(warning)
    missing = missing_expected_sections(normalized_raw_titles, normalized_exported_titles)
    for title in missing:
        warning = f"section-missing:{title}"
        if warning not in warning_list:
            warning_list.append(warning)
    return {
        "rawSectionTitles": normalized_raw_titles,
        "exportedSectionTitles": normalized_exported_titles,
        "missingExpectedSections": missing,
        "warnings": warning_list,
    }


def shared_core_payload(payload: dict[str, object]) -> dict[str, object]:
    return {
        "name": payload.get("name"),
        "base_size": payload.get("base_size"),
        "characteristics": payload.get("characteristics"),
        "weapons": payload.get("weapons"),
        "abilities": payload.get("abilities"),
        "sections": payload.get("sections"),
        "unit_composition": payload.get("unit_composition"),
        "keywords": payload.get("keywords"),
        "faction_keywords": payload.get("faction_keywords"),
    }


def shared_core_hash(payload: dict[str, object]) -> str:
    return stable_json_hash(shared_core_payload(payload))


def export_manifest_record(payload: dict[str, object]) -> dict[str, object]:
    source = payload.get("source", {}) if isinstance(payload, dict) else {}
    quality = payload.get("quality", {}) if isinstance(payload, dict) else {}
    return {
        "outputSlug": source.get("output_slug"),
        "datasheetSlug": source.get("datasheet_slug"),
        "canonicalSourceId": source.get("canonicalSourceId"),
        "normalizedSourceUrl": source.get("normalizedUrl"),
        "exportSchemaVersion": payload.get("exportSchemaVersion"),
        "parserVersion": payload.get("parserVersion"),
        "sourceContentHash": source.get("contentHash"),
        "sharedCoreHash": shared_core_hash(payload),
        "exportedSectionTitles": quality.get("exportedSectionTitles", []),
        "quality": quality,
    }
