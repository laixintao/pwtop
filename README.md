# pwtop

[![PyPI version](https://img.shields.io/pypi/v/pwtop.svg)](https://pypi.org/project/pwtop/)
[![Python versions](https://img.shields.io/pypi/pyversions/pwtop.svg)](https://pypi.org/project/pwtop/)
[![CI](https://github.com/laixintao/pwtop/actions/workflows/ci.yml/badge.svg)](https://github.com/laixintao/pwtop/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://github.com/laixintao/pwtop/blob/main/LICENSE)

Zero-dependency TrueColor macOS power, battery & USB PD charger TUI monitor powered by `ioreg`, AppleSMC, `top`, and Python 3's standard library. **No `sudo` required.**

![pwtop screenshot](https://raw.githubusercontent.com/laixintao/pwtop/main/docs/screenshot.png)

## Features

- **Mac mini, Mac Studio, iMac & Mac Pro** keep the INPUT and SYSTEM wattmeters, power history and top consumers. The battery panel shows “No internal battery”.
- **Unified 2-Tier Power Topology (Zero Duplication)**:
  - **Input · USB PD (SPR + USB PD 3.1 EPR)** shows live DC input watts, adapter name, negotiated wattage limit, `V / A` gauges, estimated adapter efficiency and USB PD profiles (including `28V / 140W` EPR synthesis).
  - **System power** shows CPU and GPU watts below the whole-Mac reading when the counters are available. The component values are averages over the sampling interval.
  - **USB-C ports** show where power enters the Mac and how much power each port supplies to attached devices. Supported Macs also report the physical port location and device name.
  - **Battery** shows charge, remaining and full capacity in mAh, health, cycle count, net power, voltage and current. Supported batteries also show pack temperature, individual series cell voltages and the difference between the highest and lowest cell voltages (`ΔV`).
  - **Animated power flow** shows charging in green, direct supply in cyan and battery discharge in amber. Longer paths show watts when available. The meters stay compact while power history and the consumer ranking fill the remaining terminal space.
- **Power history (`POWER BALANCE`)** plots input, system load and net battery power on the same watt scale. The highlighted `0W` line separates charging above it from discharging below it. Use `←` and `→` to replay samples and `+` and `-` to zoom.
- **Live Top Power Consumers (`TOP CONSUMERS`)** groups processes such as Chrome helpers and shows USB output alongside them. Wider panels separate CPU usage, energy impact and watts into columns. Press `v` to switch to `BATTERY FLOW`.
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

# Demo mode (press 'd' to cycle the scenarios)
pwtop --demo

# Preview USB output to an iPhone, AirPods Pro and an SSD
pwtop --demo usb

# Preview the M4 Mac mini or Intel Mac mini with simulated readings
pwtop --demo mac-mini
pwtop --demo --scenario no_battery

# Render a single TrueColor TUI snapshot and exit
pwtop --once

# Print a plain-text power report and exit
pwtop --plain

# Skip the process ranking for a faster report without application names
pwtop --plain --no-top

# Give power history the full width of the live dashboard
pwtop --no-top
```

### Single snapshots and process sampling

`--once` and redirected output wait for a sample from macOS `top` when
the dashboard shows the process ranking. On a MacBook, the ranking fits
at 90 columns or wider. `--plain` includes the ranking when available,
along with battery capacity, health and system load on battery or AC.
The report labels load estimates when the direct reading is missing.

The `top` command takes two readings a second apart. Use `--no-top` to
skip that wait and omit process names from the dashboard, plain reports
and clipboard copies. USB devices and their power readings remain visible.
In the live dashboard, Space pauses sensor polling and animation and
prevents new `top` samples until you resume.

If the main power reading fails, single snapshots exit with status 1 and
write the error to stderr. If only `top` fails, the power readings are still
available.

### Reading power history

The chart shows two minutes by default. Each sample arrives at `0s` on the
right. Earlier readings move left according to elapsed time. At 198 columns
or wider, the live chart starts at 15 seconds and expands to 30, 60 and
120 seconds as samples arrive. Press `+` or `-` to select a fixed window.
The static `--demo --once` preview includes simulated history.

On wide screens, `POWER STATS` shows the minimum, average and peak watts for
the samples in view, including during replay. Each small trend line uses
its own range. When battery power stays at zero, a tall live chart can
focus on the range of the active meters. The title shows the watt range
and the legend keeps the zero battery reading. Tall windows also show
CPU and GPU power below the main chart when those readings are available.
Both plots share the time axis. Gaps indicate missing component readings.

On a MacBook, the percentages and colored bar describe the sample at the
right edge. While charging, they show how much of the measured input goes
to system load and to the battery. While discharging, they show how much
power each source supplies. `Δ` is input minus load minus signed battery
power. Readings that refresh at different times can leave a gap.

Press `←` to review an earlier sample. The chart marks the selected time
with `REPLAY` and keeps it at `0s`. The meters and process list stay live.
Press `→` to step forward or `0` to jump to the latest reading. The session
keeps up to 1,201 samples in memory.

### Desktop power readings

Run `pwtop` on a desktop Mac for live data. When macOS reports no internal battery,
pwtop reads AppleSMC through IOKit. INPUT shows DC power inside the Mac (`PDTR` or
`PD0R`). SYSTEM shows total system power (`PSTR`). The two can match on a Mac mini.
Measuring AC consumption at the wall requires a separate meter.

On desktop Macs, pwtop fills gaps in USB output readings using AppleSMC
voltage and current (`DnJV` and `DnJI`). The channel number can differ from
the port number, so pwtop uses the controller ID (`DnUI`) to find the matching
USB-C port. It skips ambiguous matches. A device name appears when macOS
provides one. If USB OUT is missing on a Mac mini, try connecting the device
directly to a rear Thunderbolt port. Front ports behind an internal hub may
lack individual power readings.

Available sensors vary by model. A leading `≈` marks a calculated current or a
wattmeter estimated from the other side of the direct power connection. If neither
power reading is available, the meters show dashes and TOP CONSUMERS shows
relative energy impact from macOS `top`. No watts are inferred from process scores.

### USB-C input and output

On supported MacBooks, INPUT identifies the selected USB-C or MagSafe
port. SYSTEM LOAD sits midway between INPUT and BATTERY. When the Mac
powers an accessory, USB OUT appears to the right of SYSTEM LOAD. On
narrow screens it moves below the meter. An amber arrow points toward
the accessories when a port reports positive power. Press Space to
freeze the readings and animation.

SYSTEM LOAD includes the power supplied over USB. The purple part of the
bar shows the Mac’s own estimated power. The amber part shows USB OUT as
a share of the total. For example, a 23.7 W load with 6.57 W going to an
iPhone leaves about 17.1 W for the Mac. If a reading is missing or the
USB reading exceeds the load, pwtop hides the split until the readings
are consistent. When only some ports have reported watts, a value such
as `≥6.55W` shows the known minimum. The other ports still show a dash.

Try `pwtop --demo usb --once --size 144x34` to see the iPhone, AirPods Pro
charging case and portable SSD together. The icons use the device names
reported by macOS. Unknown devices get a generic USB plug. Short terminals
use smaller icons or one line per port. In tight spaces, `C3` means `USB-C 3`.

Run `pwtop --plain` to see every reported port, including readings that
do not fit in the terminal. A Mac powering a phone might report

```text
Power input port: USB-C 2 (left front) · Display
USB output via USB-C 3 (right) · iPhone: 15.129 W (5.124 V × 2.952 A)
```

Port numbers and locations come from macOS and can vary by model. Output
watts come from `AppleSmartBattery.PowerOutDetails` or the desktop SMC
sensors described above. On some Macs the AppleSmartBattery
readings refresh about once a minute. A dash means the port is supplying
power but the reading is unavailable. A hub can expose just one reading
for all its devices. USB output is part of system load and is deducted
once before estimating app watts in TOP CONSUMERS.

### Fan speeds

On Macs with readable fan sensors, SYSTEM shows each fan's actual RPM. A bar
shows speed relative to that fan's maximum when available. A stopped fan reads
`0 RPM`. Missing sensors are hidden. Use `pwtop --plain` for all fans and any
reported minimum, maximum and target speeds. pwtop only reads the fan controller.

### MacBook sensor readings

When a MacBook is plugged in and `AppleSmartBattery` omits a wattmeter,
pwtop checks AppleSMC for the missing DC input (`PDTR` or `PD0R`) or
system load (`PSTR`). Run `pwtop --plain --no-top` to see the source of
each reading. The cyan input arrow requires both input and load above
0.1 W. The charger rating alone cannot establish that power is flowing.

INPUT shows DC power reaching the Mac after adapter conversion. While
charging, this power splits between SYSTEM and CHG. Adapter efficiency
(`AC→DC` on narrow screens) is estimated from the ratio of macOS
`SystemEnergyConsumed` to `WallEnergyEstimate`. Adapter loss occurs before
INPUT and stays outside the power balance.

When the raw readings balance, pwtop rounds the two branches together so
their displayed watts add up to INPUT. The graph and Δ use the original
readings. Run `pwtop --plain` to check the three readings to 0.001 W.

On MacBooks, pwtop uses macOS IOReport energy counters when available. If the CPU counter is missing or stops updating, `CPU ~` marks an estimate from CPU energy charged to processes visible to the current user. This may undercount system activity and short-lived processes. The `~W` values in Top Consumers use relative energy impact across the processes sampled by `top` (up to 35), including rows that do not fit on screen. CPU and GPU power are already part of system load.

Battery details come from AppleSmartBattery and read-only AppleSMC sensors. The dashboard adapts to terminal width. Use `pwtop --plain` to see all available cell voltages and the CPU data source. Devices with unavailable sensors omit those readings.

`HP` shows full charge capacity as a percentage of design capacity. If either
reading is unavailable, pwtop shows `HP —`. The current charge percentage and
cycle count are independent readings.

When plugged in, the BATTERY title explains the charging state.

| Label | Meaning |
| --- | --- |
| FULL | macOS reports a full battery. |
| CHARGING PAUSED | External power is connected and the battery is idle. An 80% reading alone cannot identify the cause. |
| AC CANNOT CHARGE | macOS reports that the connected source cannot charge the battery. |
| POWER DEFICIT | Measured load exceeds input while the battery supplies power. |
| SLOW CHARGING | The battery is charging and macOS reports a slow charging reason. |
| THERMAL LIMIT | The thermal limit counter increased between two connected samples. A single snapshot can only show the counter in `--plain`. |

The report also includes nonzero `NotChargingReason` and `SlowChargingReason`
codes. pwtop leaves undocumented bits in their raw form.

### Keyboard Shortcuts

| Key | Action |
| --- | --- |
| `q` / `Ctrl-C` | Quit |
| `r` | Force immediate refresh |
| `Space` / `p` | Pause / resume live polling |
| `1` / `2` / `5` | Set refresh interval (`1s` / `2s` / `5s`) |
| `←` / `→` | Step back / forward one sample. Reaching the latest sample resumes live scrolling. |
| `0` / `End` | Return to the latest sample |
| `+` / `-` | Zoom in / out on the time axis (15, 30, 60, 120, 300 or 600 seconds) |
| `g` | Show all power traces or expand one (`Input` / `Load`, plus `Battery` on MacBooks) |
| `v` | On MacBooks at 90 columns or wider, replace `Top Consumers` with a larger battery chart. In `Battery` mode the chart expands to full width. |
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
│       ├── ports.py
│       ├── usb_flow.py
│       ├── device_art.py
│       ├── components.py
│       ├── smc.py
│       ├── canvas.py
│       ├── widgets.py
│       ├── themes.py
│       ├── i18n.py
│       └── app.py
└── tests/
    ├── test_app.py
    ├── test_pwtop.py
    ├── test_components.py
    ├── test_fans_charging.py
    ├── test_power_history.py
    ├── test_ports.py
    └── test_mac_matrix.py
```

## License

MIT
