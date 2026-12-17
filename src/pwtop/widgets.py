"""Graphic-first TUI dashboard with unified power topology, power history, & PD pillars."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Optional

from .canvas import BrailleCanvas, Canvas, big_value_width, text_width, truncate_text
from .components import ComponentPower
from .i18n import Strings
from .ports import PowerPort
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

DEFAULT_WINDOW_SEC = 120
_METER_SAMPLES = 180  # Keep the live meters' original averaging window independent of replay.


@dataclass
class DashboardState:
    snapshot: Optional[PowerSnapshot]
    history: list[TelemetrySample]
    theme: Theme
    strings: Strings
    consumers: list[PowerConsumer] = field(default_factory=list)
    interval_sec: float = 2.0
    paused: bool = False
    is_demo: bool = False
    chart_mode: str = "all"  # "all" | "input" | "load" | "battery"
    right_panel_mode: str = "top"  # "top" | "battery_wave"
    anim_frame: int = 0
    show_help: bool = False
    error_message: Optional[str] = None
    toast_message: Optional[str] = None
    window_sec: int = DEFAULT_WINDOW_SEC
    replay_index: Optional[int] = None

    @property
    def is_desktop(self) -> bool:
        return self.snapshot is not None and self.snapshot.status == PowerStatus.NO_BATTERY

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


def render_dashboard(width: int, height: int, state: DashboardState) -> Canvas:
    theme = state.theme
    s = state.strings
    canvas = Canvas(width, height, fg=theme.text, bg=theme.bg)

    if width < 52 or height < 18:
        canvas.put_centered(0, max(0, height // 2 - 1), width, "pwtop", fg=theme.text, bold=True)
        canvas.put_centered(0, min(height - 1, height // 2 + 1), width, f"{width}x{height} (min 80x24)", fg=theme.warn)
        return canvas

    # Row 0: Minimal top bar
    _draw_topbar(canvas, width, state)

    body_top = 1
    body_bottom = height - 1
    body_h = max(10, body_bottom - body_top)

    snap = state.snapshot

    if state.error_message:
        canvas.put_text(2, body_top, f"! {state.error_message}", fg=theme.danger, bold=True, max_width=width - 4)
        body_top += 1
        body_h = max(8, body_bottom - body_top)

    if snap is None:
        canvas.put_centered(0, body_top + body_h // 2, width, s.chart_waiting, fg=theme.muted)
    else:
        inner_w = width - 2
        gap = 1

        # 2 crisp visual tiers (zero duplicated hardware cards):
        # 1) Unified Power Topology (Left: INPUT·ADAPTER·USB PD over BATTERY; Right: SYSTEM)
        #    with animated vertical CHG bridge & mirrored S-pipes into SYSTEM
        # 2) Lower Half: Power History (left) + Top Consumers Bar Chart (right, `v` toggles Battery Flow)
        in_h = 6 if body_h >= 24 else 5
        batt_h = 5 if state.is_desktop or body_h < 18 else 7
        # Extend the charging path only when there is room above the charts.
        bridge_h = 1 if state.is_desktop else max(1, min(3, body_h - 20))
        hero_h = in_h + bridge_h + batt_h
        chart_h = body_h - hero_h

        # --- Tier 1: Unified Power Topology (INPUT/PD + BATTERY -> SYSTEM) ---
        # Center the circuit once the connecting paths reach about 100 columns.
        hero_w = min(inner_w, 268)
        _draw_hero_cards(canvas, (width - hero_w) // 2, body_top, hero_w, hero_h, in_h, batt_h, state)
        cur_y = body_top + hero_h

        # --- Tier 2: Power History + Top Power Consumers ---
        if chart_h >= 5:
            split = inner_w >= 88 or (state.is_desktop and inner_w >= 78)
            flow = split and not state.is_desktop and state.right_panel_mode == "battery_wave"
            modes = ("input", "load") if state.is_desktop or flow else ("input", "load", "battery")
            if state.chart_mode != "all":
                modes = (state.chart_mode,)
            if state.is_desktop and (snap.effective_system_load_w is None or not state.history):
                _draw_top_consumers_panel(canvas, 1, cur_y, inner_w, chart_h, state)
            elif not split or (flow and state.chart_mode == "battery"):
                _draw_power_history(canvas, 1, cur_y, inner_w, chart_h, state, modes, battery_flow=flow)
            else:
                left_cw = (inner_w - gap) // 2 if flow else int((inner_w - gap) * 0.56)
                # Both history panels must show the same time window, even at odd widths.
                right_cw = left_cw if flow else inner_w - gap - left_cw
                right_x = width - 1 - right_cw
                scale_modes = modes + ("battery",) if flow else modes
                _draw_power_history(canvas, 1, cur_y, left_cw, chart_h, state, modes, scale_modes=scale_modes)
                if flow:
                    _draw_power_history(canvas, right_x, cur_y, right_cw, chart_h, state, ("battery",),
                                        battery_flow=True, scale_modes=scale_modes)
                else:
                    _draw_top_consumers_panel(canvas, right_x, cur_y, right_cw, chart_h, state)

    _draw_footer(canvas, width, height, state)

    if state.show_help:
        _draw_help_modal(canvas, width, height, state)

    return canvas


def _draw_topbar(canvas: Canvas, width: int, state: DashboardState) -> None:
    theme = state.theme
    s = state.strings
    snap = state.snapshot

    cx = 2
    if snap:
        hw = f"{snap.mac_model} · {snap.chip_name}" if snap.chip_name else snap.mac_model
        cx += canvas.put_text(cx, 0, hw, fg=theme.text, bold=True)
    else:
        cx += canvas.put_text(cx, 0, "pwtop", fg=theme.text, bold=True)

    if state.is_demo:
        cx += 1
        cx += canvas.put_text(cx, 0, f"[{s.demo_badge}]", fg=theme.warn, bold=True)

    dot = "●" if (not state.paused and state.anim_frame % 2 == 0) else "○"
    dot_c = theme.warn if state.paused else theme.good
    ts = snap.sample_time.strftime("%H:%M:%S") if snap else "--:--:--"
    rate = s.paused_badge.lower() if state.paused else f"{state.interval_sec:g}s"
    right_txt = f"{ts}  {rate}  {theme.name}  "
    rx = max(cx + 2, width - text_width(right_txt) - 4)
    rx += canvas.put_text(rx, 0, right_txt, fg=theme.muted)
    canvas.put_text(rx, 0, dot, fg=dot_c, bold=True)


def _draw_stepped_pipe(
    canvas: Canvas,
    x_start: int,
    x_end: int,
    y_from: int,
    y_to: int,
    active: bool,
    color: Color,
    dim_color: Color,
    frame: int,
    paused: bool,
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
        path.append((x, y_from, "━" if active else "┄"))

    if y_from == y_to:
        path.append((mid_x, y_from, "━" if active else "┄"))
    elif y_from < y_to:
        # Step DOWN: ╮ then vertical then ╰
        path.append((mid_x, y_from, "╮"))
        for y in range(y_from + 1, y_to):
            path.append((mid_x, y, "┃" if active else "┆"))
        path.append((mid_x, y_to, "╰"))
    else:
        # Step UP: ╯ then vertical then ╭
        path.append((mid_x, y_from, "╯"))
        for y in range(y_from - 1, y_to, -1):
            path.append((mid_x, y, "┃" if active else "┆"))
        path.append((mid_x, y_to, "╭"))

    # Horizontal segment 2: mid_x + 1 .. x_end - 1 at y_to, ending with ▶ at x_end
    for x in range(mid_x + 1, x_end):
        path.append((x, y_to, "━" if active else "┄"))
    path.append((x_end, y_to, "▶" if active else "┄"))

    if not active:
        for px, py, ch in path:
            canvas.put_char(px, py, ch, fg=dim_color)
        return

    # Keep a few moving dots on long runs without obscuring the elbows.
    stride = max(6, len(path) // 4)
    phase = 0 if paused else (frame % stride)
    for idx, (px, py, ch) in enumerate(path):
        is_pulse = not paused and ch in ("━", "┃") and (idx - phase) % stride == 0
        canvas.put_char(px, py, "●" if is_pulse else ch, fg=color, bold=True)

    # Optional crisp flow label placed neatly above/below the second horizontal run
    if label:
        seg2_w = x_end - mid_x
        lbl_y = (y_to - 1) if y_from < y_to else (y_to + 1)
        if watts is not None and watts >= 0.1:
            detail = f"{label}  {watts:.1f}W"
            if text_width(detail) + 2 <= seg2_w:
                label = detail
        if seg2_w >= text_width(label) + 1:
            canvas.put_centered(mid_x + 1, lbl_y, seg2_w, label, fg=color, bold=True)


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


def _port_label(port: PowerPort, s: Strings) -> str:
    location = s.port_location(port.location)
    return f"{port.label} ({location})" if location else port.label


def _usb_watts(watts: Optional[float]) -> str:
    if watts is None:
        return "—"
    return f"{watts * 1000:.0f}mW" if 0 < watts < 0.1 else f"{watts:.2f}W"


def _draw_usb_outputs(
    canvas: Canvas, x: int, y: int, w: int, h: int, telemetry: PowerTelemetry, state: DashboardState,
) -> None:
    """Show each output within SYSTEM, even when the process list is hidden."""
    theme, s = state.theme, state.strings
    outputs = telemetry.usb_outputs
    total = _usb_watts(telemetry.usb_power_out_w) if len(outputs) > 1 else None
    canvas.draw_box(x, y, w, h + 1, border_fg=theme.load_dim, title=s.usb_out, title_fg=theme.warn,
                    right_label=total, right_fg=theme.warn, rounded=True)
    canvas.put_char(x, y, "├", fg=theme.load_dim)
    canvas.put_char(x + w - 1, y, "┤", fg=theme.load_dim)
    x, w = x + 2, w - 4
    detailed = h >= 1 + 2 * len(outputs)
    for i, output in enumerate(outputs):
        row = y + 1 + i * (2 if detailed else 1)
        if i == h - 2 and len(outputs) > h - 1:
            rest = len(outputs) - i
            more = f"+{rest} ports" if s.lang == "en" else f"另有 {rest} 个接口"
            canvas.put_centered(x, row, w, more, fg=theme.muted)
            break
        port = output.port
        value = _usb_watts(output.power_w)
        label = _port_label(port, s)
        device = port.device
        room = w - len(value) - 1
        if text_width(label) > room:
            label = port.label
            device = " · ".join(filter(None, (s.port_location(port.location), device)))
        canvas.put_text(x, row, label, fg=theme.text, max_width=room)
        canvas.put_right(x, row, w, value, fg=theme.warn, bold=True)
        if detailed:
            canvas.put_text(x, row + 1, device, fg=theme.muted, max_width=w)
            if output.voltage_mv is not None and output.current_ma is not None:
                ma = output.current_ma
                current = f"{ma}mA" if ma < 1000 else f"{ma / 1000:.2f}A"
                va = f"{output.voltage_mv / 1000:.2f}V × {current}"
                if text_width(device) + len(va) + 1 <= w:
                    canvas.put_right(x, row + 1, w, va, fg=theme.muted)


def _draw_hero_cards(
    canvas: Canvas,
    x: int,
    y: int,
    w: int,
    h: int,
    in_h: int,
    batt_h: int,
    state: DashboardState,
) -> None:
    """Unified Power Topology — all adapter/PD and battery/capacity metrics merged directly into the circuit cards."""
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

    # Past 128 columns give three fifths of the extra space to the paths,
    # then split the remaining columns between the two sides.
    base_w = min(w, 128)
    wire_w = max(8, int(base_w * 0.11))
    sys_w = max(21, int((base_w - wire_w) * 0.28))
    extra = w - base_w
    extra_wire = extra * 3 // 5
    wire_w += extra_wire
    sys_w += (extra - extra_wire) // 2
    # Give the chip icon and a two-digit reading up to 26 columns.
    # Use the connector space first on narrow screens.
    min_left = _MIN_WITH_CELLS + 4 if b and b.cell_voltages_mv else _MIN_METERS_W + 4
    extra_sys = max(0, min(26, w - min_left - 4) - sys_w)
    sys_w += extra_sys
    wire_w = max(4, min(max(8, wire_w - extra_sys), w - sys_w - min_left))
    left_w = w - wire_w - sys_w
    # Below the usual 80-column minimum, give the two battery meters
    # the full row if they would otherwise push SYSTEM off-screen.
    stacked = not state.is_desktop and left_w < _MIN_METERS_W + 4
    if stacked:
        left_w = w // 2 + 2
        sys_w = w - left_w - wire_w
    battery_w = w if stacked else left_w

    x_left = x
    x_wire = x_left + left_w
    x_sys = x_wire + wire_w

    y_in = y
    y_bridge = y_in + in_h
    y_batt = y + h - batt_h

    # SYSTEM card vertically centered beside the left stack
    system_space = y_batt - y - 1 if stacked else h
    # The load bar needs two rows, including a clear row below the chip pins.
    show_load_bar = (state.is_desktop or h >= 14) and system_space >= 8
    meter_h = 8 if show_load_bar else min(6, system_space)
    fan_rows = min(len(snap.fans), system_space - meter_h)
    outputs = t.usb_outputs if t else ()
    free_rows = system_space - meter_h - fan_rows
    out_h = 0
    if outputs and free_rows >= 2:
        details = any(o.port.device or o.port.location or o.voltage_mv is not None for o in outputs)
        detailed = details and free_rows > 1 + 2 * len(outputs)
        out_h = min(free_rows, 1 + len(outputs) * (2 if detailed else 1))
    # Leave a row below the title when it won't displace a sensor reading.
    top_gap = int(out_h < free_rows)
    sys_h = meter_h + fan_rows + out_h + top_gap
    y_sys = y if stacked else y + (h - sys_h) // 2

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
            port = _port_label(c.input_port, s)
            name = c.input_port.device or name
            # Prefer a physical port and the adapter limit on narrow screens.
            if text_width(in_title + " · " + port) + 9 + 18 > left_w:
                in_title = "INPUT" if s.lang == "en" else "电源输入"
            in_title += " · " + port
        max_right_w = min(left_w // 2, left_w - text_width(in_title) - 9)
        if name:
            suffix = f" · {w_tag}" if w_tag and w_tag not in name else ""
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
    inner_ih = max(3, in_h - 2)

    if state.is_desktop:
        _draw_desktop_input(canvas, inner_ix, y_in + 1, inner_iw, inner_ih, state)
    elif not is_conn or not c:
        _draw_power_meter(canvas, inner_ix, y_in + 1, inner_iw, 0.0, theme.muted, theme)
    else:
        has_va = bool(
            (t and (t.system_voltage_in_v is not None or t.system_current_in_a is not None))
            or c.negotiated_voltage_v is not None
            or c.negotiated_current_a is not None
        )
        show_pd = bool(profiles) and inner_iw >= 62 and inner_ih >= 4
        show_va = has_va and inner_iw >= 40

        if show_pd and show_va:
            min_pd = 25 if len(profiles) >= 5 else 20
            max_pd = 32 if len(profiles) >= 5 else 28
            watt_w = max(21, min(24, int(inner_iw * 0.33)))
            pd_w = max(min_pd, min(max_pd, int(inner_iw * (0.36 if len(profiles) >= 5 else 0.32))))
            # Preserve 15 cells for volts/amps plus the two dividers.
            pd_w = min(pd_w, inner_iw - watt_w - 21)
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
        _draw_power_meter(canvas, inner_ix, y_in + 1, watt_w, in_live_w, in_num_fg, theme)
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
                canvas.put_centered(inner_ix, y_in + 4, watt_w, truncate_text(sub_lbl, watt_w), fg=theme.muted)

        # Zone 2: Live V / A gauges and estimated adapter efficiency
        if show_va:
            for r in range(inner_ih):
                canvas.put_char(div1_x, y_in + 1 + r, "│", fg=theme.border, dim=True)

            v_live = t.system_voltage_in_v if t else None
            v_max = c.negotiated_voltage_v or 20.0
            v_frac = (v_live / v_max) if (v_live is not None and v_max > 0) else 0.0
            v_txt = f"{v_live:.1f}/{v_max:.0f}V" if v_live is not None else f"—/{v_max:.0f}V"
            _draw_labeled_gauge(canvas, va_x, y_in + 1, va_w, "V", v_frac, v_txt, theme.accent_dim, theme.accent, theme)

            a_live = t.system_current_in_a if t else None
            a_max = c.negotiated_current_a or 5.0
            a_frac = (a_live / a_max) if (a_live is not None and a_max > 0) else 0.0
            a_txt = f"{a_live:.2f}/{a_max:.1f}A" if a_live is not None else f"—/{a_max:.1f}A"
            _draw_labeled_gauge(canvas, va_x, y_in + 2, va_w, "A", a_frac, a_txt, theme.accent_dim, theme.good if a_frac < 0.85 else theme.warn, theme)

            meta_y = y_in + 4 if inner_ih >= 4 else y_in + 3
            meta = ""
            if t and t.adapter_efficiency is not None:
                meta = f"{s.adapter_efficiency} ≈{t.adapter_efficiency:.0%}"
                if text_width(meta) > va_w:
                    meta = f"AC→DC ≈{t.adapter_efficiency:.0%}"
            elif c.negotiated_voltage_v and c.negotiated_current_a:
                meta = f"PD {c.negotiated_voltage_v:.0f}V×{c.negotiated_current_a:.1f}A"
            if meta:
                canvas.put_text(va_x, meta_y, meta, fg=theme.muted, max_width=va_w)

        # Zone 3: Ascending USB PD Pillar Chart
        if show_pd:
            for r in range(inner_ih):
                canvas.put_char(div2_x, y_in + 1 + r, "│", fg=theme.border, dim=True)
            _draw_usb_pd_pillars(canvas, pd_x, y_in + 1, pd_w, inner_ih, profiles, theme)

    # =========================================================================
    # Vertical Connector: INPUT ──▼──▶ BATTERY
    # =========================================================================
    vx = x_left + battery_w // 2
    if net_w is not None and net_w > 0.1 and meter_net is not None:
        canvas.put_char(vx, y_in + in_h - 1, "┬", fg=theme.good, bold=True)
        bridge_h = y_batt - y_bridge
        for i in range(bridge_h):
            pulse = not state.paused and state.anim_frame % (bridge_h + 1) == i
            canvas.put_char(vx, y_bridge + i, "●" if pulse else "┃", fg=theme.good, bold=True)
        chg_lbl = f"CHG +{meter_net:.1f}W" if s.lang == "en" else f"充入 +{meter_net:.1f}W"
        label_x = vx - text_width(chg_lbl) - 1 if stacked else vx + 2
        canvas.put_text(label_x, y_bridge + bridge_h // 2, chg_lbl, fg=theme.good, bold=True)
    elif b:
        for row in range(y_bridge, y_batt):
            canvas.put_char(vx, row, "┆", fg=theme.muted)

    # =========================================================================
    # Bottom-Left Unified Card: BATTERY (% + mAh + HP │ ±W + V/A │ cells)
    # =========================================================================
    _draw_battery_card(canvas, x_left, y_batt, battery_w, batt_h, state, meter_net)

    # =========================================================================
    # Right Card: SYSTEM LOAD WATTS
    # =========================================================================
    recent = state.history[-_METER_SAMPLES:]
    avg_load = sum(pt.system_load_w for pt in recent) / len(recent) if recent else None
    peak_load = max((pt.system_load_w for pt in recent), default=0.0)
    sys_right = f"~{avg_load:.0f}W" if avg_load is not None else None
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
        title="SYSTEM" if s.lang == "en" else "整机负载",
        title_fg=theme.load,
        right_label=sys_right,
        right_fg=theme.muted,
        rounded=True,
    )
    load_fg = theme.muted if load_w is None else theme.load
    meter_w = sys_w - 3 if sys_w == 21 else sys_w - 4
    _draw_power_meter(canvas, x_sys + 2, y_sys + 1 + top_gap, meter_w, meter_load, load_fg, theme, system=True)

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

    sub_y = y_sys + sys_h - fan_rows - out_h - 2
    if show_load_bar:
        canvas.draw_hbar_gradient(x_sys + 2, sub_y - 1, sys_w - 4, sys_frac, start_fg=theme.load_dim, end_fg=theme.load, track_fg=theme.track)
    if meter_h >= 6:
        if not snap.is_waiting_smc and (snap.components.cpu_w is not None or snap.components.gpu_w is not None):
            _draw_components(canvas, x_sys + 1, sub_y, sys_w - 2, snap.components, theme)
        else:
            canvas.put_centered(x_sys + 2, sub_y, sys_w - 4, sys_sub, fg=theme.muted)

    # Grow within the existing top tier. RPM uses its own scale per fan.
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
        bar_w = fan_w - label_w - len(value) - 2
        if fan.maximum and bar_w >= 2:
            canvas.draw_hbar_gradient(fan_x + label_w + 1, row, bar_w, fan.rpm / fan.maximum,
                                      theme.accent_dim, theme.accent, theme.track)
        canvas.put_right(fan_x, row, fan_w, value, fg=theme.text if fan.rpm else theme.muted, bold=bool(fan.rpm))

    if out_h and t:
        _draw_usb_outputs(canvas, x_sys, sub_y + fan_rows + 1, sys_w, out_h, t, state)

    # =========================================================================
    # Animated S-Pipes: INPUT -> SYSTEM (cyan) & BATTERY -> SYSTEM (amber)
    # =========================================================================
    y_in_out = y_in + (in_h - 1) // 2
    y_sys_in_top = y_in_out if stacked else y_sys + sys_h // 3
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
        active=direct_sys,
        color=theme.accent,
        dim_color=theme.border,
        frame=state.anim_frame,
        paused=state.paused,
        label=("DIRECT" if wire_w >= 36 else "IN") if s.lang == "en" else "直供",
        watts=direct_w,
    )

    if state.is_desktop:
        return

    if stacked:
        col = x_sys + sys_w // 2
        for row in range(y_sys + sys_h, y_batt):
            canvas.put_char(col, row, "┃" if batt_out else "┆", fg=theme.warn if batt_out else theme.border)
        if batt_out:
            canvas.put_char(col, y_sys + sys_h - 1, "▲", fg=theme.warn)
        return

    y_batt_out = y_batt + batt_h // 2
    y_sys_in_bot = y_sys + sys_h - 1 - sys_h // 3
    if batt_out:
        canvas.put_char(x_left + left_w - 1, y_batt_out, "├", fg=theme.warn, bold=True)
    _draw_stepped_pipe(
        canvas,
        x_wire,
        x_sys - 1,
        y_from=y_batt_out,
        y_to=y_sys_in_bot,
        active=batt_out,
        color=theme.warn,
        dim_color=theme.border,
        frame=state.anim_frame,
        paused=state.paused,
        label=("BATTERY" if wire_w >= 36 else "PWR") if s.lang == "en" else "供电",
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
    inner_bh = max(3, batt_h - 2)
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
    if show_cells:
        cell_w = 14 if inner_bw >= 67 else min(11, inner_bw - _MIN_METERS_W - 3)
        inner_bw -= cell_w + 3
    main_w = min(inner_bw, _MAX_METERS_W)
    inner_bx += (inner_bw - main_w) // 2
    if cell_w:
        _draw_cells(canvas, inner_bx + main_w + 3, y_batt + 1, cell_w, inner_bh, b, theme, s.lang)

    net_num = _fmt_big_watts(meter_net, main_w - 3 - _MIN_LEVEL_W, signed_plus=True)
    net_min = max(_MIN_VA_W, big_value_width(net_num, "W", tight=True))
    level_min = _FULL_LEVEL_W if (b.level_percent or 0) >= 99.5 else _MIN_LEVEL_W
    level_w = min(main_w - 3 - net_min, max(level_min, (main_w - 2) // 2))
    watt_x = inner_bx + level_w + 3
    watt_w = main_w - level_w - 3
    meter_y = y_batt + 1
    for row in range(inner_bh):
        canvas.put_char(watt_x - 2, meter_y + row, "│", fg=theme.border, dim=True)
    _draw_charge_level(canvas, inner_bx, meter_y, level_w, b.level_percent, theme)
    canvas.draw_big_value(watt_x, meter_y, watt_w, net_num, unit="W", fg=net_c, unit_fg=theme.muted)
    if inner_bh >= 5:
        _draw_battery_details(canvas, inner_bx, meter_y + 3, level_w, watt_x, watt_w, b, theme)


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

    canvas.draw_box(
        x,
        y,
        w,
        h,
        border_fg=theme.border,
        title=title,
        title_fg=theme.muted,
        right_label=right_lbl,
        right_fg=theme.load,
        rounded=True,
    )

    inner_x = x + 2
    inner_w = max(10, w - 4)
    max_rows = max(1, h - 2)

    # Combine process energy consumers + measured USB-C PowerOut hardware consumers
    items: list[PowerConsumer] = list(state.consumers)
    if snap and snap.telemetry:
        for output in snap.telemetry.usb_outputs:
            if output.power_mw is not None and output.power_mw > 0:
                label = output.port.label + (" Out" if s.lang == "en" else " 输出")
                items.append(PowerConsumer(name=label, energy_impact=0.0, kind="hardware", exact_watts=output.power_w))

    if not items:
        canvas.put_centered(
            inner_x,
            y + h // 2,
            inner_w,
            "Sampling top energy..." if s.lang == "en" else "正在采集耗电排行…",
            fg=theme.muted,
        )
        return

    # Allocate proportional estimated Watts across process consumers based on Energy Impact share
    total_impact = sum(c.energy_impact for c in items if c.exact_watts is None)
    usb_total = sum(c.exact_watts for c in items if c.exact_watts is not None)
    allocatable_w = max(0.0, (load_w or 0.0) - usb_total) if load_w is not None else 0.0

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
    visible = scored[:max_rows]
    top_weight = max((w_val for _, w_val, _ in visible), default=1.0)
    top_weight = max(top_weight, 0.01)

    # Column widths: [dot 2] [name] [bar] [value]
    val_w = 11 if inner_w >= 44 else 6
    name_w = max(12, min(22, int((inner_w - val_w - 4) * 0.48)))
    bar_w = max(6, inner_w - 2 - name_w - 1 - val_w - 1)

    for idx, (cons, weight, est_w) in enumerate(visible):
        ry = y + 1 + idx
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

        bar_x = inner_x + 2 + name_w + 1
        canvas.draw_hbar_gradient(bar_x, ry, bar_w, weight / top_weight, start_fg=c_bot, end_fg=c_top, track_fg=theme.track)

        if cons.exact_watts is not None:
            val_txt = _usb_watts(cons.exact_watts)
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


def _draw_power_axes(
    canvas: Canvas, x: int, y: int, w: int, h: int, zero: int, step: float, theme: Theme,
) -> None:
    for row in range(h):
        canvas.put_char(x - 1, y + row, "│", fg=theme.border)
    for span, direction in ((zero, 1), (h - 1 - zero, -1)):
        if not span:
            continue
        ticks = max(1, min(6, span // 3))
        for i in range(1, ticks + 1):
            offset = direction * span * i / ticks
            ry = y + zero - round(offset)
            watts = offset * step
            label = _fmt_clean(watts)
            if len(label) > 4:
                label = f"{watts:.0f}"
            canvas.put_right(x - 6, ry, 4, label, fg=theme.muted)
            canvas.put_char(x - 1, ry, "┤", fg=theme.border)
            if i < ticks:
                for col in range(2, w, 4):
                    if canvas.grid[ry][x + col].ch == " ":
                        canvas.put_char(x + col, ry, "·", fg=theme.border)

    canvas.put_right(x - 6, y + zero, 4, "0W", bold=True, fg=theme.text, reverse=True)
    canvas.put_char(x - 1, y + zero, "┣", fg=theme.muted, bold=True)
    canvas.draw_hline(x, y + zero, w, "━", fg=theme.muted)
    canvas.put_char(x + w - 1, y + zero, "┫", fg=theme.muted)
    if w >= 32:
        canvas.put_char(x + w // 2, y + zero, "╋", fg=theme.muted)


def _history_window(state: DashboardState) -> list[TelemetrySample]:
    """End at the selected sample, leaving unsampled time empty on the left."""
    history = state.history
    if not history:
        return []
    end = state.replay_index if state.replay_index is not None else len(history) - 1
    start = history[end].timestamp - timedelta(seconds=state.window_sec)
    first = end
    while first > 0 and start <= history[first - 1].timestamp <= history[first].timestamp:
        first -= 1
    return history[first:end + 1]


def _draw_power_history(
    canvas: Canvas, x: int, y: int, w: int, h: int, state: DashboardState,
    modes: tuple[str, ...], *, battery_flow: bool = False, scale_modes: tuple[str, ...] = (),
) -> None:
    theme, s = state.theme, state.strings
    title = "POWER BALANCE (W)" if s.lang == "en" else "功率收支 (W)"
    if battery_flow:
        title = "BATTERY FLOW (W)" if s.lang == "en" else "电池净功率 (W)"
    plot_x, plot_w = x + 7, w - 9
    visible = _history_window(state)
    if not visible:
        canvas.draw_box(x, y, w, h, border_fg=theme.border, title=title, title_fg=theme.muted)
        canvas.put_centered(x + 2, y + h // 2, w - 4, s.chart_waiting, fg=theme.muted)
        return

    duration = state.window_sec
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
    canvas.draw_box(x, y, w, h, border_fg=theme.border, title=title, title_fg=theme.muted,
                    right_label=label, right_fg=theme.warn if replay else theme.muted)
    show_bar = h >= 10 and len(modes) == 3
    summary_y = y + h - 1 if compact else y + 1
    _draw_balance_summary(canvas, x + 2, summary_y, w - 4, visible[-1], modes, state, show_bar)
    plot_y = y + (1 if compact else 2) + int(show_bar)
    time_y = y + h - (2 if h >= 9 else 1)
    plot_h = time_y - plot_y
    if compact:
        canvas.put_text(x + w - 5, y, "0s", fg=theme.text, bold=True, reverse=True)
    else:
        canvas.put_text(plot_x - 1, time_y, f" {start} ", fg=theme.muted)
        canvas.put_text(x + w - 5, time_y, "    ", fg=theme.muted)
        canvas.put_right(x, time_y, w - 2, "0s", fg=theme.text, bold=True, reverse=True)
        if plot_w >= 32:
            canvas.put_centered(plot_x, time_y, plot_w, f" -{_fmt_clean(duration / 2)}s ", fg=theme.muted)

    series = {
        "input": [pt.input_power_w for pt in visible],
        "load": [pt.system_load_w for pt in visible],
        "battery": [pt.net_battery_power_w for pt in visible],
    }
    zero, step = _power_scale([v for mode in scale_modes or modes for v in series[mode]], plot_h)

    def to_y(value: float) -> int:
        # Reserve the entire zero row for the axis. Keep small nonzero values visible.
        py = round((zero - value / step) * 4 + 1.5)
        if value > 0:
            return min(py, 4 * zero - 1)
        if value < 0:
            return max(py, 4 * zero + 4)
        return py

    plot = BrailleCanvas(plot_w, plot_h)
    for mode in modes:
        values = series[mode]
        color = theme.accent if mode == "input" else theme.load
        if len(visible) == 1:
            if mode == "battery":
                color = net_power_color(values[0], theme)
            plot.set_pixel(xs[0], to_y(values[0]), color)
        for i in range(1, len(visible)):
            previous, value = values[i - 1], values[i]
            x0, x1 = xs[i - 1], xs[i]
            y0, y1 = to_y(previous), to_y(value)
            if mode == "battery":
                if previous * value < 0:
                    cross = round(x0 + (x1 - x0) * previous / (previous - value))
                    plot.draw_line(x0, y0, cross, to_y(0), net_power_color(previous, theme))
                    x0, y0 = cross, to_y(0)
                color = net_power_color(value or previous, theme)
            plot.draw_line(x0, y0, x1, y1, color)
    plot.blit_to(canvas, plot_x, plot_y)
    _draw_power_axes(canvas, plot_x, plot_y, plot_w, plot_h, zero, step, theme)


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
    for prof in shown:
        bx = cur_x + (slot_w - bar_w) // 2
        watts = prof.max_watts or 0.0
        frac = watts / max_w

        if show_top_watts:
            w_lbl = f"{watts:.0f}W" if slot_w >= 5 else f"{watts:.0f}"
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

        v_lbl = f"{_fmt_clean(prof.max_voltage_v)}V" if prof.max_voltage_v is not None else "—"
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
    bar_w = max(1, w - lbl_w - val_w - 2)
    canvas.put_text(x, y, label, fg=theme.muted, bold=True)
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
        for row, (unit, value) in enumerate(readings, y):
            canvas.put_text(divider + 2, row, unit, fg=theme.muted, bold=True)
            canvas.put_right(divider + 2, row, va_w, value, fg=theme.text, bold=True)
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


def _draw_footer(canvas: Canvas, width: int, height: int, state: DashboardState) -> None:
    theme = state.theme
    s = state.strings
    bar_y = height - 1

    if state.toast_message:
        canvas.put_text(2, bar_y, state.toast_message, fg=theme.good, bold=True, max_width=width - 4)
        return

    keys = [
        ("q", "quit" if s.lang == "en" else "退出"),
        ("←/→", s.replay_badge.lower()),
        ("+/-", "zoom" if s.lang == "en" else "缩放"),
        ("space", "pause" if s.lang == "en" else "暂停"),
        ("1/2/5", "rate" if s.lang == "en" else "频率"),
        ("g", "chart" if s.lang == "en" else "图表"),
        ("v", "top/flow" if s.lang == "en" else "排行/波形"),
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

    cx = 2
    help_width = text_width(keys[-1][1]) + 4
    for k, desc in keys:
        item_w = text_width(k) + text_width(desc) + 3
        if k != "?" and cx + item_w > width - help_width:
            continue
        cx += canvas.put_text(cx, bar_y, k, fg=theme.muted, bold=True)
        cx += canvas.put_text(cx, bar_y, f" {desc}  ", fg=theme.border)


def _draw_help_modal(canvas: Canvas, width: int, height: int, state: DashboardState) -> None:
    theme = state.theme
    s = state.strings
    rows = s.help_rows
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
