# Modular Talent Simulator

A static, zero-dependency talent tree simulator and visual editor driven by standalone JSON presets, paired with a local Python sync script for keeping *Warhammer 40,000: Darktide* class trees up to date.

## Features

* **Data-Driven Presets:** Trees live as standalone JSON files under `site/presets/` (`index.json` manifest), separating engine code from game data.
* **Compact Share Codes & Links:** Bit-packed `presetId:base64[~gear]` build codes and URL hash sharing (`#code`).
* **Optional Loadout Selector:** Presets defining `loadoutSlots` display per-slot weapon dropdowns that persist in drafts, saved builds, and share codes.
* **Local Persistence:** Automatically preserves active drafts when switching presets and supports named local build slots via `localStorage`.
* **Built-In Visual Editor:** Drag to reposition nodes, swap talent data without rewiring edges, add/delete nodes, toggle edges or mutual exclusions, and export clean JSON.
* **Navigation & Inspection:** Pan/zoom canvas (`Fit`, `100%`, `Top`, `Bottom`), keyword search highlighting, passive stat totals, and collapsible mechanics notes.

## Quick Start

The frontend in `site/` is pure HTML, CSS, and JavaScript with no build step. Serve `site/` over HTTP (required for loading `presets/index.json`):

```bash
python3 -m http.server 8000 --directory site
```

Then open `http://localhost:8000` in your browser, or deploy the contents of `site/` to any static web server (Apache, Nginx, GitHub Pages, etc.).

## Cloning (With Submodules)

The upstream Darktide repositories are large; clone shallowly if you plan to run the sync script:

```bash
git clone --recurse-submodules --shallow-submodules [https://github.com/Miyuutsu/talent-simulator.git](https://github.com/Miyuutsu/talent-simulator.git)
```

If you only want the web app, a standard `git clone` without submodules is sufficient.

## Updating Darktide Presets

`sync_darktide_tree.py` reads the Lua layout/talent files, runs a sandboxed `lua`/`luajit` pass over Enhanced Descriptions, optionally pulls icons and mechanics notes from kuli's Steam guides, and writes output strictly to `./dist/` (with patch-to-patch balance snapshots stored in `./state/`).

**Requirements:** Python 3.10+ (standard library only) and `lua` or `luajit` in `PATH`.

1. Pull the latest upstream data:
   ```bash
   git submodule update --remote
   ```
2. Regenerate a class preset (example: Psyker):
   ```bash
   python3 sync_darktide_tree.py \
     --repo Darktide-Source-Code \
     --archetype psyker \
     --enhanced-desc Darktide_Enhanced_Descriptions_BETA \
     --steam-guide auto \
     --desc-source steam \
     --existing site/presets/psyker-1.14.json \
     --download-icons \
     --out-file psyker-1.14.json
   ```
   *(If Steam rate-limits direct fetches, save the guide page as HTML and pass `--steam-guide-html <file>` instead of `--steam-guide`.)*
3. Review the printed topology/balance diff, then copy the updated files from `dist/presets/` and `dist/icons/` into `site/` (or your web root).

## Repository Layout

```text
.
├── site/                         # Deployable static web app
│   ├── index.html
│   ├── style.css
│   ├── app.js
│   ├── presets/                  # index.json + class tree JSONs
│   └── icons/                    # Local talent icons per archetype
├── state/                        # Numeric tuning snapshots for patch diffs
├── sync_darktide_tree.py         # Preset builder & patch-diff script
├── Darktide-Source-Code/         # Submodule: decompiled game Lua
└── Darktide_Enhanced_Descriptions_BETA/  # Submodule: localization strings
```

## Credits & Disclaimer

* **[Aussiemon/Darktide-Source-Code](https://github.com/Aussiemon/Darktide-Source-Code)** — Exact talent tree coordinates, connections, exclusion rules, and tuning tables.
* **[kuli's Darktide Steam Guides](https://steamcommunity.com/id/kulii/myworkshopfiles/?section=guides&appid=1361210)** — Resolved in-game tooltips, mechanics breakdowns, base stats, and talent icons.
* **[xsSplater/Darktide_Enhanced_Descriptions_BETA](https://github.com/xsSplater/Darktide_Enhanced_Descriptions_BETA)** — Localized talent names and description mappings.

This is a non-commercial fan project. *Warhammer 40,000: Darktide* and all associated icons and game text are the property of Fatshark AB and Games Workshop Ltd.