# pwtop

[![PyPI version](https://img.shields.io/pypi/v/pwtop.svg)](https://pypi.org/project/pwtop/)
[![Python versions](https://img.shields.io/pypi/pyversions/pwtop.svg)](https://pypi.org/project/pwtop/)
[![CI](https://github.com/laixintao/pwtop/actions/workflows/ci.yml/badge.svg)](https://github.com/laixintao/pwtop/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://github.com/laixintao/pwtop/blob/main/LICENSE)

Zero-dependency TrueColor macOS power, battery & USB PD charger TUI monitor powered by `ioreg` (`AppleSmartBattery`), `top`, and Python 3's standard library — **no `sudo` required**.

![pwtop screenshot](https://raw.githubusercontent.com/laixintao/pwtop/main/docs/screenshot.png)

## Features

- **Unified 2-Tier Power Topology (Zero Duplication)**:
  - **Input · USB PD (SPR + USB PD 3.1 EPR)**: Big rounded live input wattage, adapter name & negotiated wattage limit, live `V / A` load gauges, conversion loss, and ascending USB PD profile pillars (including `28V / 140W` EPR synthesis).
  - **Battery & Capacity Tank**: Big `%` & `±W` instrument digits, `HP` battery health bar, synchronized `Volt · Curr`, `mAh · cycles`, and a 3-pillar `CUR / MAX / DSN` capacity tank.
  - **Animated Power Circuit**: Live directional `CHG ▼`, `IN ━━●━▶`, and `PWR ━━●━▶` circuit pipes linking `INPUT` & `BATTERY` into `SYSTEM` load.
- **Stacked Power Coverage Chart (`POWER BALANCE`)**: `2×4` Unicode Braille chart strictly above `0W` showing the `Sys Load` curve (`━ Sys`) with non-overlapping supply coverage (`■ AC`, `■ +Batt`, `■ -Batt`).
- **Live Top Power Consumers (`TOP CONSUMERS`)**: Graphical horizontal bar chart aggregating Display/GPU (`WindowServer`), Chrome/Zoom/VS Code helpers, and USB-C PowerOut (press `v` to toggle with `BATTERY FLOW`).
- **Native Transparency & Bilingual UI**: Transparent terminal background across 4 themes (`vivid`, `light`, `mono`, `ansi`), English default with live `EN / 中文` toggle (`l`), one-key plain-text report copy (`c` via `pbcopy`), and zero third-party runtime dependencies.

## Installation

### Run instantly with `uvx`

```bash
uvx pwtop
```

### Install globally with `uv` (recommended)

```bash
uv tool install pwtop
```

### Install with `pip` or `pipx`

```bash
pip install pwtop
# or
pipx install pwtop
```

Once installed, both `pwtop` and `python3 -m pwtop` are available anywhere on your `PATH`.

## Usage

```bash
# Start live TUI monitor (default 2s interval, English UI)
pwtop

# Faster 1-second refresh interval
pwtop -i 1

# Choose theme or language (themes: vivid, light, mono, ansi)
pwtop --theme light
pwtop --lang zh

# Demo mode (press 'd' to cycle Charging / Battery / Full / No Battery)
pwtop --demo

# Render a single TrueColor TUI snapshot and exit
pwtop --once

# Print plain-text ioreg report and exit
pwtop --plain
```

### Keyboard Shortcuts

| Key | Action |
| --- | --- |
| `q` / `Ctrl-C` | Quit |
| `r` | Force immediate refresh |
| `Space` / `p` | Pause / resume live polling |
| `1` / `2` / `5` | Set refresh interval (`1s` / `2s` / `5s`) |
| `+` / `-` | Increase / decrease refresh interval |
| `g` | Cycle chart series filter (`All` / `Input` / `Load` / `Battery`) |
| `v` | Toggle right lower panel (`Top Consumers` / `Battery Flow`) |
| `c` | Copy plain-text report to clipboard (`pbcopy`) |
| `t` | Cycle TrueColor theme |
| `l` | Toggle language (`EN` / `中文`) |
| `d` | Cycle demo scenarios (in `--demo` mode) |
| `?` / `h` | Toggle help overlay |

## Development & Publishing to PyPI

```bash
# Sync virtual environment & dev tools (including bump-my-version)
make sync

# Run unit tests
make test

# Preview a patch bump without modifying files
make dry-run

# One-command release (zero local PyPI token needed):
# Runs tests -> bumps version (commit + vX.Y.Z tag) -> pushes to GitHub
# GitHub Actions (.github/workflows/release.yml) builds & publishes to PyPI via Trusted Publishing
make patch   # or make minor / make major
```

## Project Layout

```text
.
├── pyproject.toml
├── uv.lock
├── Makefile
├── LICENSE
├── docs/
│   └── screenshot.png
├── .github/workflows/
│   ├── ci.yml
│   └── release.yml
├── src/
│   └── pwtop/
│       ├── __init__.py
│       ├── __main__.py
│       ├── py.typed
│       ├── telemetry.py
│       ├── canvas.py
│       ├── widgets.py
│       ├── themes.py
│       ├── i18n.py
│       └── app.py
└── tests/
    ├── test_pwtop.py
    └── test_mac_matrix.py
```

## License

MIT
