import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from datasheet_schema import (
        edition_neutral_source_key_from_url,
        stable_json_hash,
    )
    from export_datasheet_json import (
        load_existing_faction_bundle,
        write_export_manifest,
    )
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from datasheet_schema import (
        edition_neutral_source_key_from_url,
        stable_json_hash,
    )
    from export_datasheet_json import (
        load_existing_faction_bundle,
        write_export_manifest,
    )


ROOT = Path(__file__).resolve().parents[1]
COMPOSITION_SCHEMA_VERSION = 1


class CompositionError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def resolve_repo_path(value: str | Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def source_url(payload: dict[str, object]) -> str:
    source = payload.get("source", {})
    source = source if isinstance(source, dict) else {}
    return str(source.get("normalizedUrl") or source.get("url") or "")


def source_faction(payload: dict[str, object]) -> str:
    source = payload.get("source", {})
    source = source if isinstance(source, dict) else {}
    return str(source.get("faction_slug") or "").strip()


def datasheet_slug(payload: dict[str, object]) -> str:
    source = payload.get("source", {})
    source = source if isinstance(source, dict) else {}
    return str(source.get("datasheet_slug") or "").strip()


def load_baseline_records(
    json_root: Path,
) -> tuple[list[dict[str, object]], dict[str, set[str]]]:
    records: list[dict[str, object]] = []
    source_outputs: dict[str, set[str]] = {}
    for index_path in sorted(json_root.glob("*/index.json")):
        output_slug = index_path.parent.name
        payloads = json.loads(index_path.read_text(encoding="utf-8"))
        if not isinstance(payloads, list):
            raise CompositionError(f"Baseline index must be a list: {index_path}")
        for payload in payloads:
            if not isinstance(payload, dict):
                raise CompositionError(f"Invalid baseline payload in {index_path}")
            identity_key = edition_neutral_source_key_from_url(source_url(payload))
            slug = datasheet_slug(payload)
            faction = source_faction(payload)
            if not identity_key or not slug or not faction:
                raise CompositionError(
                    f"Baseline payload lacks an edition-neutral identity: {index_path}"
                )
            records.append(
                {
                    "outputSlug": output_slug,
                    "datasheetSlug": slug,
                    "sourceFactionSlug": faction,
                    "identityKey": identity_key,
                    "payload": payload,
                }
            )
            source_outputs.setdefault(faction, set()).add(output_slug)
    return records, source_outputs


def load_native_records(
    native_root: Path,
) -> tuple[dict[str, dict[str, object]], dict[str, object]]:
    manifest_path = native_root / "native-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    native_records: dict[str, dict[str, object]] = {}
    for record in manifest.get("records", []):
        url = str(record.get("url") or "")
        identity_key = edition_neutral_source_key_from_url(url)
        if not identity_key:
            raise CompositionError(f"Native record lacks an identity: {record}")
        if identity_key in native_records:
            raise CompositionError(f"Duplicate native identity: {identity_key}")
        payload_path = native_root / str(record["jsonPath"])
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        native_records[identity_key] = {
            **record,
            "identityKey": identity_key,
            "payload": payload,
            "payloadPath": payload_path,
            "pngPath": native_root / str(record["pngPath"]),
        }
    if len(native_records) != int(manifest.get("nativeCardCount", 0)):
        raise CompositionError("Native manifest count does not match its records.")
    return native_records, manifest


def annotate_payload(
    payload: dict[str, object],
    *,
    output_slug: str,
    identity_key: str,
    effective_edition: str,
    edition_status: str,
    baseline_url: str | None,
    native_url: str | None,
    native_sitemap_hash: str,
) -> dict[str, object]:
    cloned = json.loads(json.dumps(payload))
    cloned.setdefault("source", {})["output_slug"] = output_slug
    cloned["editionMetadata"] = {
        "identityKey": identity_key,
        "effectiveEdition": effective_edition,
        "editionStatus": edition_status,
        "baselineUrl": baseline_url,
        "nativeUrl": native_url,
        "nativeSitemapHash": native_sitemap_hash,
    }
    return cloned


def copy_optional_png(source: Path, destination: Path) -> bool:
    if not source.exists():
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return True


def write_payload(
    json_root: Path,
    output_slug: str,
    slug: str,
    payload: dict[str, object],
) -> None:
    destination = json_root / output_slug / f"{slug}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def build_composite(
    *,
    baseline_json_root: Path,
    baseline_cards_root: Path,
    native_root: Path,
    output_root: Path,
    enforce_snapshot_counts: bool = True,
) -> dict[str, object]:
    baseline_records, source_outputs = load_baseline_records(baseline_json_root)
    native_records, native_manifest = load_native_records(native_root)
    native_sitemap_hash = str(native_manifest.get("sitemapHash") or "")
    stage_root = output_root.with_name(f".{output_root.name}-staging")
    if stage_root.exists():
        shutil.rmtree(stage_root)
    stage_json_root = stage_root / "json"
    stage_cards_root = stage_root / "factions"
    candidate_root = stage_root / "candidates"

    used_native_identities: set[str] = set()
    usable_identities: set[str] = set()
    composition_records: list[dict[str, object]] = []
    missing_images: list[dict[str, str]] = []

    for baseline in baseline_records:
        identity_key = str(baseline["identityKey"])
        output_slug = str(baseline["outputSlug"])
        slug = str(baseline["datasheetSlug"])
        baseline_payload = baseline["payload"]
        native = native_records.get(identity_key)
        if native:
            used_native_identities.add(identity_key)
            selected_payload = native["payload"]
            status = "native-target"
            effective_edition = str(native_manifest["targetEdition"])
            png_source = Path(native["pngPath"])
            native_url = str(native["url"])
        else:
            selected_payload = baseline_payload
            status = "carried-forward"
            effective_edition = "wh40k10ed"
            png_source = baseline_cards_root / output_slug / f"{slug}.png"
            native_url = None
        annotated = annotate_payload(
            selected_payload,
            output_slug=output_slug,
            identity_key=identity_key,
            effective_edition=effective_edition,
            edition_status=status,
            baseline_url=source_url(baseline_payload),
            native_url=native_url,
            native_sitemap_hash=native_sitemap_hash,
        )
        write_payload(stage_json_root, output_slug, slug, annotated)
        if not copy_optional_png(
            png_source,
            stage_cards_root / output_slug / f"{slug}.png",
        ):
            missing_images.append(
                {"outputSlug": output_slug, "datasheetSlug": slug}
            )
        usable_identities.add(identity_key)
        composition_records.append(
            {
                "outputSlug": output_slug,
                "datasheetSlug": slug,
                "identityKey": identity_key,
                "editionStatus": status,
                "effectiveEdition": effective_edition,
            }
        )

    candidates: list[dict[str, object]] = []
    for identity_key, native in sorted(native_records.items()):
        if identity_key in used_native_identities:
            continue
        faction = str(native["sourceFactionSlug"])
        slug = str(native["datasheetSlug"])
        outputs = source_outputs.get(faction, set())
        direct_output = (
            faction
            if not outputs or outputs == {faction}
            else ""
        )
        if not direct_output:
            candidate_payload = annotate_payload(
                native["payload"],
                output_slug=faction,
                identity_key=identity_key,
                effective_edition=str(native_manifest["targetEdition"]),
                edition_status="membership-candidate",
                baseline_url=None,
                native_url=str(native["url"]),
                native_sitemap_hash=native_sitemap_hash,
            )
            write_payload(candidate_root / "json", faction, slug, candidate_payload)
            copy_optional_png(
                Path(native["pngPath"]),
                candidate_root / "factions" / faction / f"{slug}.png",
            )
            candidates.append(
                {
                    "identityKey": identity_key,
                    "sourceFactionSlug": faction,
                    "datasheetSlug": slug,
                    "candidateOutputSlugs": sorted(outputs),
                    "reason": "filtered-membership-requires-review",
                }
            )
            continue

        annotated = annotate_payload(
            native["payload"],
            output_slug=direct_output,
            identity_key=identity_key,
            effective_edition=str(native_manifest["targetEdition"]),
            edition_status="native-added",
            baseline_url=None,
            native_url=str(native["url"]),
            native_sitemap_hash=native_sitemap_hash,
        )
        write_payload(stage_json_root, direct_output, slug, annotated)
        if not copy_optional_png(
            Path(native["pngPath"]),
            stage_cards_root / direct_output / f"{slug}.png",
        ):
            missing_images.append(
                {"outputSlug": direct_output, "datasheetSlug": slug}
            )
        usable_identities.add(identity_key)
        composition_records.append(
            {
                "outputSlug": direct_output,
                "datasheetSlug": slug,
                "identityKey": identity_key,
                "editionStatus": "native-added",
                "effectiveEdition": str(native_manifest["targetEdition"]),
            }
        )

    for faction_dir in sorted(path for path in stage_json_root.iterdir() if path.is_dir()):
        bundle = load_existing_faction_bundle(faction_dir)
        (faction_dir / "index.json").write_text(
            json.dumps(bundle, indent=2),
            encoding="utf-8",
        )
    write_export_manifest(stage_json_root)

    counts: dict[str, int] = {}
    for record in composition_records:
        status = str(record["editionStatus"])
        counts[status] = counts.get(status, 0) + 1
    fingerprint_payload = {
        "schemaVersion": COMPOSITION_SCHEMA_VERSION,
        "baselineManifest": json.loads(
            (baseline_json_root / "export-manifest.json").read_text(encoding="utf-8")
        ).get("records", []),
        "nativeSitemapHash": native_sitemap_hash,
        "records": composition_records,
        "candidates": candidates,
    }
    manifest = {
        "compositionSchemaVersion": COMPOSITION_SCHEMA_VERSION,
        "generatedAt": utc_now(),
        "datasetId": "wh40k11ed-transition",
        "datasetLabel": "11th Edition Transition",
        "baselineEdition": "wh40k10ed",
        "targetEdition": native_manifest["targetEdition"],
        "nativeSitemapHash": native_sitemap_hash,
        "compositionFingerprint": stable_json_hash(fingerprint_payload),
        "catalogRecordCount": len(composition_records),
        "usableIdentityCount": len(usable_identities),
        "outputCatalogCount": len(
            {str(record["outputSlug"]) for record in composition_records}
        ),
        "statusCounts": dict(sorted(counts.items())),
        "candidateCount": len(candidates),
        "candidates": candidates,
        "missingImageCount": len(missing_images),
        "missingImages": missing_images,
        "rules": {
            "effectiveEdition": "wh40k10ed",
            "editionStatus": "carried-forward",
        },
        "records": composition_records,
    }
    (stage_root / "composition-manifest.json").write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8",
    )

    expected = {
        "catalogRecordCount": 1759,
        "usableIdentityCount": 1140,
        "outputCatalogCount": 22,
        "candidateCount": 1,
        "native-target": 97,
        "native-added": 235,
        "carried-forward": 1427,
    }
    actual = {
        "catalogRecordCount": manifest["catalogRecordCount"],
        "usableIdentityCount": manifest["usableIdentityCount"],
        "outputCatalogCount": manifest["outputCatalogCount"],
        "candidateCount": manifest["candidateCount"],
        **manifest["statusCounts"],
    }
    mismatches = [
        f"{key}: expected {value}, got {actual.get(key)}"
        for key, value in expected.items()
        if actual.get(key) != value
    ]
    if enforce_snapshot_counts and mismatches:
        raise CompositionError("Composition acceptance counts failed: " + "; ".join(mismatches))

    if output_root.exists():
        backup_root = output_root.with_name(f".{output_root.name}-previous")
        if backup_root.exists():
            shutil.rmtree(backup_root)
        output_root.rename(backup_root)
        try:
            stage_root.rename(output_root)
        except Exception:
            backup_root.rename(output_root)
            raise
        shutil.rmtree(backup_root)
    else:
        stage_root.rename(output_root)
    return manifest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compose a target-first transition dataset with baseline fallback."
    )
    parser.add_argument("--baseline-json-root", default="out/json")
    parser.add_argument("--baseline-cards-root", default="out/factions")
    parser.add_argument(
        "--native-root",
        default="out/editions/wh40k11ed/native",
    )
    parser.add_argument(
        "--output-root",
        default="out/editions/wh40k11ed/composite",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    manifest = build_composite(
        baseline_json_root=resolve_repo_path(args.baseline_json_root),
        baseline_cards_root=resolve_repo_path(args.baseline_cards_root),
        native_root=resolve_repo_path(args.native_root),
        output_root=resolve_repo_path(args.output_root),
    )
    print(
        f"Composed {manifest['catalogRecordCount']} records across "
        f"{manifest['outputCatalogCount']} catalogs into "
        f"{resolve_repo_path(args.output_root)}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
