"""Graphic-first TUI dashboard with unified power topology, power history, & PD pillars."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from .canvas import BrailleCanvas, Canvas, big_value_width, text_width, truncate_text
from .components import ComponentPower
from .i18n import Strings
from .telemetry import (
    BatteryMetrics,
    ChargeReason,
    PowerConsumer,
    PowerSnapshot,
    PowerStatus,
    PowerTelemetry,
    TelemetrySample,
    USBPDProfile,
    format_duration,
)
from .themes import Color, Theme, lerp_color
from .usb_flow import draw_usb_flow, port_label, usb_total, usb_watts

DEFAULT_WINDOW_SEC = 120
WINDOWS_SEC = (15, 30, 60, DEFAULT_WINDOW_SEC, 300, 600)
_MIN_WIDTH, _MIN_HEIGHT = 52, 18
_SPLIT_WIDTH = 90
_WIDE_WIDTH = 198
_METER_SAMPLES = 180  # Keep the live meters' original averaging window independent of replay.


@dataclass
class DashboardState:
    snapshot: Optional[PowerSnapshot]
    history: list[TelemetrySample]
    theme: Theme
    strings: Strings
    consumers: Optional[list[PowerConsumer]] = None
    interval_sec: float = 2.0
    paused: bool = False
    is_demo: bool = False
    chart_mode: str = "all"  # "all" | "input" | "load" | "battery"
    right_panel_mode: str = "top"  # "top" | "battery_wave"
    anim_frame: int = 0
    show_help: bool = False
    error_message: Optional[str] = None
    toast_message: Optional[str] = None
    window_sec: Optional[int] = None  # None follows the live default until the user zooms.
    replay_index: Optional[int] = None
    show_top: bool = True

    @property
    def is_desktop(self) -> bool:
        return self.snapshot is not None and self.snapshot.status == PowerStatus.NO_BATTERY

    @property
    def desktop_without_power(self) -> bool:
        snap = self.snapshot
        return (snap is not None and snap.status == PowerStatus.NO_BATTERY
                and (not self.history or snap.effective_system_load_w is None))

    def consumers_visible(self, width: int, height: int) -> bool:
        """Use the same layout rules for single-shot sampling and drawing."""
        if not self.show_top or width < _MIN_WIDTH or height < _MIN_HEIGHT:
            return False
        if self.is_desktop:
            return self.desktop_without_power or width >= 80
        return width >= _SPLIT_WIDTH and self.right_panel_mode == "top"

    def history_duration(self, width: int) -> int:
        if self.window_sec is not None:
            return self.window_sec
        if width >= _WIDE_WIDTH and self.replay_index is None and self.history:
            # Grow the live timescale in familiar steps while the buffer fills.
            span = (self.history[-1].timestamp - self.history[0].timestamp).total_seconds()
            if span < DEFAULT_WINDOW_SEC:
                return next(seconds for seconds in WINDOWS_SEC if seconds >= span)
        return DEFAULT_WINDOW_SEC

    @property
    def meter_split(self) -> tuple[Optional[float], Optional[float]]:
        snap = self.snapshot
        if snap is None:
            return None, None
        supply = snap.effective_input_w
        load = snap.effective_system_load_w
        net = snap.battery.net_power_w if snap.battery else None
        if supply is None or load is None or net is None:
            return load, net
        return _display_split(supply, load, net)


def _display_split(supply: float, load: float, net: float) -> tuple[float, float]:
    """Round load and signed battery watts together only for a balanced sample."""
    if not math.isclose(supply, load + net, rel_tol=0, abs_tol=1e-9):
        return load, net
    # Keep the input reading fixed. Give any spare tenth to the branch
    # with the larger rounding error, leaving the raw sample untouched.
    total, system, battery = round(supply, 1), round(load, 1), round(net, 1)
    if abs(system - load) > abs(battery - net):
        return round(total - battery, 1), battery
    return system, round(total - system, 1)


def status_color(status: PowerStatus, theme: Theme) -> Color:
    if status in (PowerStatus.CHARGING, PowerStatus.FULLY_CHARGED):
        return theme.good
    if status == PowerStatus.EXTERNAL_NOT_CHARGING:
        return theme.accent
    if status == PowerStatus.ON_BATTERY:
        return theme.warn
    return theme.muted


def level_color(percent: Optional[float], theme: Theme) -> Color:
    if percent is None:
        return theme.muted
    if percent <= 20:
        return theme.danger
    if percent <= 40:
        return theme.warn
    return theme.good


def health_color(percent: Optional[float], theme: Theme) -> Color:
    if percent is None:
        return theme.muted
    if percent < 60:
        return theme.danger
    if percent < 80:
        return theme.warn
    return theme.good


def net_power_color(watts: Optional[float], theme: Theme) -> Color:
    if watts is None:
        return theme.muted
    if watts > 0.05:
        return theme.good
    if watts < -0.05:
        return theme.warn
    return theme.accent


def _fmt_clean(val: float) -> str:
    if abs(round(val) - val) < 0.01:
        return f"{val:.0f}"
    return f"{val:.1f}"


def _fmt_big_watts(val: Optional[float], max_inner_w: int, signed_plus: bool = False) -> str:
    if val is None:
        return "—"
    prefix = "+" if (signed_plus and val > 0.05) else ("-" if val < -0.05 else "")
    mag = abs(val)
    candidate = f"{prefix}{mag:.1f}"
    if big_value_width(candidate, "W", tight=True) <= max_inner_w:
        return candidate
    return f"{prefix}{mag:.0f}"


# Allow for a small battery and a space alongside the percentage.
_MAX_BATTERY_BODY_W = 7
_MIN_LEVEL_W = 6 + big_value_width("99", "%", tight=True)
_FULL_LEVEL_W = 6 + big_value_width("100", "%", tight=True)
_MIN_NET_W = big_value_width("-99.9", "W", tight=True)
_MIN_VA_W = len("12.60V +3.30A")
_MIN_METERS_W = max(_MIN_LEVEL_W + _MIN_NET_W, _FULL_LEVEL_W + _MIN_VA_W) + 3
# Each meter gets at most the width of the full battery icon and 100%.
_MAX_METERS_W = 2 * (_MAX_BATTERY_BODY_W + 2 + big_value_width("100", "%")) + 3
_MIN_WITH_CELLS = _MIN_METERS_W + 3 + 9


def _draw_plug(canvas: Canvas, x: int, y: int, w: int, color: Color, theme: Theme) -> None:
    shadow = theme.border if color == theme.muted else theme.accent_dim
    pins = color if color == theme.muted else theme.text
    top, body, base = (" ▖ ▗ ", "▐███▌", " ▀█▀ ") if w == 5 else ("▗ ▖", "███", "▝█▘")
    canvas.put_text(x, y, top, fg=pins)
    shade = lerp_color(color, shadow, 0.5)
    for col, ch in enumerate(body):
        canvas.put_char(x + col, y + 1, ch, fg=lerp_color(color, shade, col / (w - 1)))
    canvas.put_text(x, y + 2, base, fg=shade)


def _draw_chip(canvas: Canvas, x: int, y: int, w: int, color: Color, theme: Theme) -> None:
    shadow = theme.border if color == theme.muted else theme.load_dim
    if w == 2:
        canvas.put_text(x, y, "▁▁", fg=color)
        canvas.put_text(x, y + 1, "╡╞", fg=color, bg=shadow if shadow != color else None)
        canvas.put_text(x, y + 2, "▔▔", fg=color)
        return

    # The five-column chip keeps the same square die and shortens the side pins.
    pins = lerp_color(color, shadow, 0.3)
    package = (
        "╺┳┻┻┻┳╸",
        "╺┫   ┣╸",
        "╺┻┳┳┳┻╸",
    )
    for row, line in enumerate(package):
        canvas.put_text(x, y + row, line if w == 7 else line[1:-1], fg=pins)
    highlight = color if color == theme.muted else lerp_color(color, theme.text or (255, 255, 255), 0.45)
    for col, ch in enumerate("▐█▌"):
        canvas.put_char(x + w // 2 - 1 + col, y + 1, ch, fg=lerp_color(highlight, color, col / 2))


def _draw_power_meter(
    canvas: Canvas, x: int, y: int, w: int, watts: Optional[float],
    color: Color, theme: Theme, *, system: bool = False,
) -> None:
    value = _fmt_big_watts(watts, w)
    # Reserve the reading and one blank column before choosing an icon.
    tight_w = big_value_width(value, "W", tight=True)
    sizes = (7, 5, 2) if system else (5, 3)
    icon_w = next((size for size in sizes if size + 1 + tight_w <= w), 0)
    if icon_w:
        number_w = min(big_value_width(value, "W"), w - icon_w - 1)
        gap = min(2, w - icon_w - number_w)
        x += (w - icon_w - gap - number_w) // 2
        draw_icon = _draw_chip if system else _draw_plug
        draw_icon(canvas, x, y, icon_w, color, theme)
        x += icon_w + gap
        w = number_w
    canvas.draw_big_value(x, y, w, value, unit="W", fg=color, unit_fg=theme.muted)


_SOURCE_WIDTH = 70
_SYSTEM_WIDTH = 32
_MIN_SYSTEM_WIDTH = 21  # Compact chip and a two-digit reading with one decimal.
_MIN_WIRE = 4
_WIRE_WIDTH = 16  # Room for "BATTERY  34.5W" and a space on each side.


@dataclass(frozen=True)
class _Grid:
    """Sizes of the two source cards, the load and its optional USB branch."""

    left: int
    wire: int
    system: int
    usb_gap: int
    usb: int
    top: int
    bridge: int
    bottom: int
    system_h: int
    usb_h: int
    stacked: bool

    @property
    def source_h(self) -> int:
        return self.top + self.bridge + self.bottom

    @property
    def load_h(self) -> int:
        if self.usb_h and not self.usb:
            return self.system_h + 1 + self.usb_h
        return max(self.system_h, self.usb_h)

    @property
    def height(self) -> int:
        return max(self.source_h, self.load_h)


def _dashboard_grid(w: int, body_h: int, state: DashboardState, *, screen_w: int) -> _Grid:
    snap = state.snapshot
    assert snap is not None
    count = len(snap.telemetry.usb_outputs) if snap.telemetry else 0
    # Reserve the battery meters, the two wires and a legible load reading
    # before moving USB to the right. Otherwise it stays below SYSTEM.
    cells = snap.battery and snap.battery.cell_voltages_mv
    minimum = (_MIN_WITH_CELLS if cells else _MIN_METERS_W) + 4
    stacked = not state.is_desktop and w < _MIN_METERS_W + 4 + _MIN_WIRE + _MIN_SYSTEM_WIDTH
    usb = usb_gap = 0
    # The shortest USB wire takes three cells. A single device needs
    # twenty for the title, wattage and port description.
    available = w - minimum - _MIN_WIRE - 3
    if count and available >= _MIN_SYSTEM_WIDTH + 20:
        # Wider slots fit a full location and electrical readings below each portrait.
        preferred = 22 if count == 1 else min(3, count) * 12 + 2
        if count > 1:
            room = w - _SOURCE_WIDTH - _SYSTEM_WIDTH - _WIRE_WIDTH - 5
            preferred = max(preferred, min(room, 2 + 21 * min(3, count)))
        usb = max(20, min(preferred, available - (30 if count == 1 else 25)))
        if count >= 3 and usb < 10 * count + 2:
            usb = min(usb, 26)  # compact list
        spare = w - _SOURCE_WIDTH - _SYSTEM_WIDTH - _MIN_WIRE - usb
        usb_gap = max(3, min(5, spare))

    if stacked:
        left = w // 2 + 2
        wire = _MIN_WIRE
        system = w - left - wire
    else:
        # Keep the sources at the left edge and the load at the midpoint
        # when there is room. USB occupies its own column to the right.
        space = w - usb - usb_gap - _MIN_WIRE
        target = max(30 if usb else 26, space - _SOURCE_WIDTH)
        system = max(_MIN_SYSTEM_WIDTH, min(_SYSTEM_WIDTH, target, space - minimum))
        left = min(_SOURCE_WIDTH, space - system)
        target_wire = max(_WIRE_WIDTH, (screen_w - system) // 2 - left)
        wire = min(target_wire, _MIN_WIRE + space - left - system)

    # Leave five rows for history. Input needs three rows of digits and
    # an optional caption, regardless of the number of fans in SYSTEM.
    limit = body_h - 5
    top = 6 if snap.is_external_connected or state.is_desktop else 5
    bottom = 5 if state.is_desktop or limit < 13 else 7
    top = min(top, max(5, limit - bottom - 1))
    charging = snap.battery and (snap.battery.net_power_w or 0) > 0.1
    bridge = min(3 if charging and body_h >= 24 else 1, max(1, limit - top - bottom))
    components = snap.components.cpu_w is not None or snap.components.gpu_w is not None
    system_h = min(limit, 7 + int(components or count > 0) + len(snap.fans))
    usb_h = 0
    if stacked:
        # The battery spans both columns. Short windows use one row per port.
        if count:
            bridge = max(1, min(limit - top - bottom, 2 + count))
        system_h = min(system_h, top + bridge - 1 if not count else top)
    elif usb:
        usb_h = 10 if count == 1 else 11
        if count > 1 and system_h == 10:
            system_h += 1  # Separate the meter and its breakdown.
    elif count:
        # Below the three-column breakpoint the two stacks are independent.
        if count == 1:
            usb_h = 7
        elif limit >= 19:
            usb_h = 11
        else:
            usb_h = 5 if count >= 3 and system < 10 * count + 2 else 7
        usb_h = min(usb_h, max(3, limit - 8))
        system_h = min(system_h, max(5, limit - usb_h - 1))
    return _Grid(left, wire, system, usb_gap, usb, top, bridge, bottom, system_h, usb_h, stacked)


def render_dashboard(width: int, height: int, state: DashboardState) -> Canvas:
    theme = state.theme
    s = state.strings
    canvas = Canvas(width, height, fg=theme.text, bg=theme.bg,
                    anim_frame=None if state.paused else state.anim_frame)

    if width < _MIN_WIDTH or height < _MIN_HEIGHT:
        canvas.put_centered(0, max(0, height // 2 - 1), width, "pwtop", fg=theme.text, bold=True)
        canvas.put_centered(0, min(height - 1, height // 2 + 1), width,
                            f"{width}x{height} (min {_MIN_WIDTH}x{_MIN_HEIGHT})", fg=theme.warn)
        return canvas

    snap = state.snapshot
    x, inner_w = 1, width - 2
    body_top = 1 + int(bool(state.error_message))
    body_h = height - body_top - 1
    _draw_topbar(canvas, x + 1, 0, inner_w - 2, state)
    if state.error_message:
        canvas.put_text(x + 1, 1, f"! {state.error_message}", fg=theme.danger, bold=True, max_width=inner_w - 2)
    if snap is None:
        canvas.put_centered(x, body_top + body_h // 2, inner_w, s.chart_waiting, fg=theme.muted)
    else:
        # The upper and lower rows share a gutter on wide screens. Keep the
        # process list and plot stable as devices connect and disconnect.
        available = inner_w - 2
        wide = width >= _WIDE_WIDTH and not (state.is_desktop and not state.history)
        # After the table has room for its columns, give the next cells
        # to the circuit until the three portraits and both meters fit.
        consumers_w = min(available // 3, max(54, available - 155))
        chart_w = available - consumers_w
        circuit_w = chart_w if wide else inner_w
        grid = _dashboard_grid(circuit_w, body_h, state, screen_w=inner_w)
        _draw_hero_cards(canvas, x, body_top, circuit_w, grid, state)
        if wide:
            _draw_window_stats(canvas, x + chart_w + 2, body_top, consumers_w, grid.height, state)
        chart_h = body_h - grid.height
        cur_y = body_top + grid.height
        if chart_h >= 5:
            flow = width >= _SPLIT_WIDTH and not state.is_desktop and state.right_panel_mode == "battery_wave"
            ranking = state.consumers_visible(width, height)
            modes: tuple[str, ...] = ("input", "load") if state.is_desktop or flow else ("input", "load", "battery")
            if state.chart_mode != "all":
                modes = (state.chart_mode,)
            if ranking and state.desktop_without_power:
                _draw_top_consumers_panel(canvas, x, cur_y, inner_w, chart_h, state)
            elif ranking:
                _draw_power_history(canvas, x, cur_y, chart_w, chart_h, state, modes)
                _draw_top_consumers_panel(canvas, x + inner_w - consumers_w, cur_y, consumers_w, chart_h, state)
            elif flow and state.chart_mode != "battery":
                # Paired plots need equal widths to share time and power axes.
                plot_w = (inner_w - 1) // 2
                scale = modes + ("battery",)
                _draw_power_history(canvas, x, cur_y, plot_w, chart_h, state, modes, scale_modes=scale)
                _draw_power_history(canvas, x + inner_w - plot_w, cur_y, plot_w, chart_h, state, ("battery",),
                                    battery_flow=True, scale_modes=scale)
            else:
                _draw_power_history(canvas, x, cur_y, inner_w, chart_h, state, modes, battery_flow=flow)

    _draw_footer(canvas, x + 1, height - 1, inner_w - 2, state)

    if state.show_help:
        _draw_help_modal(canvas, width, height, state)

    return canvas


def _draw_topbar(canvas: Canvas, x: int, y: int, width: int, state: DashboardState) -> None:
    theme = state.theme
    s = state.strings
    snap = state.snapshot

    cx = x
    if snap:
        hw = f"{snap.mac_model} · {snap.chip_name}" if snap.chip_name else snap.mac_model
        cx += canvas.put_text(cx, y, hw, fg=theme.text, bold=True)
    else:
        cx += canvas.put_text(cx, y, "pwtop", fg=theme.text, bold=True)

    if state.is_demo:
        cx += 1
        cx += canvas.put_text(cx, y, f"[{s.demo_badge}]", fg=theme.warn, bold=True)

    dot_c = theme.warn if state.paused else theme.good
    ts = snap.sample_time.strftime("%H:%M:%S") if snap else "--:--:--"
    rate = s.paused_badge.lower() if state.paused else f"{state.interval_sec:g}s"
    right_txt = f"{ts}  {rate}  {theme.name}  "
    rx = max(cx + 2, x + width - text_width(right_txt) - 2)
    rx += canvas.put_text(rx, y, right_txt, fg=theme.muted)
    canvas.put_pulse(rx, y, "○", dot_c, period=2)


def _draw_stepped_pipe(
    canvas: Canvas,
    x_start: int,
    x_end: int,
    y_from: int,
    y_to: int,
    color: Color,
    label: str = "",
    watts: Optional[float] = None,
) -> None:
    """Draws an animated stepped S-pipe from (x_start, y_from) to (x_end, y_to) pointing right into SYSTEM."""
    if x_end <= x_start + 2:
        return
    mid_x = x_start + (x_end - x_start) // 2

    # Ordered list of path points + their box characters from source -> target
    path: list[tuple[int, int, str]] = []
    # Horizontal segment 1: x_start .. mid_x - 1 at y_from
    for x in range(x_start, mid_x):
        path.append((x, y_from, "━"))

    if y_from == y_to:
        path.append((mid_x, y_from, "━"))
    elif y_from < y_to:
        # Step DOWN: ╮ then vertical then ╰
        path.append((mid_x, y_from, "╮"))
        for y in range(y_from + 1, y_to):
            path.append((mid_x, y, "┃"))
        path.append((mid_x, y_to, "╰"))
    else:
        # Step UP: ╯ then vertical then ╭
        path.append((mid_x, y_from, "╯"))
        for y in range(y_from - 1, y_to, -1):
            path.append((mid_x, y, "┃"))
        path.append((mid_x, y_to, "╭"))

    # Horizontal segment 2: mid_x + 1 .. x_end - 1 at y_to, ending with ▶ at x_end
    for x in range(mid_x + 1, x_end):
        path.append((x, y_to, "━"))
    path.append((x_end, y_to, "▶"))

    # Keep a few moving dots on long runs without obscuring the elbows.
    stride = max(6, len(path) // 4)
    for idx, (px, py, ch) in enumerate(path):
        if ch in ("━", "┃"):
            canvas.put_pulse(px, py, ch, color, period=stride, offset=idx)
        else:
            canvas.put_char(px, py, ch, fg=color, bold=True)

    # Leave short connections clear of text.
    width = x_end - x_start + 1
    if label and width >= 9:
        if watts is not None and watts >= 0.1:
            detail = f"{label}  {watts:.1f}W"
            if text_width(detail) + 2 <= width:
                label = detail
        # The outside of the elbow leaves the entire wire available to the label.
        lbl_y = y_from + (1 if y_from > y_to else -1)
        canvas.put_centered(x_start, lbl_y, width, label, fg=color, bold=True)


def _draw_system_split(
    canvas: Canvas, x: int, y: int, width: int, load: Optional[float], telemetry: PowerTelemetry,
    theme: Theme, *, bar: bool,
) -> None:
    """USB power is already included in SYSTEM. Show each part of the total once."""
    # The port meter can be a minute older than the system meter. Don't
    # invent a negative Mac reading or a percentage from mismatched samples.
    output = telemetry.usb_power_out_w
    usb = f"USB {usb_total(telemetry)}"
    mac = "Mac —"
    fraction = None
    if load is not None and load > 0 and output is not None and 0 <= output <= load:
        mac = f"Mac {load - output:.1f}W"
        fraction = output / load
        percent = f"{fraction:.0%}" if fraction == 0 or fraction >= 0.01 else "<1%"
        if len(mac + usb + percent) + 4 <= width:
            usb += f" ({percent})"
        elif len(mac + usb) + 1 > width:
            usb = f"USB {percent}"
            if len(mac + usb) + 1 > width:
                mac = f"Mac {load - output:.0f}W"
    color = theme.warn if any(o.power_mw for o in telemetry.usb_outputs) else theme.muted
    canvas.put_text(x, y, mac, fg=theme.load if fraction is not None else theme.muted, bold=True)
    canvas.put_right(x, y, width, usb, fg=color, bold=True)
    if bar and fraction is not None:
        mac_w = round(width * (1 - fraction))
        canvas.draw_hline(x, y + 1, mac_w, "▀", fg=theme.load)
        canvas.draw_hline(x + mac_w, y + 1, width - mac_w, "▀", fg=theme.warn)


def _draw_components(canvas: Canvas, x: int, y: int, w: int, power: ComponentPower, theme: Theme) -> None:
    readings = []
    if power.cpu_w is not None:
        readings.append(("CPU", "~" if power.cpu_from_processes else "", power.cpu_w, theme.accent))
    if power.gpu_w is not None:
        readings.append(("GPU", "", power.gpu_w, theme.load))

    for sep, compact in (("  ·  ", False), (" · ", False), (" ", False), (" ", True)):
        parts = []
        for label, prefix, v, color in readings:
            gap = "" if compact and prefix else " "
            value = f"{v:.0f}" if compact and v >= 10 else f"{v:.1f}"
            parts.append((label + gap, f"{prefix}{value}W", color))
        width = sum(len(label + value) for label, value, _ in parts) + len(sep) * (len(parts) - 1)
        if width <= w - 2 or (compact and width <= w):
            break
    else:
        return
    cx = x + (w - width) // 2
    for idx, (label, value, color) in enumerate(parts):
        if idx:
            cx += canvas.put_text(cx, y, sep, fg=theme.muted)
        cx += canvas.put_text(cx, y, label, fg=theme.muted)
        cx += canvas.put_text(cx, y, value, fg=color, bold=True)


def _meter_columns(width: int) -> tuple[int, int]:
    """Align the input meter, V/A and PD columns with level, net watts and cells."""
    right = max(12, min(16, width - 42))
    left = max(21, min(24, (width - right - 2) // 2))
    return left, right


def _draw_cells(
    canvas: Canvas, x: int, y: int, w: int, h: int, battery: BatteryMetrics, theme: Theme, lang: str,
) -> None:
    rows = []
    cells = battery.cell_voltages_mv
    if battery.temperature_c is not None:
        label = "Pack" if lang == "en" else "电池"
        rows.append((label if w >= 11 else "T", f"{battery.temperature_c:.1f}°C", theme.accent))
    if len(rows) + len(cells) <= h:
        for index, mv in enumerate(cells, 1):
            label = f"Cell {index}" if lang == "en" else f"电芯 {index}"
            rows.append((label if w >= 14 else f"C{index}", f"{mv/1000:.3f}V", theme.text))
    else:
        rows.append(("Min" if lang == "en" else "最低", f"{min(cells)/1000:.3f}V", theme.text))
        rows.append(("Max" if lang == "en" else "最高", f"{max(cells)/1000:.3f}V", theme.text))
    if len(rows) < h and battery.cell_spread_mv is not None:
        rows.append(("ΔV" if lang == "en" or w < 11 else "压差", f"{battery.cell_spread_mv}mV", theme.accent))
    for idx in range(h):
        canvas.put_char(x - 2, y + idx, "│", fg=theme.border, dim=True)
    for row, (label, value, color) in enumerate(rows, y):
        canvas.put_text(x, row, label, fg=theme.muted)
        canvas.put_right(x, row, w, value, fg=color, bold=True)


def _draw_hero_cards(
    canvas: Canvas,
    x: int,
    y: int,
    w: int,
    grid: _Grid,
    state: DashboardState,
) -> None:
    """Place the power meters, battery and accessories on one grid."""
    in_h, batt_h, h = grid.top, grid.bottom, grid.height
    theme = state.theme
    s = state.strings
    snap = state.snapshot
    assert snap is not None
    b = snap.battery
    t = snap.telemetry
    c = snap.charger

    is_conn = snap.is_external_connected
    in_live_w = snap.effective_input_w
    in_w = in_live_w or 0.0
    load_w = snap.effective_system_load_w
    net_w = b.net_power_w if b else None
    meter_load, meter_net = state.meter_split
    rated_w = (c.reported_watts or 0.0) if (is_conn and c) else 0.0
    profiles = c.usb_pd_profiles if (is_conn and c) else ()

    # On older Intel MacBooks without PowerTelemetryData, in_live_w is None even while plugged in
    in_active = is_conn and (in_w > 0.1 or in_live_w is None)
    batt_out = (net_w or 0.0) < -0.1
    direct_sys = state.is_desktop or (is_conn and in_w > 0.1 and (load_w or 0.0) > 0.1)

    left_w, sys_w, stacked = grid.left, grid.system, grid.stacked
    wire_w = grid.wire
    has_usb = bool(t and t.usb_outputs)
    battery_w = w if stacked else left_w

    x_left = x
    x_wire = x_left + left_w
    x_sys = x_wire + wire_w

    y_in = y + (h - grid.source_h) // 2
    y_bridge = y_in + in_h
    y_batt = y_bridge + grid.bridge
    input_y = y_in + 1

    sys_h = grid.system_h
    # Align the centers of independent cards, including when there is no USB output.
    load_h = sys_h if grid.usb else grid.load_h
    y_sys = y if stacked else y + (h - load_h) // 2
    fan_rows = min(len(snap.fans), max(0, sys_h - (7 if has_usb else 6)))
    meter_h = sys_h - fan_rows
    show_load_bar = meter_h >= 8

    # =========================================================================
    # Top-Left Unified Card: INPUT · ADAPTER · USB PD
    # =========================================================================
    in_fg = theme.accent if is_conn else theme.muted
    if state.is_desktop:
        in_title = "INPUT · AC" if s.lang == "en" else "电源输入 · 交流"
        in_right = t.input_sensor if t else None
        if t and not t.system_power_in_w and in_live_w:
            in_right = "≈ SYSTEM" if s.lang == "en" else "≈ 整机负载"
        in_right_fg = theme.accent
    elif is_conn and c:
        in_title = ("INPUT · USB PD" if profiles else "INPUT · ADAPTER") if s.lang == "en" else ("电源输入 · USB PD" if profiles else "电源输入 · 适配器")
        name = c.display_name
        w_tag = f"{rated_w:.0f}W" if rated_w > 0 else ""
        if c.input_port:
            port = port_label(c.input_port, s)
            name = c.input_port.device or name
            # Prefer a physical port and the adapter limit on narrow screens.
            if c.input_port.device and text_width(in_title + " · " + port) + 9 + 18 > left_w:
                in_title = "INPUT" if s.lang == "en" else "电源输入"
            in_title += " · " + port
        max_right_w = min(left_w // 2, left_w - text_width(in_title) - 9)
        if name:
            suffix = f" · {w_tag}" if w_tag and w_tag not in name else ""
            if text_width(name + suffix) > max_right_w and w_tag and w_tag in name:
                name = w_tag
            if text_width(name + suffix) > max_right_w:
                name = name.replace(" Power Adapter", " Adapter")
                suffix = f" {w_tag}" if suffix else ""
            name_budget = max_right_w - len(suffix)
            in_right = truncate_text(name, name_budget) + suffix if name_budget >= 3 else w_tag
        elif c.model and rated_w > 0:
            in_right = truncate_text(f"{c.model} · {rated_w:.0f}W", max_right_w)
        elif rated_w > 0:
            in_right = f"USB-C PD · {rated_w:.0f}W"
        else:
            in_right = None
        in_right_fg = theme.good if profiles else theme.accent
    else:
        in_title = "INPUT" if s.lang == "en" else "电源输入"
        in_right = s.unplugged
        in_right_fg = theme.muted

    canvas.draw_box(
        x_left,
        y_in,
        left_w,
        in_h,
        border_fg=theme.accent_dim if in_active else theme.border,
        title=in_title,
        title_fg=theme.accent if in_active else theme.muted,
        right_label=in_right,
        right_fg=in_right_fg,
        rounded=True,
    )

    inner_ix = x_left + 2
    inner_iw = max(10, left_w - 4)
    inner_ih = in_h - 2

    if state.is_desktop:
        _draw_desktop_input(canvas, inner_ix, input_y, inner_iw, inner_ih, state)
    elif not is_conn or not c:
        _draw_power_meter(canvas, inner_ix, input_y, inner_iw, 0.0, theme.muted, theme)
    else:
        has_va = bool(
            (t and (t.system_voltage_in_v is not None or t.system_current_in_a is not None))
            or c.negotiated_voltage_v is not None
            or c.negotiated_current_a is not None
        )
        show_pd = bool(profiles) and inner_iw >= (57 if len(profiles) >= 5 else 49) and inner_ih >= 4
        show_va = has_va and inner_iw >= 40

        if show_pd and show_va:
            # Recover the outer padding before dropping the plug or decimals.
            if inner_iw < 51:
                inner_ix -= 1
                inner_iw += 2
            watt_w, pd_w = _meter_columns(inner_iw)
            div1_x = inner_ix + watt_w + 1
            va_x = div1_x + 2
            div2_x = inner_ix + inner_iw - pd_w - 2
            va_w = div2_x - 1 - va_x
            pd_x = div2_x + 2
        elif show_pd:
            pd_w = max(24, min(32, int(inner_iw * 0.45)))
            div2_x = inner_ix + inner_iw - pd_w - 2
            watt_w = max(18, div2_x - 1 - inner_ix)
            pd_x = div2_x + 2
            div1_x = va_x = -1
            va_w = 0
        elif show_va:
            watt_w = max(21, min(24, int(inner_iw * 0.46)))
            div1_x = inner_ix + watt_w + 1
            va_x = div1_x + 2
            va_w = max(14, inner_ix + inner_iw - va_x)
            div2_x = pd_x = -1
            pd_w = 0
        else:
            watt_w = inner_iw
            div1_x = va_x = div2_x = pd_x = -1
            va_w = pd_w = 0

        # Zone 1: Big rounded Input Wattage (or — W on Intel Macs without PowerTelemetryData)
        in_num_fg = theme.muted if in_live_w is None else in_fg
        _draw_power_meter(canvas, inner_ix, input_y, watt_w, in_live_w, in_num_fg, theme)
        if inner_ih >= 4:
            if c.manufacturer:
                sub_lbl = c.manufacturer
            elif c.display_name and c.display_name != in_right:
                sub_lbl = c.display_name
            elif in_live_w is not None and rated_w > 0:
                sub_lbl = f"{int(round(in_w / rated_w * 100))}% of {rated_w:.0f}W"
            elif rated_w > 0:
                sub_lbl = f"Limit {rated_w:.0f}W"
            else:
                sub_lbl = ""
            if sub_lbl:
                canvas.put_centered(inner_ix, input_y + inner_ih - 1, watt_w, truncate_text(sub_lbl, watt_w), fg=theme.muted)

        # Zone 2: Live V / A gauges and estimated adapter efficiency
        if show_va:
            for r in range(inner_ih):
                canvas.put_char(div1_x, input_y + r, "│", fg=theme.border, dim=True)

            v_live = t.system_voltage_in_v if t else None
            v_max = c.negotiated_voltage_v or 20.0
            v_frac = (v_live / v_max) if (v_live is not None and v_max > 0) else 0.0
            v_txt = f"{v_live:.1f}/{v_max:.0f}V" if v_live is not None else f"—/{v_max:.0f}V"
            _draw_labeled_gauge(canvas, va_x, input_y, va_w, "V", v_frac, v_txt, theme.accent_dim, theme.accent, theme)

            a_live = t.system_current_in_a if t else None
            a_max = c.negotiated_current_a or 5.0
            a_frac = (a_live / a_max) if (a_live is not None and a_max > 0) else 0.0
            a_txt = f"{a_live:.2f}/{a_max:.1f}A" if a_live is not None else f"—/{a_max:.1f}A"
            _draw_labeled_gauge(canvas, va_x, input_y + (2 if inner_ih >= 5 else 1), va_w, "A", a_frac,
                                a_txt, theme.accent_dim, theme.good if a_frac < 0.85 else theme.warn, theme)

            meta_y = input_y + inner_ih - 1
            meta = ""
            if t and t.adapter_efficiency is not None:
                meta = f"{s.adapter_efficiency} ≈{t.adapter_efficiency:.0%}"
                if text_width(meta) > va_w:
                    meta = f"AC→DC ≈{t.adapter_efficiency:.0%}"
            elif c.negotiated_voltage_v and c.negotiated_current_a:
                meta = f"PD {c.negotiated_voltage_v:.0f}V×{c.negotiated_current_a:.1f}A"
            if meta:
                canvas.put_centered(va_x, meta_y, va_w, meta, fg=theme.muted)

        # Zone 3: Ascending USB PD Pillar Chart
        if show_pd:
            for r in range(inner_ih):
                canvas.put_char(div2_x, input_y + r, "│", fg=theme.border, dim=True)
            _draw_usb_pd_pillars(canvas, pd_x, input_y, pd_w, inner_ih, profiles, theme)

    # =========================================================================
    # Right Card: SYSTEM LOAD WATTS
    # =========================================================================
    recent = state.history[-_METER_SAMPLES:]
    avg_load = sum(pt.system_load_w for pt in recent) / len(recent) if recent else None
    peak_load = max((pt.system_load_w for pt in recent), default=0.0)
    sys_title = ("SYSTEM LOAD" if sys_w >= 28 else "SYSTEM") if s.lang == "en" else "整机负载"
    sys_right = f"{s.chart_avg} {avg_load:.0f}W" if avg_load is not None else None
    if state.is_desktop and t:
        sys_right = t.load_sensor
        if not t.system_load_w and load_w:
            sys_right = "≈ INPUT" if s.lang == "en" else "≈ 输入"
    canvas.draw_box(
        x_sys,
        y_sys,
        sys_w,
        sys_h,
        border_fg=theme.load_dim if (load_w or 0.0) > 0.1 else theme.border,
        title=sys_title,
        title_fg=theme.load,
        right_label=sys_right,
        right_fg=theme.muted,
        rounded=True,
    )
    load_fg = theme.muted if load_w is None else theme.load
    meter_w = sys_w - 3 if sys_w == _MIN_SYSTEM_WIDTH else sys_w - 4
    _draw_power_meter(canvas, x_sys + 2, y_sys + 1, meter_w, meter_load, load_fg, theme, system=True)

    if state.is_desktop and load_w is None:
        sys_frac = 0.0
        sys_sub = s.not_available
    elif snap.is_waiting_smc:
        sys_frac = 0.0
        sys_sub = "Waiting SMC…" if s.lang == "en" else "等待 SMC 采样…"
    elif is_conn and rated_w > 0 and load_w is not None:
        sys_frac = min(1.0, load_w / rated_w)
        sys_sub = f"{int(round(load_w / rated_w * 100))}% of {rated_w:.0f}W"
    elif avg_load is not None and load_w is not None:
        sys_frac = min(1.0, load_w / max(peak_load, 40.0))
        sys_sub = f"{s.chart_avg.lower()} {avg_load:.1f}W"
    else:
        sys_frac = 0.0
        sys_sub = snap.mac_model

    sub_y = y_sys + sys_h - fan_rows - 2
    if has_usb and t and meter_h >= 7:
        _draw_system_split(canvas, x_sys + 2, sub_y - (2 if show_load_bar else 1), sys_w - 4,
                           load_w, t, theme, bar=show_load_bar)
    elif meter_h >= 7:
        bar_y = y_sys + 4
        canvas.draw_hbar_gradient(x_sys + 2, bar_y, sys_w - 4, sys_frac, start_fg=theme.load_dim,
                                  end_fg=theme.load, track_fg=theme.track)
        if sub_y > bar_y + 1:
            canvas.put_centered(x_sys + 2, bar_y + 1, sys_w - 4, sys_sub, fg=theme.muted)
    if meter_h >= 6:
        if not snap.is_waiting_smc and (snap.components.cpu_w is not None or snap.components.gpu_w is not None):
            _draw_components(canvas, x_sys + 1, sub_y, sys_w - 2, snap.components, theme)
        else:
            canvas.put_centered(x_sys + 2, sub_y, sys_w - 4, sys_sub, fg=theme.muted)

    # RPM uses its own scale per fan.
    fan_x, fan_w = x_sys + 2, sys_w - 4
    for i, fan in enumerate(snap.fans[:fan_rows], 1):
        row = sub_y + i
        if i == fan_rows and len(snap.fans) > fan_rows:
            remaining = len(snap.fans) - i + 1
            more = f"+{remaining} fans" if s.lang == "en" else f"另有 {remaining} 个风扇"
            canvas.put_centered(fan_x, row, fan_w, more, fg=theme.muted)
            break
        label = f"FAN {fan.number}" if s.lang == "en" else f"风扇 {fan.number}"
        value = f"{fan.rpm} RPM"
        label_w = canvas.put_text(fan_x, row, label, fg=theme.muted)
        bar_w = fan_w - label_w - max(8, len(value)) - 2
        if fan.maximum and bar_w >= 2:
            canvas.draw_hbar_gradient(fan_x + label_w + 1, row, bar_w, fan.rpm / fan.maximum,
                                      theme.accent_dim, theme.accent, theme.track)
        canvas.put_right(fan_x, row, fan_w, value, fg=theme.text if fan.rpm else theme.muted, bold=bool(fan.rpm))

    if t and t.usb_outputs:
        if grid.usb:
            draw_usb_flow(canvas, x_sys + sys_w + grid.usb_gap, y + (h - grid.usb_h) // 2,
                          grid.usb, grid.usb_h, t, state, gap=grid.usb_gap, horizontal=True)
        else:
            gap = grid.bridge if stacked else 1
            draw_usb_flow(canvas, x_sys, y_sys + sys_h + gap, sys_w, grid.usb_h, t, state,
                          gap=gap, horizontal=False)

    # =========================================================================
    # Vertical Connector: INPUT ──▼──▶ BATTERY
    # =========================================================================
    vx = x_left + battery_w // 2
    if net_w is not None and net_w > 0.1 and meter_net is not None:
        canvas.put_char(vx, y_in + in_h - 1, "┬", fg=theme.good, bold=True)
        bridge_h = y_batt - y_bridge
        for i in range(bridge_h):
            canvas.put_pulse(vx, y_bridge + i, "┃", theme.good, period=bridge_h + 1, offset=i)
        chg_lbl = f"CHG +{meter_net:.1f}W" if s.lang == "en" else f"充入 +{meter_net:.1f}W"
        label_x = vx - text_width(chg_lbl) - 1 if stacked else vx + 2
        canvas.put_text(label_x, y_bridge + bridge_h // 2, chg_lbl, fg=theme.good, bold=True)

    # =========================================================================
    # Bottom-Left Unified Card: BATTERY (% + mAh + HP │ ±W + V/A │ cells)
    # =========================================================================
    _draw_battery_card(canvas, x_left, y_batt, battery_w, batt_h, state, meter_net)

    # =========================================================================
    # Animated S-Pipes: INPUT -> SYSTEM (cyan) & BATTERY -> SYSTEM (amber)
    # =========================================================================
    y_in_out = input_y + 1
    y_sys_in_top = y_sys + 2
    # Direct supply excludes power sent to the battery.
    direct_w = None
    if t and t.system_power_in_w and t.system_load_w and meter_load is not None:
        direct_w = min(in_w, meter_load)
    if direct_sys:
        canvas.put_char(x_left + left_w - 1, y_in_out, "├", fg=theme.accent, bold=True)
        _draw_stepped_pipe(
            canvas,
            x_wire,
            x_sys - 1,
            y_from=y_in_out,
            y_to=y_sys_in_top,
            color=theme.accent,
            label=("DIRECT" if wire_w >= _WIRE_WIDTH else "IN") if s.lang == "en" else "直供",
            watts=direct_w,
        )

    if state.is_desktop or not batt_out:
        return

    if stacked:
        if has_usb:
            # Route battery power around the USB card.
            col = x + w
            color = theme.warn
            for row in range(y_sys + sys_h - 1, y_batt + 1):
                canvas.put_char(col, row, "┃", fg=color)
            canvas.put_char(col, y_batt + 1, "╯", fg=color)
            canvas.put_char(col - 1, y_batt + 1, "├", fg=color)
            canvas.put_char(col, y_sys + sys_h - 2, "╮", fg=color)
            canvas.put_char(col - 1, y_sys + sys_h - 2, "◀", fg=color)
            return
        col = x_sys + sys_w // 2
        for row in range(y_sys + sys_h, y_batt):
            canvas.put_char(col, row, "┃", fg=theme.warn)
        canvas.put_char(col, y_sys + sys_h - 1, "▲", fg=theme.warn)
        return

    y_batt_out = y_batt + (batt_h - min(5, batt_h - 2)) // 2 + 1
    y_sys_in_bot = y_sys + sys_h - 3 if direct_sys else y_sys_in_top
    canvas.put_char(x_left + left_w - 1, y_batt_out, "├", fg=theme.warn, bold=True)
    _draw_stepped_pipe(
        canvas,
        x_wire,
        x_sys - 1,
        y_from=y_batt_out,
        y_to=y_sys_in_bot,
        color=theme.warn,
        label=("BATTERY" if wire_w >= _WIRE_WIDTH else "PWR") if s.lang == "en" else "供电",
        watts=abs(meter_net) if meter_net is not None else None,
    )


def _draw_charge_level(
    canvas: Canvas, x: int, y: int, w: int, percent: Optional[float], theme: Theme,
) -> None:
    level = max(0, min(100, percent)) if percent is not None else None
    value = f"{level:.0f}" if level is not None else "—"
    color = level_color(level, theme)
    number_w = big_value_width(value, "%")
    if w < number_w + _MAX_BATTERY_BODY_W + 2:
        number_w = big_value_width(value, "%", tight=True)

    # Keep the icon compact even in very wide terminals. Center the whole
    # group so neither the digits nor their unit can overlap the battery.
    body_w = min(_MAX_BATTERY_BODY_W, w - number_w - 2)
    if body_w >= 4 and level is not None:
        x += (w - number_w - body_w - 2) // 2
        filled = round(body_w * level / 100)
        for row, block in enumerate(("▄", "█", "▀")):
            canvas.put_text(x, y + row, block * filled, fg=color)
            # Solid track in color, shaded empty cells in --no-color.
            empty = "░" if row == 1 else block
            canvas.put_text(x + filled, y + row, empty * (body_w - filled),
                            fg=theme.border, bg=theme.border if row == 1 else None)
        canvas.put_char(x + body_w, y + 1, "▌", fg=theme.muted)
        x += body_w + 2
        w = number_w
    canvas.draw_big_value(x, y, w, value, unit="%", fg=color, unit_fg=theme.muted)


def _draw_battery_details(
    canvas: Canvas, x: int, y: int, w: int, watts_x: int, watts_w: int,
    b: BatteryMetrics, theme: Theme,
) -> None:
    current, maximum = b.raw_current_capacity_mah, b.raw_max_capacity_mah
    if current is not None or maximum is not None:
        capacity = f"{current if current is not None else '—'}/{maximum if maximum is not None else '—'}"
        space = " " if len(capacity) + 4 <= w else ""
        canvas.put_centered(x, y, w, f"{capacity}{space}mAh", fg=theme.text)

    hp = b.health_percent
    cycles = f"{b.cycle_count} cyc" if b.cycle_count is not None else ""
    health = f"{hp:.1f}%" if hp is not None else "—"
    if hp is not None and len(health + cycles) + 4 > w:
        health = f"{hp:.0f}%"
    sep = " · " if len(health + cycles) + 6 <= w else " "
    suffix = sep + cycles if cycles else ""
    cx = x + max(0, (w - len(health + suffix) - 3) // 2)
    cx += canvas.put_text(cx, y + 1, "HP ", fg=theme.muted)
    cx += canvas.put_text(cx, y + 1, health, fg=health_color(hp, theme), bold=True)
    canvas.put_text(cx, y + 1, suffix, fg=theme.muted, max_width=x + w - cx)

    voltage = f"{b.voltage_v:.2f}V" if b.voltage_v is not None else "—V"
    amps = f"{b.current_a:+.2f}A" if b.current_a is not None else "—A"
    sep = " · " if len(voltage + amps) + 3 <= watts_w else " "
    cx = watts_x + max(0, (watts_w - len(voltage + sep + amps)) // 2)
    cx += canvas.put_text(cx, y, voltage, fg=theme.text, bold=True)
    cx += canvas.put_text(cx, y, sep, fg=theme.muted)
    canvas.put_text(cx, y, amps, fg=net_power_color(b.net_power_w, theme), bold=True)


def _draw_battery_card(
    canvas: Canvas, x_left: int, y_batt: int, left_w: int, batt_h: int,
    state: DashboardState, meter_net: Optional[float],
) -> None:
    theme, s = state.theme, state.strings
    snap = state.snapshot
    assert snap is not None
    b = snap.battery
    if b is None:
        canvas.draw_box(x_left, y_batt, left_w, batt_h, border_fg=theme.border,
                        title="BATTERY" if s.lang == "en" else "电池", title_fg=theme.muted)
        label = s.no_battery_title
        mid = y_batt + batt_h // 2
        if left_w >= text_width(label) + 16:
            start = x_left + (left_w - text_width(label) - 12) // 2
            for row, line in enumerate(("╭───────╮", "│   ×   ├╴", "╰───────╯"), mid - 1):
                canvas.put_text(start, row, line, fg=theme.border)
            canvas.put_text(start + 12, mid, label, fg=theme.muted)
        else:
            canvas.put_centered(x_left + 1, mid, left_w - 2, label, fg=theme.muted)
        return

    vx = x_left + left_w // 2
    net_w = b.net_power_w
    batt_in = (net_w or 0.0) > 0.1
    batt_out = (net_w or 0.0) < -0.1
    s_col = status_color(snap.status, theme)
    net_c = net_power_color(net_w, theme)

    reason = snap.charge_reason
    if snap.is_waiting_smc:
        batt_title = "BATTERY · SYNC" if s.lang == "en" else "电池 · 同步中"
        batt_border = theme.warn
    elif reason:
        prefix = "BATTERY · " if s.lang == "en" else "电池 · "
        batt_title = prefix + s.charge_label(reason)
        if batt_in and text_width(batt_title) + 4 > left_w // 2:
            batt_title = prefix + s.charge_label(reason, compact=True)
        if reason not in (ChargeReason.FULL, ChargeReason.PAUSED):
            s_col = theme.warn
        batt_border = s_col
    elif batt_in:
        batt_title = "BATTERY · CHG" if s.lang == "en" else "电池 · 充入"
        batt_border = theme.good
    elif batt_out:
        batt_title = "BATTERY · OUT" if s.lang == "en" else "电池 · 放电"
        batt_border = theme.warn
    else:
        batt_title = "BATTERY · IDLE" if s.lang == "en" else "电池 · 待机"
        batt_border = level_color(b.level_percent, theme)

    if b.estimated_minutes is not None:
        eta_tag = format_duration(b.estimated_minutes, s.hours_unit, s.minutes_unit)
    elif reason == ChargeReason.PAUSED and snap.charger and snap.charger.not_charging_reason:
        eta_tag = f"0x{snap.charger.not_charging_reason:X}"
    elif reason:
        eta_tag = ""
    else:
        eta_tag = s.status_text(snap.status)

    inner_bx = x_left + 2
    inner_bw = max(10, left_w - 4)
    inner_bh = min(5, max(3, batt_h - 2))
    meter_y = y_batt + (batt_h - inner_bh) // 2
    show_cells = bool(b.cell_voltages_mv) and inner_bw >= _MIN_WITH_CELLS
    device = b.device_name if left_w >= 54 or not eta_tag else None
    temp = f"{b.temperature_c:.1f}°C" if not show_cells and b.temperature_c is not None else None
    # Leave the middle column clear for the incoming charge arrow. Drop the
    # chip name before the ETA, temperature or an unfamiliar reason code.
    budget = min(left_w // 2, left_w - text_width(batt_title) - 9)
    if batt_in:
        budget = min(budget, left_w - left_w // 2 - 5)
    batt_right = ""
    for parts in ((temp, device, eta_tag), (temp, eta_tag), (eta_tag,), (temp,)):
        candidate = " · ".join(part for part in parts if part)
        if candidate and text_width(candidate) <= budget:
            batt_right = candidate
            break

    canvas.draw_box(
        x_left,
        y_batt,
        left_w,
        batt_h,
        border_fg=batt_border,
        title=batt_title,
        title_fg=s_col,
        right_label=batt_right,
        right_fg=s_col,
        rounded=True,
    )
    if batt_in:
        canvas.put_char(vx, y_batt, "▼", fg=theme.good, bold=True)

    # Center the meters and optional cell readings together on wide screens.
    cell_w = 0
    aligned = show_cells and inner_bw >= 60
    if show_cells:
        if aligned:
            level_w, cell_w = _meter_columns(inner_bw)
        else:
            cell_w = min(11, inner_bw - _MIN_METERS_W - 3)
        inner_bw -= cell_w + 3
    main_w = min(inner_bw, _MAX_METERS_W)
    inner_bx += (inner_bw - main_w) // 2
    if cell_w:
        _draw_cells(canvas, inner_bx + main_w + 3, meter_y, cell_w, inner_bh, b, theme, s.lang)

    net_num = _fmt_big_watts(meter_net, main_w - 3 - _MIN_LEVEL_W, signed_plus=True)
    net_min = max(_MIN_VA_W, big_value_width(net_num, "W", tight=True))
    level_min = _FULL_LEVEL_W if (b.level_percent or 0) >= 99.5 else _MIN_LEVEL_W
    if not aligned:
        level_w = min(main_w - 3 - net_min, max(level_min, (main_w - 2) // 2))
    watt_x = inner_bx + level_w + 3
    watt_w = main_w - level_w - 3
    for row in range(inner_bh):
        canvas.put_char(watt_x - 2, meter_y + row, "│", fg=theme.border, dim=True)
    _draw_charge_level(canvas, inner_bx, meter_y, level_w, b.level_percent, theme)
    canvas.draw_big_value(watt_x, meter_y, watt_w, net_num, unit="W", fg=net_c, unit_fg=theme.muted)
    if inner_bh >= 5:
        _draw_battery_details(canvas, inner_bx, meter_y + 3, level_w, watt_x, watt_w, b, theme)


def _numeric_columns(x: int, w: int) -> tuple[int, int]:
    """Keep the three numeric columns aligned across the two right-hand panels."""
    width = min(11, max(9, w // 6))
    return x + w - 2 - 3 * width, width


def _draw_top_consumers_panel(canvas: Canvas, x: int, y: int, w: int, h: int, state: DashboardState) -> None:
    """Graphical horizontal bar chart of top power consumers (apps + Display + USB-C PowerOut)."""
    theme = state.theme
    s = state.strings
    snap = state.snapshot

    load_w = snap.effective_system_load_w if snap else None
    meter_load, _ = state.meter_split
    right_lbl = f"~{meter_load:.1f}W" if (meter_load is not None and meter_load > 0) else None
    if state.is_desktop and load_w is None:
        right_lbl = s.energy_impact
    title = "TOP CONSUMERS" if s.lang == "en" else "耗电排行"

    items = list(state.consumers or ())
    if snap and snap.telemetry:
        for output in snap.telemetry.usb_outputs:
            if output.power_mw is not None and output.power_mw > 0:
                label = output.port.label + (" Out" if s.lang == "en" else " 输出")
                items.append(PowerConsumer(name=label, energy_impact=0.0, kind="hardware", exact_watts=output.power_w))

    canvas.draw_box(x, y, w, h, border_fg=theme.border, title=title, title_fg=theme.muted,
                    right_label=right_lbl, right_fg=theme.load)
    inner_x = x + 2
    inner_w = max(10, w - 4)
    max_rows = h - 2
    if not items:
        if state.consumers is None:
            message = "Sampling top energy..." if s.lang == "en" else "正在采集耗电排行…"
        else:
            message = "No process data" if s.lang == "en" else "暂无进程数据"
        canvas.put_centered(inner_x, y + h // 2, inner_w, message, fg=theme.muted)
        return

    # Allocate proportional estimated Watts across process consumers based on Energy Impact share
    total_impact = sum(c.energy_impact for c in items if c.exact_watts is None)
    measured_w = sum(c.exact_watts for c in items if c.exact_watts is not None)
    allocatable_w = max(0.0, (load_w or 0.0) - measured_w)

    # Compute display weight for sorting & bar scaling
    scored: list[tuple[PowerConsumer, float, Optional[float]]] = []
    for c in items:
        if c.exact_watts is not None:
            est_w: Optional[float] = c.exact_watts
            weight = c.exact_watts
        else:
            est_w = (allocatable_w * (c.energy_impact / total_impact)) if (total_impact > 0 and allocatable_w > 0) else None
            weight = est_w if est_w is not None else c.energy_impact
        scored.append((c, weight, est_w))

    scored.sort(key=lambda pair: pair[1], reverse=True)
    detailed = w >= 54 and max_rows >= 5
    cpu_x, col_w = _numeric_columns(x, w)
    impact_x = cpu_x + col_w
    power_x = impact_x + col_w
    first_y = y + 1
    if detailed:
        canvas.put_text(inner_x + 2, first_y, "Consumer" if s.lang == "en" else "耗电项", fg=theme.muted)
        canvas.put_right(cpu_x, first_y, col_w, "CPU %", fg=theme.muted)
        canvas.put_right(impact_x, first_y, col_w, "Impact" if s.lang == "en" else "能耗影响", fg=theme.muted)
        canvas.put_right(power_x, first_y, col_w, "Power" if s.lang == "en" else "功率", fg=theme.muted)
        header_h = 2
        first_y += header_h
        max_rows -= header_h

    visible = scored[:max_rows]
    top_weight = max((w_val for _, w_val, _ in visible), default=1.0)
    top_weight = max(top_weight, 0.01)

    # Detailed rows always keep name, bar and numbers on one line: a stride
    # that flips with the consumer count makes the whole panel jump between
    # layouts. Compact mode may still give each bar its own row.
    stride = 1 if detailed else min(3, max_rows // len(visible))
    val_w = 11 if inner_w >= 44 else 6
    if detailed:
        name_w = min(26, max(13, (cpu_x - inner_x - 3) // 2))
        bar_x = inner_x + 3 + name_w
        bar_w = cpu_x - bar_x - 1
    elif stride > 1:
        name_w = inner_w - val_w - 3
        bar_x, bar_w = inner_x + 2, inner_w - 2
    else:
        name_w = max(12, min(22, int((inner_w - val_w - 4) * 0.48)))
        bar_x = inner_x + 2 + name_w + 1
        bar_w = max(0, inner_w - name_w - val_w - 4)

    for idx, (cons, weight, est_w) in enumerate(visible):
        ry = first_y + idx * stride
        if cons.kind == "display":
            c_top, c_bot = theme.accent, theme.accent_dim
        elif cons.kind == "hardware":
            c_top, c_bot = theme.warn, theme.warn_dim
        elif idx == 0:
            c_top, c_bot = theme.load, theme.load_dim
        else:
            c_top, c_bot = lerp_color(theme.load, theme.accent, 0.35), theme.load_dim

        canvas.put_text(inner_x, ry, "■ ", fg=c_top)
        # WindowServer's relative impact is distinct from the GPU counter in SYSTEM.
        name = "WindowServer" if cons.name == "Display / GPU" and snap and snap.components.gpu_w is not None else cons.name
        canvas.put_text(inner_x + 2, ry, truncate_text(name, name_w), fg=theme.text if idx < 3 else theme.muted, bold=(idx == 0))

        canvas.draw_hbar_gradient(bar_x, ry + int(stride > 1), bar_w, weight / top_weight,
                                  start_fg=c_bot, end_fg=c_top, track_fg=theme.track,
                                  track_ch="·" if detailed else "░")

        if detailed:
            measured = cons.exact_watts is not None
            cpu = "—" if measured else f"{cons.cpu_percent:.1f}"
            impact = "—" if measured else f"{cons.energy_impact:.1f}"
            canvas.put_right(cpu_x, ry, col_w, cpu, fg=theme.muted)
            canvas.put_right(impact_x, ry, col_w, impact, fg=theme.muted)
            if measured or est_w is None:
                val_txt = usb_watts(est_w)
            else:
                val_txt = "~" + usb_watts(est_w) if 0 < est_w < 0.1 else f"~{est_w:.1f}W"
            canvas.put_right(power_x, ry, col_w, val_txt, fg=c_top, bold=idx == 0 or measured)
            continue
        if cons.exact_watts is not None:
            val_txt = usb_watts(cons.exact_watts)
        elif val_w >= 11:
            if est_w is not None:
                val_txt = f"{cons.energy_impact:4.0f} ~{est_w:3.1f}W"
            else:
                val_txt = f"{cons.energy_impact:5.1f}"
        else:
            if est_w is not None:
                val_txt = f"~{est_w:.1f}W"
            else:
                val_txt = f"{cons.energy_impact:.0f}"

        canvas.put_right(inner_x, ry, inner_w, val_txt, fg=c_top if idx == 0 or cons.exact_watts is not None else theme.muted, bold=(idx == 0))


def _draw_balance_summary(
    canvas: Canvas, x: int, y: int, w: int, sample: TelemetrySample,
    modes: tuple[str, ...], state: DashboardState, show_bar: bool,
) -> None:
    """Label the lines in source → destination order at the right edge."""
    theme, s = state.theme, state.strings
    supply, load, net = sample.input_power_w, sample.system_load_w, sample.net_battery_power_w
    meter_load, meter_net = _display_split(supply, load, net)
    values = {"input": supply, "load": meter_load, "battery": meter_net}
    colors = {"input": theme.accent, "load": theme.load, "battery": net_power_color(net, theme)}
    shares: dict[str, float] = {}
    arrow_at = 1 if state.is_desktop else 0
    if len(modes) == 3:
        if net < -0.05 and supply >= 0:
            # When the battery supplies power, compare the two sources.
            modes = ("input", "battery", "load")
            arrow_at = 2
            shares = {"input": supply / (supply - net), "battery": -net / (supply - net)}
        elif supply > 0:
            # Compare both destinations to the meter, leaving any gap visible.
            arrow_at = 1
            shares = {"load": load / supply, "battery": max(0, net) / supply}

    def summary(compact: bool, padding: str, unit: str) -> list[tuple[str, Color]]:
        parts = []
        for i, mode in enumerate(modes):
            if i:
                separator = "→" if i == arrow_at else "·"
                parts.append((f"{padding}{separator}{padding}", theme.muted))
            name = s.chart_mode_label(mode)
            watts = round(values[mode], 1) or 0.0
            value = f"{watts:+.1f}" if mode == "battery" and watts else f"{watts:.1f}"
            if compact and s.lang == "en":
                name = {"input": "In", "load": "Load", "battery": "Bat"}[mode]
            marker = "■ " if len(modes) < 3 else ""
            label = f"{marker}{name} {value}{unit}"
            if mode in shares:
                pct = f"{shares[mode]:.0%}"
                label += f" {pct}" if compact else f" ({pct})"
            parts.append((label, colors[mode]))
        return parts

    # Preserve both percentages on narrow terminals. The title always includes watts.
    for compact, padding, unit in ((False, " ", "W"), (True, " ", "W"), (True, "", "W"), (True, "", "")):
        parts = summary(compact, padding, unit)
        width = sum(text_width(txt) for txt, _ in parts)
        if width <= w:
            break
    cx = x + max(0, (w - width) // 2)
    for txt, color in parts:
        cx += canvas.put_text(cx, y, txt, fg=color, bold=True, max_width=x + w - cx)
    if show_bar and shares:
        difference = supply - net - load
        if abs(difference) >= 0.1:
            gap = f" Δ {difference:.1f}W"
            canvas.put_right(x, y + 1, w, gap, fg=theme.muted)
            w -= text_width(gap)
        # Don't turn readings that exceed the input into a false 100% split.
        if sum(shares.values()) > 1.001:
            return
        canvas.draw_hline(x, y + 1, w, "━", fg=theme.border)
        offset = 0
        total = 0.0
        for key, fraction in shares.items():
            total += fraction
            end = round(total * w)
            canvas.draw_hline(x + offset, y + 1, end - offset, "━", fg=colors[key])
            if 0 < offset < end:
                canvas.put_char(x + offset, y + 1, "╺", fg=colors[key])
            offset = end


def _power_scale(values: list[float], h: int) -> tuple[int, float]:
    """Fit both sides of zero with the same watts per row, even in discharge."""
    high, low = max(0.0, max(values)), max(0.0, -min(values))
    rows = h - 1
    zero = round(rows * high / (high + low)) if high + low else rows
    if high and low:
        zero = max(1, min(rows - 1, zero))
    step = max(high / max(1, zero), low / max(1, rows - zero))
    # Round the larger end of the scale to a multiple of 5 or 10 watts.
    extent = max(zero, rows - zero)
    unit = 5 if step * extent <= 40 else 10
    limit = max(1, math.ceil(step * extent / unit)) * unit
    return zero, limit / extent


def _power_y(value: float, zero: int, step: float, floor_w: int = 0) -> int:
    """Map watts to a Braille pixel, keeping nonzero values off the zero axis."""
    py = round((zero - (value - floor_w) / step) * 4 + 1.5)
    if floor_w:
        return py
    if value > 0:
        return min(py, 4 * zero - 1)
    if value < 0:
        return max(py, 4 * zero + 4)
    return py


def _draw_power_axes(
    canvas: Canvas, x: int, y: int, w: int, h: int, zero: int, step: float, theme: Theme,
    *, divisions: int, floor_w: int = 0,
) -> None:
    for row in range(h):
        canvas.put_char(x - 1, y + row, "│", fg=theme.border)
    for span, direction in ((zero, 1), (h - 1 - zero, -1)):
        if not span:
            continue
        ticks = 5 if floor_w else max(1, min(6, span // 3))
        for i in range(1, ticks + 1):
            offset = direction * span * i / ticks
            ry = y + zero - round(offset)
            watts = floor_w + offset * step
            label = _fmt_clean(watts)
            if len(label) > 4:
                label = f"{watts:.0f}"
            canvas.put_right(x - 6, ry, 4, label, fg=theme.muted)
            canvas.put_char(x - 1, ry, "┤", fg=theme.border)
            if i < ticks:
                for col in range(2, w, 4):
                    if canvas.grid[ry][x + col].ch == " ":
                        canvas.put_char(x + col, ry, "·", fg=theme.border)

    if floor_w:
        canvas.put_right(x - 6, y + h - 1, 4, f"{floor_w}W", fg=theme.muted)
        canvas.put_char(x - 1, y + h - 1, "┤", fg=theme.border)
        return
    canvas.put_right(x - 6, y + zero, 4, "0W", bold=True, fg=theme.text, reverse=True)
    canvas.put_char(x - 1, y + zero, "┣", fg=theme.muted, bold=True)
    canvas.draw_hline(x, y + zero, w, "━", fg=theme.muted)
    canvas.put_char(x + w - 1, y + zero, "┫", fg=theme.muted)
    if w >= 32:
        for i in range(1, divisions):
            canvas.put_char(x + i * w // divisions, y + zero, "╋", fg=theme.muted)


def _history_window(state: DashboardState, width: int) -> list[TelemetrySample]:
    """End at the selected sample, leaving unsampled time empty on the left."""
    history = state.history
    if not history:
        return []
    end = state.replay_index if state.replay_index is not None else len(history) - 1
    start = history[end].timestamp - timedelta(seconds=state.history_duration(width))
    first = end
    while first > 0 and start <= history[first - 1].timestamp <= history[first].timestamp:
        first -= 1
    return history[first:end + 1]


def _history_series(samples: list[TelemetrySample]) -> dict[str, list[float]]:
    return {
        "input": [pt.input_power_w for pt in samples],
        "load": [pt.system_load_w for pt in samples],
        "battery": [pt.net_battery_power_w for pt in samples],
    }


def _draw_window_stats(canvas: Canvas, x: int, y: int, w: int, h: int, state: DashboardState) -> None:
    """Summarize the same samples as the history plot, including during replay."""
    theme, s = state.theme, state.strings
    samples = _history_window(state, canvas.width)
    title = "POWER STATS (W)" if s.lang == "en" else "功率统计 (W)"
    span = (samples[-1].timestamp - samples[0].timestamp).total_seconds() if samples else 0
    count = f"{len(samples)} 个样本"
    if s.lang == "en":
        count = "1 sample" if len(samples) == 1 else f"{len(samples)} samples"
    canvas.draw_box(x, y, w, h, border_fg=theme.border, title=title, title_fg=theme.muted,
                    right_label=f"{span:.0f}s · {count}" if samples else None, right_fg=theme.muted)
    if not samples:
        canvas.put_centered(x + 2, y + h // 2, w - 4, s.chart_waiting, fg=theme.muted)
        return

    series = _history_series(samples)
    colors = {"input": theme.accent, "load": theme.load}
    if not state.is_desktop:
        colors["battery"] = net_power_color(series["battery"][-1], theme)
    numbers_x, col_w = _numeric_columns(x, w)
    trend_x = x + 14
    trend_w = numbers_x - trend_x - 1
    headers = ("Min" if s.lang == "en" else "最低", s.chart_avg, s.chart_peak)
    canvas.put_text(x + 4, y + 1, "Meter" if s.lang == "en" else "项目", fg=theme.muted)
    canvas.put_centered(trend_x, y + 1, trend_w, "Trend" if s.lang == "en" else "趋势", fg=theme.muted)
    for i, header in enumerate(headers):
        canvas.put_right(numbers_x + i * col_w, y + 1, col_w, header, fg=theme.muted)

    # Each sparkline spans its own observed range. Keep real sample spacing.
    xs = [round((pt.timestamp - samples[0].timestamp).total_seconds() / span * (2 * trend_w - 1))
          if span else 2 * trend_w - 1 for pt in samples]
    stride = (h - 3) // len(colors)
    line_h = min(3, stride - 1)
    for i, (mode, color) in enumerate(colors.items()):
        row = y + 2 + (2 * i + 1) * (h - 3) // (2 * len(colors))
        canvas.put_text(x + 2, row, "■ " + s.chart_mode_label(mode), fg=color, bold=True)
        values = series[mode]
        low, high = min(values), max(values)
        for j, value in enumerate((low, sum(values) / len(values), high)):
            canvas.put_right(numbers_x + j * col_w, row, col_w, f"{value:.1f}",
                             fg=color if j == 1 else theme.text, bold=j == 1)
        spark = BrailleCanvas(trend_w, line_h)
        ys = [round((high - v) / (high - low) * (spark.px_height - 1))
              if high > low else spark.px_height // 2 for v in values]
        spark.set_pixel(xs[0], ys[0], color)
        for j in range(1, len(values)):
            spark.draw_line(xs[j - 1], ys[j - 1], xs[j], ys[j], color)
        spark.blit_to(canvas, trend_x, row - line_h // 2)


def _draw_component_history(
    canvas: Canvas, x: int, y: int, w: int, h: int, samples: list[TelemetrySample],
    xs: list[int], divisions: int, state: DashboardState,
) -> None:
    """Plot the component counters on the main timeline, leaving missing samples blank."""
    theme, s = state.theme, state.strings
    series = (
        ("CPU", [pt.components.cpu_w for pt in samples], theme.accent),
        ("GPU", [pt.components.gpu_w for pt in samples], theme.load),
    )
    title = "COMPONENT POWER (W)" if s.lang == "en" else "组件功率 (W)"
    canvas.draw_hline(x - 5, y, w + 5, fg=theme.border)
    canvas.put_text(x - 5, y, f" {title} ", fg=theme.muted, bold=True)
    plot = BrailleCanvas(w, h - 1)
    zero, step = _power_scale([v for _, values, _ in series for v in values if v is not None], h - 1)
    labels = []
    for name, values, color in series:
        if all(v is None for v in values):
            continue
        prefix = "~" if name == "CPU" and samples[-1].components.cpu_from_processes else ""
        label = f"{prefix}{values[-1]:.1f}W" if values[-1] is not None else "—"
        labels.append((f"  ■ {name} {label}  ", color))
        previous = None
        for px, value in zip(xs, values):
            if value is None:
                previous = None
                continue
            py = _power_y(value, zero, step)
            if previous is None:
                plot.set_pixel(px, py, color)
            else:
                plot.draw_line(*previous, px, py, color)
            previous = (px, py)
    cx = x + (w - sum(text_width(label) for label, _ in labels)) // 2
    for label, color in labels:
        cx += canvas.put_text(cx, y, label, fg=color, bold=True)
    plot.blit_to(canvas, x, y + 1)
    _draw_power_axes(canvas, x, y + 1, w, h - 1, zero, step, theme, divisions=divisions)


def _draw_power_history(
    canvas: Canvas, x: int, y: int, w: int, h: int, state: DashboardState,
    modes: tuple[str, ...], *, battery_flow: bool = False, scale_modes: tuple[str, ...] = (),
) -> None:
    theme, s = state.theme, state.strings
    title = "POWER BALANCE (W)" if s.lang == "en" else "功率收支 (W)"
    if battery_flow:
        title = "BATTERY FLOW (W)" if s.lang == "en" else "电池净功率 (W)"
    plot_x, plot_w = x + 7, w - 9
    visible = _history_window(state, canvas.width)
    if not visible:
        canvas.draw_box(x, y, w, h, border_fg=theme.border, title=title, title_fg=theme.muted)
        message = s.not_available if state.is_desktop else s.chart_waiting
        canvas.put_centered(x + 2, y + h // 2, w - 4, message, fg=theme.muted)
        return

    duration = state.history_duration(canvas.width)
    last = visible[-1].timestamp
    first = last - timedelta(seconds=duration)
    xs = [round((pt.timestamp - first).total_seconds() * (2 * plot_w - 1) / duration) for pt in visible]
    start = f"-{duration}s"
    compact = h == 5
    replay = state.replay_index is not None
    if compact:
        label = f"{start} → 0s"
    else:
        label = f"{last:%H:%M:%S}" if replay else f"{first:%H:%M:%S}–{last:%H:%M:%S}"
    if replay:
        label = f"{s.replay_badge} {label}"
    series = _history_series(visible)
    # A fully idle battery sits at 0 W. On a tall plot, give the active
    # meters a readable range while keeping the zero reading in the legend.
    floor_w = span = 0
    if (canvas.width >= _WIDE_WIDTH and h >= 28 and not scale_modes and not replay
            and modes[:2] == ("input", "load") and not any(series["battery"])):
        active = series["input"] + series["load"]
        low, high = min(active), max(active)
        span = max(10, math.ceil((high - low + 2) / 10) * 10)
        floor_w = max(0, round((low + high - span) / 2))
        if floor_w:
            label = f"{floor_w}–{floor_w + span}W · {label}"
    canvas.draw_box(x, y, w, h, border_fg=theme.border, title=title, title_fg=theme.muted,
                    right_label=label, right_fg=theme.warn if replay else theme.muted)
    show_bar = h >= 10 and len(modes) == 3
    summary_y = y + h - 1 if compact else y + 1
    _draw_balance_summary(canvas, x + 2, summary_y, w - 4, visible[-1], modes, state, show_bar)
    plot_y = y + (1 if compact else 2) + int(show_bar)
    time_y = y + h - (2 if h >= 9 else 1)
    plot_h = time_y - plot_y
    divisions = 2 if plot_w < 120 else (4 if duration % 4 == 0 else 3)
    if compact:
        canvas.put_text(x + w - 5, y, "0s", fg=theme.text, bold=True, reverse=True)
    else:
        canvas.put_text(plot_x - 1, time_y, f" {start} ", fg=theme.muted)
        canvas.put_text(x + w - 5, time_y, "    ", fg=theme.muted)
        canvas.put_right(x, time_y, w - 2, "0s", fg=theme.text, bold=True, reverse=True)
        if plot_w >= 32:
            for i in range(1, divisions):
                tick = f" -{_fmt_clean(duration * (divisions - i) / divisions)}s "
                canvas.put_centered(plot_x + i * plot_w // divisions - 5, time_y, 10, tick, fg=theme.muted)

    if (canvas.width >= _WIDE_WIDTH and plot_h >= 40 and state.chart_mode == "all" and not scale_modes
            and any(pt.components.cpu_w is not None or pt.components.gpu_w is not None for pt in visible)):
        detail_h = plot_h // 3
        plot_h -= detail_h + 1
        _draw_component_history(canvas, plot_x, time_y - detail_h, plot_w, detail_h, visible, xs, divisions, state)

    if floor_w:
        zero, step = plot_h - 1, span / (plot_h - 1)
    else:
        zero, step = _power_scale([v for mode in scale_modes or modes for v in series[mode]], plot_h)

    plot = BrailleCanvas(plot_w, plot_h)
    for mode in modes:
        if floor_w and mode == "battery":
            continue
        values = series[mode]
        color = theme.accent if mode == "input" else theme.load
        if len(visible) == 1:
            if mode == "battery":
                color = net_power_color(values[0], theme)
            plot.set_pixel(xs[0], _power_y(values[0], zero, step, floor_w), color)
        for i in range(1, len(visible)):
            previous, value = values[i - 1], values[i]
            x0, x1 = xs[i - 1], xs[i]
            y0 = _power_y(previous, zero, step, floor_w)
            y1 = _power_y(value, zero, step, floor_w)
            if mode == "battery":
                if previous * value < 0:
                    cross = round(x0 + (x1 - x0) * previous / (previous - value))
                    cross_y = _power_y(0, zero, step)
                    plot.draw_line(x0, y0, cross, cross_y, net_power_color(previous, theme))
                    x0, y0 = cross, cross_y
                color = net_power_color(value or previous, theme)
            plot.draw_line(x0, y0, x1, y1, color)
    plot.blit_to(canvas, plot_x, plot_y)
    _draw_power_axes(canvas, plot_x, plot_y, plot_w, plot_h, zero, step, theme,
                     divisions=divisions, floor_w=floor_w)


def _draw_usb_pd_pillars(
    canvas: Canvas,
    x: int,
    y: int,
    w: int,
    h: int,
    profiles: tuple[USBPDProfile, ...],
    theme: Theme,
) -> None:
    if h < 3 or w < 8:
        return
    shown = profiles[:5]
    n = len(shown)
    max_w = max((p.max_watts or 0.0 for p in shown), default=1.0)
    max_w = max(max_w, 1.0)

    show_top_watts = h >= 4
    bar_h = (h - 2) if show_top_watts else (h - 1)
    bar_top = (y + 1) if show_top_watts else y

    slot_w = w // n
    extra = w - slot_w * n
    bar_w = max(2, min(4, slot_w - 2))

    cur_x = x + extra // 2
    for idx, prof in enumerate(shown):
        bx = cur_x + (slot_w - bar_w) // 2
        watts = prof.max_watts or 0.0
        frac = watts / max_w

        if show_top_watts:
            w_lbl = f"{watts:.0f}W" if slot_w >= 4 else f"{watts:.0f}"
            canvas.put_centered(cur_x, y, slot_w, w_lbl, fg=theme.good if prof.is_active else theme.muted, bold=prof.is_active)

        inactive_bar_c = lerp_color(theme.border, theme.muted, 0.35)
        canvas.draw_vbar(
            bx,
            bar_top,
            bar_h,
            bar_w,
            frac,
            top_fg=theme.good if prof.is_active else inactive_bar_c,
            bottom_fg=theme.good_dim if prof.is_active else inactive_bar_c,
            track_fg=theme.track,
        )

        # Tight profiles share a trailing unit so 15V and 20V stay separate.
        unit = "V" if slot_w >= 4 or idx == n - 1 else ""
        v_lbl = _fmt_clean(prof.max_voltage_v) + unit if prof.max_voltage_v is not None else "—"
        if prof.is_active:
            pad_lbl = f" {v_lbl} " if slot_w >= len(v_lbl) + 2 else v_lbl
            canvas.put_centered(cur_x, y + h - 1, slot_w, pad_lbl, fg=theme.good, bold=True, reverse=True)
        else:
            canvas.put_centered(cur_x, y + h - 1, slot_w, v_lbl, fg=theme.muted)

        cur_x += slot_w


def _draw_labeled_gauge(
    canvas: Canvas,
    x: int,
    y: int,
    w: int,
    label: str,
    fraction: float,
    value_text: str,
    start_fg: Color,
    end_fg: Color,
    theme: Theme,
) -> None:
    lbl_w = max(2, text_width(label))
    val_w = text_width(value_text)
    bar_x = x + lbl_w + 1
    bar_w = w - lbl_w - val_w - 2
    canvas.put_text(x, y, label, fg=theme.muted, bold=True)
    if bar_w > 0:
        canvas.draw_hbar_gradient(bar_x, y, bar_w, fraction, start_fg=start_fg, end_fg=end_fg, track_fg=theme.track)
    canvas.put_right(x, y, w, value_text, fg=theme.text, bold=True)


def _draw_desktop_input(canvas: Canvas, x: int, y: int, w: int, h: int, state: DashboardState) -> None:
    """Desktop power supply, with DC readings and input history instead of negotiated PD limits."""
    snap = state.snapshot
    assert snap is not None
    theme, s = state.theme, state.strings
    watts = snap.effective_input_w
    t = snap.telemetry
    voltage = t.system_voltage_in_v if t else None
    current = t.system_current_in_a if t else None
    show_va = bool(voltage or current) and w >= 34
    show_stats = bool(state.history and watts) and w >= (58 if show_va else 40)
    watt_w = min(22, w // 2) if show_va or show_stats else w
    _draw_power_meter(canvas, x, y, watt_w, watts, theme.accent if watts else theme.muted, theme)
    if h >= 4:
        label = f"{watts:.2f}W" if watts else s.not_available
        canvas.put_centered(x, y + 3, watt_w, label, fg=theme.muted)

    divider = x + watt_w + 1
    if show_va and t:
        va_w = 14 if show_stats else x + w - divider - 2
        for row in range(h):
            canvas.put_char(divider, y + row, "│", fg=theme.border)
        readings = (("V", f"{voltage:.2f}V" if voltage else "—"), ("A", t.dc_current_text))
        for row, (unit, reading) in enumerate(readings, y):
            canvas.put_text(divider + 2, row, unit, fg=theme.muted, bold=True)
            canvas.put_right(divider + 2, row, va_w, reading, fg=theme.text, bold=True)
        canvas.put_text(divider + 2, y + h - 1, "DC IN" if s.lang == "en" else "直流输入", fg=theme.muted)
        divider += va_w + 3

    if show_stats:
        for row in range(h):
            canvas.put_char(divider, y + row, "│", fg=theme.border)
        values = [pt.input_power_w for pt in state.history[-_METER_SAMPLES:]]
        peak = max(values)
        rows = [("Min" if s.lang == "en" else "最低", min(values)),
                (s.chart_avg, sum(values) / len(values)), (s.chart_peak, peak)]
        for row, (label, value) in enumerate(rows, y):
            _draw_labeled_gauge(canvas, divider + 2, row, x + w - divider - 2, label, value / max(peak, 0.01),
                                f"{value:5.1f}W", theme.accent_dim, theme.accent, theme)


def _draw_footer(canvas: Canvas, x: int, bar_y: int, width: int, state: DashboardState) -> None:
    theme = state.theme
    s = state.strings

    if state.toast_message:
        canvas.put_text(x, bar_y, state.toast_message, fg=theme.good, bold=True, max_width=width)
        return

    keys = [
        ("q", "quit" if s.lang == "en" else "退出"),
        ("←/→", s.replay_badge.lower()),
        ("+/-", "zoom" if s.lang == "en" else "缩放"),
        ("space", "pause" if s.lang == "en" else "暂停"),
        ("1/2/5", "rate" if s.lang == "en" else "频率"),
        ("g", "chart" if s.lang == "en" else "图表"),
        ("v", s.flow_toggle(state.show_top, short=True)),
        ("c", "copy" if s.lang == "en" else "复制"),
        ("t", "theme" if s.lang == "en" else "主题"),
        ("l", "lang" if s.lang == "en" else "中/EN"),
        ("?", "help" if s.lang == "en" else "帮助"),
    ]
    if state.is_desktop:
        keys = [(key, label) for key, label in keys if key != "v" and (key not in ("g", "←/→", "+/-") or state.history)]
    if state.replay_index is not None:
        keys.insert(3, ("0", s.live_badge.lower()))
    if state.is_demo:
        keys.insert(-3, ("d", "demo" if s.lang == "en" else "演示"))

    cx = x
    help_width = text_width(keys[-1][1]) + 4
    for k, desc in keys:
        item_w = text_width(k) + text_width(desc) + 3
        if k != "?" and cx + item_w > x + width - help_width:
            continue
        cx += canvas.put_text(cx, bar_y, k, fg=theme.muted, bold=True)
        cx += canvas.put_text(cx, bar_y, f" {desc}  ", fg=theme.border)


def _draw_help_modal(canvas: Canvas, width: int, height: int, state: DashboardState) -> None:
    theme = state.theme
    s = state.strings
    rows = s.help_rows(show_top=state.show_top)
    if state.is_desktop:
        graph_hint = "Cycle input and system power" if s.lang == "en" else "切换功率曲线 (全部/输入/负载)"
        rows = [(key, graph_hint if key == "g" else desc) for key, desc in rows
                if key != "v" and (key not in ("g", "← / →", "+ / -") or state.history)]
    mw = min(width - 4, 62)
    mh = min(height - 2, len(rows) + 7)
    mx = (width - mw) // 2
    my = (height - mh) // 2

    canvas.draw_box(mx, my, mw, mh, border_fg=theme.accent, title=s.help_title, title_fg=theme.text, rounded=True, clear=True)

    for idx, (key, desc) in enumerate(rows[: mh - 6]):
        ry = my + 2 + idx
        canvas.put_text(mx + 3, ry, f"{key:<11}", fg=theme.accent, bold=True)
        canvas.put_text(mx + 15, ry, desc, fg=theme.text, max_width=mw - 18)

    if mh >= len(rows) + 6:
        canvas.put_text(mx + 3, my + mh - 3, s.desktop_disclaimer if state.is_desktop else s.disclaimer, fg=theme.muted, dim=True, max_width=mw - 6)
    canvas.put_centered(mx + 2, my + mh - 2, mw - 4, s.help_close, fg=theme.muted)
