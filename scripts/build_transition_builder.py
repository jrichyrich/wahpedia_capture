import argparse
import shutil
import sys
from pathlib import Path

try:
    from build_builder_catalog import build_all, publish_docs_data
    from compose_edition_dataset import build_composite
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from build_builder_catalog import build_all, publish_docs_data
    from compose_edition_dataset import build_composite


ROOT = Path(__file__).resolve().parents[1]


def resolve_repo_path(value: str | Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compose and publish the selectable 11th-edition transition builder."
    )
    parser.add_argument("--baseline-json-root", default="out/json")
    parser.add_argument("--baseline-cards-root", default="out/factions")
    parser.add_argument("--native-root", default="out/editions/wh40k11ed/native")
    parser.add_argument("--composite-root", default="out/editions/wh40k11ed/composite")
    parser.add_argument("--builder-root", default="out/editions/wh40k11ed/builder")
    parser.add_argument("--docs-data-root", default="docs/builder/data-11-transition")
    parser.add_argument("--docs-native-cards-root", default="docs/builder/data-11-native-cards")
    parser.add_argument("--faction-rules-root", default="out/faction_rules")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    baseline_json_root = resolve_repo_path(args.baseline_json_root)
    baseline_cards_root = resolve_repo_path(args.baseline_cards_root)
    native_root = resolve_repo_path(args.native_root)
    composite_root = resolve_repo_path(args.composite_root)
    builder_root = resolve_repo_path(args.builder_root)
    docs_data_root = resolve_repo_path(args.docs_data_root)
    docs_native_cards_root = resolve_repo_path(args.docs_native_cards_root)
    faction_rules_root = resolve_repo_path(args.faction_rules_root)

    composition = build_composite(
        baseline_json_root=baseline_json_root,
        baseline_cards_root=baseline_cards_root,
        native_root=native_root,
        output_root=composite_root,
    )
    builder = build_all(
        source_root=composite_root / "json",
        output_root=builder_root,
        clean=True,
        source_cards_root=composite_root / "factions",
        faction_rules_root=faction_rules_root,
    )
    publish_docs_data(builder_root, docs_data_root)
    if docs_native_cards_root.exists():
        shutil.rmtree(docs_native_cards_root)
    shutil.copytree(native_root / "factions", docs_native_cards_root)

    totals = builder["report"]["totals"]
    print(
        f"Published {totals['unitCount']} transition units across "
        f"{totals['factionCount']} factions; "
        f"{composition['statusCounts']['native-target'] + composition['statusCounts']['native-added']} "
        "catalog records use native target cards."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
