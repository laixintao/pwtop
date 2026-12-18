"""The branch carrying power from the Mac to USB accessories."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from .canvas import Canvas, text_width, truncate_text
from .device_art import device_art, draw_device_art, is_magsafe_case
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


def usb_total(telemetry: PowerTelemetry) -> str:
    """Report a lower bound while macOS has only sampled some ports."""
    total = telemetry.usb_power_out_w
    if total is None:
        known = sum(output.power_mw or 0 for output in telemetry.usb_outputs)
        if known:
            # A rounded-up reading could exceed the true lower bound.
            return "≥" + usb_watts((known if known < 100 else known // 10 * 10) / 1000)
    return usb_watts(total)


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
        if is_magsafe_case(name):
            short = "MagSafe 充电盒" if s.lang == "zh" else "MagSafe Case"
            return short if text_width(short) <= width else "MagSafe"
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


def _draw_device_columns(
    canvas: Canvas, x: int, y: int, w: int, h: int, outputs: tuple[USBOutput, ...], state: DashboardState,
) -> None:
    """Place portraits over their captions. A lone device has watts in the title."""
    s, theme = state.strings, state.theme
    count = len(outputs)
    width = (w - 2) // count
    x += (w - width * count) // 2
    # All portraits share a port row and a detail row. Reserve a space
    # between columns even when a physical location fills the whole slot.
    caption_w = width - int(count > 1)
    split_location = count > 1 and any(text_width(port_label(o.port, s)) > caption_w for o in outputs)
    for i, output in enumerate(outputs):
        left = x + i * width
        port = output.port
        active = (output.power_mw or 0) > 0
        art = device_art(port.device, compact=h < (8 if count == 1 else 9))
        draw_device_art(canvas, left + (width - len(art[0])) // 2, y, art, active, theme)
        row = y + len(art)
        # Leave a gap between neighbouring names, even at a full slot width.
        name = truncate_text(_device_name(port, s, caption_w), caption_w)
        canvas.put_centered(left, row, width, name, fg=theme.text, bold=True)
        if count > 1:
            watts = usb_watts(output.power_w)
            if h == 5:
                label = f"C{port.number}" if port.number else "USB"
                watts = f"{label} {watts}"
            row += 1
            canvas.put_centered(left, row, width, watts, fg=theme.warn if active else theme.muted, bold=True)
        if h >= 7:
            if split_location:
                label, details = port.label, s.port_location(port.location)
            else:
                label, details = _port_lines(output, s, caption_w)
            canvas.put_centered(left, row + 1, width, label, fg=theme.text)
            canvas.put_centered(left, row + 2, width, details, fg=theme.muted)


def draw_usb_flow(
    canvas: Canvas, x: int, top: int, w: int, h: int, telemetry: PowerTelemetry, state: DashboardState,
    *, gap: int, horizontal: bool,
) -> None:
    """Draw the USB output card and connect its left or top edge to SYSTEM."""
    outputs = telemetry.usb_outputs
    theme, s = state.theme, state.strings
    count = len(outputs)
    active = any(o.power_mw for o in outputs)
    color = theme.warn if active else theme.muted
    boxed = h > 0
    if not boxed:
        # A full-width battery leaves only the rows above it for the device list.
        h = min(count, gap)
        top -= h
        gap -= h
        if not h:
            return

    cx = x + w // 2
    arrow_on_border = False
    if boxed:
        total = usb_total(telemetry)
        title = s.usb_out
        padding = 2 if text_width(title + total) + 9 <= w else 1
        canvas.draw_box(x, top, w, h, border_fg=theme.warn_dim if active else theme.border)
        title_end = x + padding + canvas.put_text(x + padding, top, f" {title} ", fg=color, bold=True)
        meter_x = x + w - padding - len(total) - 2
        canvas.put_text(meter_x, top, f" {total} ", fg=color, bold=True)
        arrow_on_border = title_end <= cx < meter_x

    if gap:
        if horizontal:
            sx, sy, dx, dy = x - gap - 1, top + h // 2, 1, 0
            joint, line, arrow, idle = "├", "━", "▶", "┄"
        else:
            sx, sy, dx, dy = cx, top - gap - 1, 0, 1
            joint, line, arrow, idle = "┬", "┃", "▼", "┆"
            gap += int(arrow_on_border)
        canvas.put_char(sx, sy, joint, fg=color, bold=True)
        for i in range(1, gap):
            if active:
                canvas.put_pulse(sx + i * dx, sy + i * dy, line, color, period=gap, offset=i - 1)
            else:
                canvas.put_char(sx + i * dx, sy + i * dy, idle, fg=color, bold=True)
        canvas.put_char(sx + gap * dx, sy + gap * dy, arrow if active else idle, fg=color, bold=True)

    if boxed:
        top += 1
        h -= 2

    if (horizontal and count == 1) or (count > 1 and h >= 5 and w >= 10 * count + 2):
        _draw_device_columns(canvas, x, top, w, h, outputs, state)
        return

    pad = 2 if w >= 24 else 1
    rows = 5 if h >= 5 * count else 3 if h >= 3 * count else 1
    spacing = 1 if count * (rows + 1) <= h else 0
    top += max(0, (h - rows * count - spacing * (count - 1)) // 2)
    for i, output in enumerate(outputs[:h]):
        row = top + i * (rows + spacing)
        if i == h - 1 and h < count:
            remaining = count - i
            more = f"+{remaining} ports" if s.lang == "en" else f"另有 {remaining} 个接口"
            canvas.put_centered(x, row, w, more, fg=theme.muted)
            break
        _draw_device(canvas, x + pad, row, w - 2 * pad, rows, output, state, boxed and count == 1)
