"""The branch carrying power from the Mac to USB accessories."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from .canvas import Canvas, text_width
from .i18n import Strings
from .ports import PowerPort, USBOutput
from .telemetry import PowerTelemetry

if TYPE_CHECKING:
    from .widgets import DashboardState


# Three terminal rows per device. Keep the artwork single-cell in every theme.
_ART = (
    (("airpods max", "headphone", "headset", "头戴"), (" ╭───╮ ", "╭┤   ├╮", "▝█   █▘")),
    (("airpods", "earpods", "earbud", "earphone", "耳机"), ("◖█╮ ╭█◗", "  ┃ ┃  ", "  ╹ ╹  ")),
    (("iphone", "smartphone", "手机"), (" ╭─▪─╮ ", " │ ϟ │ ", " ╰─━─╯ ")),
    (("ipad", "tablet", "平板"), ("╭──▪──╮", "│  ╱╱ │", "╰──━──╯")),
    (("ssd", "drive", "disk", "硬盘"), ("╭─────╮", "│━━━ ▪│", "╰─────╯")),
    (("keyboard", "键盘"), ("╭─────╮", "│▪▪▪▪▪│", "╰─━━━─╯")),
    (("mouse", "鼠标"), (" ╭─┬─╮ ", " ├─┴─┤ ", " ╰───╯ ")),
    (("display", "monitor", "显示器"), ("┌─────┐", "└──┬──┘", "  ─┴─  ")),
)
_USB = ("╭─┬───╮", "│▪│USB│", "╰─┴───╯")


def device_art(name: str) -> tuple[str, str, str]:
    name = name.casefold()
    return next((art for words, art in _ART if any(word in name for word in words)), _USB)


def port_label(port: PowerPort, s: Strings) -> str:
    location = s.port_location(port.location)
    return f"{port.label} ({location})" if location else port.label


def usb_watts(watts: Optional[float]) -> str:
    if watts is None:
        return "—"
    return f"{watts * 1000:.0f}mW" if 0 < watts < 0.1 else f"{watts:.2f}W"


def flow_height(count: int, available: int) -> int:
    """Reserve five rows for history and expand the devices when space allows."""
    if not count:
        return 0
    if available >= 3 * count + 10:
        return 3 * count + 2
    if available >= 3 * count + 5:
        return 3 * count
    return min(count, max(0, available - 5))


def _electrical(output: USBOutput) -> str:
    ma = output.current_ma
    if output.voltage_mv is None or ma is None:
        return ""
    current = f"{ma}mA" if ma < 1000 else f"{ma / 1000:.2f}A"
    return f"{output.voltage_mv / 1000:.2f}V × {current}"


def _draw_device(
    canvas: Canvas, x: int, row: int, w: int, output: USBOutput, state: DashboardState,
) -> None:
    theme, s = state.theme, state.strings
    port = output.port
    active = (output.power_mw or 0) > 0
    art = device_art(port.device)
    for offset, line in enumerate(art, -1):
        canvas.put_text(x + 2, row + offset, line, fg=theme.warn if active else theme.muted, bold=True)
        canvas.put_char(x + 10, row + offset, "│", fg=theme.border, dim=True)
    name = port.device or ("USB 设备" if s.lang == "zh" else "USB device")
    for offset, text in enumerate((name, port_label(port, s), _electrical(output)), -1):
        canvas.put_text(x + 12, row + offset, text, max_width=w - 14, bold=offset == -1,
                        fg=theme.muted if offset == 1 else theme.text)


def _draw_compact_devices(
    canvas: Canvas, x: int, y: int, w: int, h: int, outputs: tuple[USBOutput, ...], state: DashboardState,
) -> int:
    """Keep all arrows aligned when only one line per accessory fits."""
    theme, s = state.theme, state.strings
    labels = [port_label(o.port, s) for o in outputs]
    if w < 60:
        labels = [o.port.label for o in outputs]
    label_w = min(21, max(map(text_width, labels)))
    name_w = min(20, max(text_width(o.port.device) for o in outputs), w - label_w - 28)
    start = x + text_width(s.usb_out) + 3
    end = start + label_w + name_w + 10
    for i, output in enumerate(outputs[:h]):
        row = y + i
        if i == 0:
            canvas.put_text(x + 1, row, s.usb_out, fg=theme.warn, bold=True)
        if i == h - 1 and h < len(outputs):
            count = len(outputs) - i
            more = f"+{count} ports" if s.lang == "en" else f"另有 {count} 个接口"
            canvas.put_text(start, row, more, fg=theme.muted)
            hidden = [o.power_w for o in outputs[i:] if o.power_w is not None]
            watts = sum(hidden) if len(hidden) == count else None
            canvas.put_right(end - 8, row, 7, usb_watts(watts), fg=theme.warn, bold=True)
            break
        canvas.put_text(start, row, labels[i], fg=theme.muted, max_width=label_w)
        canvas.put_text(start + label_w + 1, row, output.port.device, fg=theme.text, max_width=name_w)
        canvas.put_right(end - 8, row, 7, usb_watts(output.power_w), fg=theme.warn, bold=True)
    return end


def draw_usb_flow(
    canvas: Canvas, x: int, y: int, h: int, source_x: int, source_y: int,
    telemetry: PowerTelemetry, state: DashboardState, *, stacked: bool,
) -> None:
    """Run one line down from SYSTEM and branch left into each accessory."""
    theme, s = state.theme, state.strings
    outputs = telemetry.usb_outputs
    count = len(outputs)
    boxed = h == 3 * count + 2
    compact = h < 3 * count
    step = 1 if compact else 3
    first = y if compact else y + 1 + int(boxed)
    width = source_x - x
    if compact:
        end = _draw_compact_devices(canvas, x, y, width, h, outputs, state)
    else:
        name_w = max(text_width(o.port.device) for o in outputs)
        # The frameless layout shares the first wire label with the section title.
        meter_w = 7 if boxed else text_width(s.usb_out) + 2 + 7
        device_w = min(max(34, name_w + 14), 46, width - meter_w - 2)
        end = x + device_w
        if boxed:
            total = usb_watts(telemetry.usb_power_out_w) if count > 1 else None
            canvas.draw_box(x, y, device_w, h, border_fg=theme.warn_dim, title=s.usb_out, title_fg=theme.warn,
                            right_label=total, right_fg=theme.warn)

    last = min(count, h) - 1
    # A dim branch below the last live device should not carry moving pulses.
    powered = [(o.power_mw or 0) > 0 for o in outputs]
    powered[last] = any(powered[last:])
    live_end = max((first + i * step for i in range(last + 1) if powered[i]), default=-1)
    color = theme.warn if live_end >= 0 else theme.muted
    if stacked:
        canvas.put_char(source_x - 1, source_y, "├", fg=color, bold=True)
    canvas.put_char(source_x, source_y, "╮" if stacked else "┬", fg=color, bold=True)

    # Count from one origin so the pulses travel down, then left through each fork.
    stride = max(6, (source_x - end) // 4)

    def pulse(distance: int) -> bool:
        return not state.paused and (distance - state.anim_frame) % stride == 0

    for row in range(source_y + 1, first + step * last):
        if row <= live_end:
            canvas.put_char(source_x, row, "●" if pulse(row - source_y) else "┃", fg=theme.warn, bold=True)
        else:
            canvas.put_char(source_x, row, "┆", fg=theme.muted)

    for i, output in enumerate(outputs[:last + 1]):
        row = first + i * step
        fg = theme.warn if powered[i] else theme.muted
        if not compact:
            _draw_device(canvas, x, row, end - x, output, state)
            meter = usb_watts(output.power_w)
            if not boxed and i == 0:
                meter = f"{s.usb_out}  {meter}"
            canvas.put_centered(end + 1, row - 1, source_x - end - 2, meter, fg=fg, bold=True)
        joint = "╯" if i == last else "┫"
        canvas.put_char(source_x, row, joint, fg=theme.warn if row <= live_end else theme.muted, bold=True)
        for col in range(source_x - 1, end, -1):
            distance = row - source_y + source_x - col
            ch = ("●" if pulse(distance) else "━") if powered[i] else "┄"
            canvas.put_char(col, row, ch, fg=fg, bold=True)
        canvas.put_char(end, row, "◀" if powered[i] else "┄", fg=fg, bold=True)
