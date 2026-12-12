![screenshot](./docs/assets/img/screenshot.png)

## Overview

> A web scrapping tool that allows you to collect data cards from the Wahapedia website.

Wahapedia data cards collector is a web scrapping tool that allows you to collect data cards from the [Wahapedia website](https://wahapedia.ru/). The tool is written in Python and uses the [Selenium](https://www.selenium.dev/) library to automate the process of collecting data cards.

## Getting Started

- [Overview](#overview)
- [Getting Started](#getting-started)
  - [Documentation](#documentation)
  - [Setting up](#setting-up)
    - [Prerequisites](#prerequisites)
    - [Install](#install)
    - [Build \& Run](#build--run)
    - [Usage](#usage)
  - [Future improvements](#future-improvements)
  - [Contributing](#contributing)
  - [License](#license)

### Documentation

Under the `src` directory, you will find the following files:

- `scraper.py`: Contains the `WebScraper` class that allows you to fetch the data cards from the Wahapedia website.
- `utils.py`: Contains the `Utils` class that adds functionalities functions to the web scraper.
- `__main__.py`: Contains the main function that allows you to run the tool using the command `python src`.

The code has been typed and documented inlined, so you can check the code for more information. You can also [open an issue](https://github.com/MorganKryze/Wahapedia-data-cards-collector/issues) regarding any inquiries you may have.

Once you setup the tool locally, an `/out` directory will be created. This directory will contain the following folders:

- `factions`: Contains the data cards fetched from the Wahapedia website.
- `source`: Contains the `index.json` file that lists all the factions and cards to fetch (and the `temp.json` when a job has not been completed).

### Setting up

#### Prerequisites

- Python 3.11 or higher (required by Pillow 13)
- Git
- Firefox

> [!NOTE]
> The tool uses Firefox as the default browser to run the web scrapping process. You can change the browser by modifying the `src/scraper.py` file:
>
> ```python
> # src/scraper.py
> 1 from selenium.webdriver import FirefoxOptions as Options, Firefox as Browser
> 2 ...
> ```

#### Install

Clone the repository:

```bash
git clone https://github.com/MorganKryze/Wahapedia-data-cards-collector.git
```

You may move to the project directory if you intend to run the tool:

```bash
cd Wahapedia-data-cards-collector
```

#### Build & Run

First we need to create a virtual environment:

```bash
python -m venv wahapedia
```

Then we need to activate the virtual environment:

```bash
source wahapedia/bin/activate
```

Then we need to install the dependencies:

```bash
pip install -r requirements.txt
```

Then we need to run the tool:

```bash
python src
```

#### Usage

The tool is only designed to:

- Create or update an index file (index.json) that lists all the factions and cards to fetch.
- Fetch the data cards from the Wahapedia website for all factions.
- Fetch the data cards from the Wahapedia website for a specific faction.
- Export a datasheet page into structured JSON that can be rendered in other formats.

> [!NOTE]
> The tool will create a `temp.json` file in the `/out/source` directory if a job has not been completed that will be used to resume the job. You can delete this file if you want to start a new job.

![demo](./docs/assets/img/demo.gif)

#### Exporting JSON

The screenshot captures are useful for archival, but Wahapedia datasheets are also present as HTML. The repository now includes a parser that exports those pages into JSON so you can build alternate renderers.

Export a single datasheet:

```bash
python scripts/export_datasheet_json.py \
  --url http://wahapedia.ru/wh40k10ed/factions/aeldari/Avatar-of-Khaine
```

Export every datasheet listed in an existing faction manifest:

```bash
python scripts/export_datasheet_json.py --output-slug aeldari
```

That writes per-card JSON files under `out/json/<faction>/` plus an `index.json` bundle for the faction.

For canonical Wahapedia factions, you can refresh the source manifest directly from the live sitemap instead of generating it through Selenium first:

```bash
python scripts/build_sitemap_manifests.py --output-slug aeldari
```

That updates `out/source/aeldari-links.json` in the same format the exporter already consumes. This v1 sitemap flow is canonical-only. Filtered subset manifests such as `space-wolves`, `ultramarines`, and `dark-angels` still rely on the browser-based capture flow.

You can also render a simple HTML example from one of those JSON files:

```bash
python scripts/render_card_html.py \
  --json out/json/aeldari/Avatar-of-Khaine.json
```

Validate exports across one or more manifests and write a report:

```bash
python scripts/validate_datasheet_exports.py --workers 6
```

That writes a report to `out/validation/datasheet-export-report.json` with per-faction failures and warning records.

#### Checking For Updated Datacards

Audit every locally exported datacard against live Wahapedia:

```bash
python scripts/refresh_wahapedia_cards.py check \
  --report-path out/validation/wahapedia-update-report.json
```

The check treats `out/json/*/index.json` as the complete local inventory, including
factions whose link manifest is missing. It fetches each unique Wahapedia source
once, compares normalized `sharedCoreHash` values, and reports added, changed,
removed, missing, and failed records. Exit code `0` means there is nothing
refreshable, `1` means added or changed cards need review, and `2` means the
audit was incomplete.

To audit the partial 11th-edition rollout without changing the 10th-edition
baseline, run:

```bash
python scripts/refresh_wahapedia_cards.py check-edition \
  --baseline-edition wh40k10ed \
  --target-edition wh40k11ed \
  --report-path out/validation/wahapedia-11th-discovery-report.json
```

This command treats the 11th-edition sitemap as an overlay. Matching cards are
content-compared, new cards in managed source factions are reported for review,
and local cards absent from the partial sitemap are marked `carried-forward`
rather than removed. Target cards from factions this repository does not manage
are counted by faction but are not fetched. The command is audit-only: the
existing production `apply` command rejects its report and no JSON, PNG,
manifest, or builder data is changed.

After reviewing a cross-edition report, pull its changed and added JSON/PNG
pairs into a separate complete edition overlay:

```bash
.venv/bin/python scripts/refresh_wahapedia_cards.py apply-edition \
  --report-path out/validation/wahapedia-11th-discovery-report.json \
  --edition-root out/editions/wh40k11ed
```

`apply-edition` copies the current baseline into staging, re-fetches and
revalidates every reviewed target payload, and captures a fresh selected-card
PNG. It promotes the overlay only when every JSON and PNG succeeds. Direct
changes are written under `json/` and `factions/`; uncertain filtered-subfaction
additions are retained under `candidates/` without being assigned to a catalog.
The command does not modify the current `out/json`, `out/factions`, builder, or
published documentation data.

To pull every datasheet published on the target edition route, including
factions not managed by the current production catalogs, run:

```bash
.venv/bin/python scripts/refresh_wahapedia_cards.py pull-edition \
  --target-edition wh40k11ed \
  --scope all \
  --output-root out/editions/wh40k11ed/native \
  --screenshot-backend browser \
  --workers 8 \
  --resume
```

The native pull refreshes the sitemap, validates every datasheet-shaped page,
and captures one JSON/PNG pair per exact source URL. Completed JSON and PNG
files are checkpointed under `out/refresh-staging/`, so an interrupted browser
run can continue with `--resume`. The final native directory is promoted only
after its sitemap URLs, JSON identities, PNG readability, and exact file counts
all reconcile.

Build and publish the selectable transition dataset after a successful native
pull:

```bash
python scripts/build_transition_builder.py
```

This command deterministically composes a target-first dataset. A matching
11th-edition identity replaces its 10th-edition baseline card, a local card not
yet present on the 11th route is carried forward from 10th, and a new
11th-edition faction/card is added when catalog membership is unambiguous.
Filtered-subfaction additions that cannot be assigned safely are retained as
review candidates and are not exposed to the builder.

The generated composite and intermediate builder directories under
`out/editions/<edition>/` are intentionally ignored because they are
reproducible. The reviewed native snapshot remains the source of truth, while
the static app receives compact published catalogs under
`docs/builder/data-11-transition/` and native PNGs under
`docs/builder/data-11-native-cards/`.

After reviewing the report, stage and apply every approved added or changed card:

```bash
python scripts/refresh_wahapedia_cards.py apply \
  --report-path out/validation/wahapedia-update-report.json
```

Exclude individual records when needed:

```bash
python scripts/refresh_wahapedia_cards.py apply \
  --report-path out/validation/wahapedia-update-report.json \
  --exclude space-marines:Example-Datasheet
```

Apply revalidates the report and current live hash, stages JSON and source PNGs,
runs export and builder validation, and promotes the result only after every
selected card succeeds. Cards removed upstream remain preserved and visible in
future reports. Failed staging diagnostics remain under `out/refresh-staging/`.

#### Builder Catalogs And Static App

The repo can also derive roster-oriented builder catalogs from the exported datasheet JSON and serve a static army builder UI from `docs/builder/`.

Build the builder catalogs from the current `out/json` exports:

```bash
python scripts/build_builder_catalog.py --clean
```

Run the non-mutating regression check if you want to verify that catalog counts still match `out/json` and that the current warning baseline has not regressed:

```bash
python scripts/check_builder_regressions.py
```

That writes:

- `out/builder/manifest.json`
- `out/builder/catalogs/<faction>.json`
- `out/builder/reports/build-report.json`
- `docs/builder/data/manifest.json`
- `docs/builder/data/catalogs/<faction>.json`

The `docs/builder/data/` copy exists so the static app can work when only `docs/` is being hosted.

If you want a single wrapper that can refresh exports first and then rebuild the builder catalogs:

```bash
python scripts/build_builder_site.py --clean
```

You can optionally refresh one or more factions before building:

```bash
python scripts/build_builder_site.py \
  --refresh-sitemap-manifest aeldari \
  --export-output-slug aeldari \
  --export-output-slug adeptus-custodes \
  --clean
```

When direct Wahapedia requests are unreliable, use the auto fetch backend. It probes direct requests first, falls back to browser fetching, and can use a reader-proxy fallback for the structured JSON import when the site resets the local connection:

```bash
python scripts/build_builder_site.py \
  --fetch-backend auto \
  --refresh-sitemap-manifest imperial-knights \
  --export-output-slug imperial-knights \
  --export-faction-rules imperial-knights \
  --build-faction imperial-knights
```

Repeat that command with `chaos-knights` for Chaos Knights. If live Wahapedia screenshot capture is unavailable, render local PNG source cards from the exported JSON and rebuild the full builder data:

```bash
python scripts/render_datasheet_pngs.py --output-slug imperial-knights
python scripts/render_datasheet_pngs.py --output-slug chaos-knights
python scripts/build_builder_catalog.py
```

To capture live Wahapedia DOM screenshots when local Firefox cannot load Wahapedia directly, use the Jina Reader-backed capture path. It reads the existing `out/source/<slug>-links.json` manifest, requests a full-page browser `pageshot`, crops it to the datasheet card, and writes PNGs to `out/factions/<slug>/`:

```bash
python scripts/capture_wahapedia_dom_screenshots.py \
  --output-slug imperial-knights \
  --card-slug Canis-Rex \
  --raw-dir out/raw-dom/imperial-knights
```

For a full retry after a partial capture, preserve already-captured cards and keep the slower default delay:

```bash
python scripts/capture_wahapedia_dom_screenshots.py \
  --output-slug imperial-knights \
  --raw-dir out/raw-dom/imperial-knights \
  --skip-existing
```

Jina may temporarily return HTTP 451 if Wahapedia rate-limits anonymous proxy access. The script records those failures in `out/source/<slug>-dom-screenshot-failures.json` and stops on the first temporary block; wait for the reported cooldown before retrying a full faction.

Serve the repo over HTTP and open the builder:

```bash
python -m http.server 8000
```

Then visit:

- `http://127.0.0.1:8000/docs/builder/index.html`

The builder starts with the stable 10th-edition dataset and lets the user switch
to **11th Edition Transition**. In transition mode each unit is resolved
independently: native 11th cards take precedence and 10th cards remain available
as carried-forward fallbacks. Unit badges and the faction summary state which
edition supplied each card. Faction rules remain explicitly marked as
carried-forward from 10th until native 11th rules are imported.

The dataset choice is stored locally. Saved rosters record the selected dataset
and a stable catalog fingerprint; loading a roster against different or changed
data opens the existing review flow instead of silently treating it as current.
The builder otherwise works as before: browse a faction catalog, add units,
choose points/config options, total the roster, and print the rendered
datacards.

The static builder now also:

- shows per-unit support badges (`Ready`, `Partial`, `Needs repair`) plus a faction-level data confidence summary
- exposes scan-friendly catalog filters for support level, role, points band, Characters, Transports, and Epic Heroes
- keeps roster rows compact and moves most editing into a focused unit editor panel with a live loadout summary
- persists the active roster in browser storage, sorts saves newest first, supports JSON import/export, and can clean duplicate saved rosters
- stores builder compatibility metadata with each roster and opens an explicit repair flow when older saves no longer match the current catalog
- supports additive point upgrades where the catalog exposes them, and can render structured wargear selections where those options have been normalized

Saved rosters only store roster metadata plus unit/config references; they do not embed faction catalog data.

The generated builder report now tracks both end-user support coverage and parser warning buckets. The current generated manifest reports:

- `1431` ready units
- `85` partial units
- `78` configured-only preview units because a source datasheet image is missing
- `0` units with missing exported stats
- `1` unit with manual selection labels
- `6` units whose wargear still requires manual interpretation

`python scripts/check_builder_regressions.py` currently expects:

- `0` missing-stat units
- `1` manual-selection unit
- `6` manual-wargear units

Missing source images are treated as preview-quality gaps rather than roster-blocking failures.

Officio Assassinorum is represented as a 4-unit subset in the builder; its detachment and faction rules are exported separately under `imperial-agents`.

Run the builder-focused tests locally with:

```bash
python -m pytest \
  tests/test_build_sitemap_manifests.py \
  tests/test_export_datasheet_json.py

python -m unittest \
  tests.test_builder_catalog \
  tests.test_build_sitemap_manifests \
  tests.test_export_datasheet_json \
  tests.test_export_faction_rules \
  tests.test_builder_browser_smoke

node --test \
  tests/test_builder_app.js \
  tests/test_builder_roster_store.js \
  tests/test_builder_card_renderer.js
```

A GitHub Actions workflow in `.github/workflows/ci.yml` runs the same builder checks, rebuilds catalogs in a temp directory, and smoke-tests the browser flows with Selenium + headless Chrome.

> [!IMPORTANT]
> Do not open `docs/builder/index.html` directly from disk with `file://`. The app uses `fetch`, so it must be served over HTTP.

### Future improvements

- Builder backlog: [docs/builder/BACKLOG.md](./docs/builder/BACKLOG.md)
- Move to an api-based solution.

### Contributing

If you want to contribute to the project, you can follow the steps described in the [CONTRIBUTING](./.github/CONTRIBUTING) file.

### License

This project is licensed under the MIT License - see the [LICENSE.md](LICENSE) file for details.

> [!WARNING]
> This project does not aim to appropriate the content of the [Wahapedia website](https://wahapedia.ru/), but to provide a tool to collect public data cards for personal use only. The owner of this repository will not be held responsible for the use of the data collected by this tool.
