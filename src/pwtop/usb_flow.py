"""The branch carrying power from the Mac to USB accessories."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from .canvas import Canvas, text_width
from .device_art import device_art, draw_device_art
from .i18n import Strings
from .ports import PowerPort, USBOutput
from .telemetry import PowerTelemetry

if TYPE_CHECKING:
    from .widgets import DashboardState


def port_label(port: PowerPort, s: Strings) -> str:
    location = s.port_location(port.location)
    return f"{port.label} ({location})" if location else port.label


def usb_watts(watts: Optional[float]) -> str:
    if watts is None:
        return "—"
    return f"{watts * 1000:.0f}mW" if 0 < watts < 0.1 else f"{watts:.2f}W"


def _port_lines(output: USBOutput, s: Strings, width: int) -> tuple[str, str]:
    """Keep the port number and physical location ahead of voltage and current."""
    port = output.port
    label = port_label(port, s)
    if text_width(label) > width:
        location = s.port_location(port.location)
        label = f"{port.label} {location}"
        if text_width(label) > width:
            return port.label, location

    ma = output.current_ma
    if output.voltage_mv is None or ma is None:
        return label, ""
    current = f"{ma}mA" if ma < 1000 else f"{ma / 1000:.2f}A"
    details = f"{output.voltage_mv / 1000:.2f}V × {current}"
    if len(details) > width:
        details = details.replace(" ", "")
    return label, details if len(details) <= width else ""


def _device_name(port: PowerPort, s: Strings, width: int) -> str:
    name = port.device or ("USB 设备" if s.lang == "zh" else "USB device")
    if text_width(name) > width:
        for family in ("AirPods Max", "AirPods", "EarPods", "iPhone", "iPad", "SSD"):
            if family.casefold() in name.casefold() and len(family) <= width:
                return family
    return name


def _draw_device(
    canvas: Canvas, x: int, y: int, w: int, rows: int, output: USBOutput, state: DashboardState, single: bool,
) -> None:
    theme, s = state.theme, state.strings
    port = output.port
    active = (output.power_mw or 0) > 0
    # A single device's reading already occupies the right side of the title.
    watts = "" if single else usb_watts(output.power_w)
    color = theme.warn if active else theme.muted

    if rows == 1:
        label = port.label
        if w < 22 and port.number:
            label = f"C{port.number}"
        offset = canvas.put_text(x, y, label, fg=theme.muted) + 1
        x, w = x + offset, w - offset
    else:
        art = device_art(port.device, compact=rows == 3)
        draw_device_art(canvas, x, y, art, active, theme)
        inset = len(art[0]) + 1
        x, w = x + inset, w - inset
        # Use a separate power row when there is too little space to
        # put even a short name and the reading side by side.
        separate = bool(watts) and w < len(watts) + 8
        label, details = _port_lines(output, s, w)
        if rows == 5 and not (separate and details):
            y += 1
        port_row = y + 1
        if separate:
            canvas.put_text(x, port_row, watts, fg=color, bold=True)
            port_row += 1
            watts = ""
        canvas.put_text(x, port_row, label, fg=theme.text, max_width=w)
        if details and (rows == 5 or not separate):
            canvas.put_text(x, port_row + 1, details, fg=theme.muted, max_width=w)

    name_w = w - len(watts) - 1 if watts else w
    canvas.put_text(x, y, _device_name(port, s, name_w), fg=theme.text, bold=True, max_width=name_w)
    if watts:
        canvas.put_right(x, y, w, watts, fg=color, bold=True)


def draw_usb_flow(
    canvas: Canvas, x: int, y: int, w: int, available: int, telemetry: PowerTelemetry, state: DashboardState,
) -> int:
    """Draw down from SYSTEM's bottom edge and return the extra rows used."""
    outputs = telemetry.usb_outputs
    if not outputs or available < 1:
        return 0
    theme, s = state.theme, state.strings
    count = len(outputs)
    active = any(o.power_mw for o in outputs)
    color = theme.warn if active else theme.muted
    rows = next((n for n in (5, 3) if n * count + 3 <= available), 1)
    boxed = available >= rows * count + 2
    visible = min(count, available)
    height = visible * rows + (2 if boxed else 0)
    gap = min(2, available - height)
    top = y + gap + 1
    cx = x + w // 2
    arrow_y = top - 1
    if boxed:
        total = usb_watts(telemetry.usb_power_out_w)
        title = s.usb_out
        if text_width(title + total) + 5 > w:
            title = "USB"
        padding = 2 if text_width(title + total) + 9 <= w else 1
        canvas.draw_box(x, top, w, height, border_fg=theme.warn_dim if active else theme.border)
        title_end = x + padding + canvas.put_text(x + padding, top, f" {title} ", fg=color, bold=True)
        meter_x = x + w - padding - len(total) - 2
        canvas.put_text(meter_x, top, f" {total} ", fg=color, bold=True)
        if title_end <= cx < meter_x:
            arrow_y = top
        top += 1

    # End the line just above narrow titles, or on the upper border when it fits.
    canvas.put_char(cx, y, "┬", fg=color, bold=True)
    for i in range(arrow_y - y - 1):
        pulse = not state.paused and state.anim_frame % (arrow_y - y) == i
        ch = "●" if pulse else "┃"
        canvas.put_char(cx, y + i + 1, ch if active else "┆", fg=color, bold=True)
    canvas.put_char(cx, arrow_y, "▼" if active else "┆", fg=color, bold=True)

    pad = 2 if w >= 24 else 1
    for i, output in enumerate(outputs[:visible]):
        row = top + rows * i
        if i == visible - 1 and visible < count:
            remaining = count - i
            more = f"+{remaining} ports" if s.lang == "en" else f"另有 {remaining} 个接口"
            canvas.put_centered(x, row, w, more, fg=theme.muted)
            break
        _draw_device(canvas, x + pad, row, w - 2 * pad, rows, output, state, boxed and count == 1)
    return height + gap
