"""Single-cell accessory portraits for the USB output panel."""

from __future__ import annotations

from .canvas import Canvas
from .themes import Theme, lerp_color


# The full portraits occupy 9 × 5 cells. The 7 × 3 versions use the same
# silhouettes on short terminals. Match specific models before family names.
_AIRPODS = (
    " ╭─────╮ ",
    " │◖● ●◗│ ",
    "╭┴─┸─┸─┴╮",
    "│   •   │",
    "╰───────╯",
)
_AIRPODS_SMALL = (" ◖● ●◗ ", "╭─┸─┸─╮", "╰──•──╯")
_MAGSAFE_CASE = (
    "╭───────╮",
    "├──╴━╶──┤",
    "│   •   │",
    "╰───┰───╯",
    "    ╹    ",
)
_MAGSAFE_CASE_SMALL = ("╭─────╮", "├─╴•╶─┤", "╰──┰──╯")
_PHONE = (
    "  ╭───╮  ",
    "  ┃ ▬ ┃  ",
    "  ┃❨ϟ❩┃  ",
    "  ┃ ▁ ┃  ",
    "  ╰───╯  ",
)
_PHONE_SMALL = ("  ╭━╮  ", "  │ϟ│  ", "  ╰─╯  ")

_ART = (
    (("airpods max", "airpodsmax", "air pods max", "headphone", "headset", "头戴"), (
        " ╭━━━━━╮ ",
        "╭╯     ╰╮",
        "│╭╮   ╭╮│",
        "▐█▌   ▐█▌",
        " ╰╯   ╰╯ ",
    ), (" ╭━━━╮ ", "╭┤   ├╮", "▝█   █▘")),
    (("airpods", "air pods", "无线耳机"), _AIRPODS, _AIRPODS_SMALL),
    (("earpods", "earbud", "earphone", "耳机"), (
        " ◖●   ●◗ ",
        "  ┃   ┃  ",
        "  │   │  ",
        "  ╰─┬─╯  ",
        "    ╵    ",
    ), (" ◖● ●◗ ", "  ┃ ┃  ", "  ╰┬╯  ")),
    (("iphone", "smartphone", "手机"), _PHONE, _PHONE_SMALL),
    (("ipad", "tablet", "平板"), (
        "╭───▪───╮",
        "│    ╱  │",
        "│   ╱╱  │",
        "│   ╱   │",
        "╰──━━━──╯",
    ), ("╭──▪──╮", "│  ╱╱ │", "╰──━──╯")),
    (("apple watch", "applewatch", "smartwatch", "手表"), (
        "   ┏━┓   ",
        "  ╭┸─┸╮  ",
        "  │ ╰╴├  ",
        "  ╰┰─┰╯  ",
        "   ┗━┛   ",
    ), (" ╭┸─┸╮ ", " │ ╰╴├ ", " ╰┰─┰╯ ")),
    (("ssd", "drive", "disk", "硬盘"), (
        "         ",
        "╭───────╮",
        "│ ≡≡≡ • │",
        "╰───▬───╯",
        "         ",
    ), ("╭─────╮", "│━━━ •│", "╰─────╯")),
    (("usb hub", "usb-c hub", "dock", "扩展坞"), (
        "    ╷    ",
        "╭───┴───╮",
        "│ ▬ ▬ ▬ │",
        "╰─────•─╯",
        "         ",
    ), ("╭──┴──╮", "│▬ ▬ ▬│", "╰─────╯")),
    (("keyboard", "键盘"), (
        "         ",
        "╭───────╮",
        "│⠿⠿⠿⠿⠿⠿⠿│",
        "╰──━━━──╯",
        "         ",
    ), ("╭─────╮", "│▪▪▪▪▪│", "╰─━━━─╯")),
    (("mouse", "鼠标"), (
        "  ╭─┬─╮  ",
        "  │ ▪ │  ",
        "  ├─┴─┤  ",
        "  │   │  ",
        "  ╰───╯  ",
    ), (" ╭─┬─╮ ", " ├─┴─┤ ", " ╰───╯ ")),
    (("display", "monitor", "显示器"), (
        "╭───────╮",
        "│   ╱╱  │",
        "╰───┬───╯",
        "    ┃    ",
        "  ━━┻━━  ",
    ), ("┌─────┐", "└──┬──┘", "  ─┴─  ")),
)
_USB = ("         ", "  ╭─────╮", "┌─┤ USB │", "└─┴─────╯", "         ")
_USB_SMALL = ("╭─┬───╮", "│▪│USB│", "╰─┴───╯")


def is_magsafe_case(name: str) -> bool:
    # The USB product name can omit AirPods entirely.
    name = name.casefold()
    return "magsafe" in name and any(label in name for label in ("charging case", "充电盒", "充電盒"))


def device_art(name: str, *, compact: bool = False) -> tuple[str, ...]:
    if is_magsafe_case(name):
        return _MAGSAFE_CASE_SMALL if compact else _MAGSAFE_CASE
    name = name.casefold()
    for words, full, small in _ART:
        if any(word in name for word in words):
            return small if compact else full
    return _USB_SMALL if compact else _USB


def draw_device_art(
    canvas: Canvas, x: int, y: int, art: tuple[str, ...], active: bool, theme: Theme,
) -> None:
    # Keep the details legible without color. Only light up a charging
    # symbol or status LED when the port actually reports positive power.
    shell = theme.text if active else theme.muted
    phone = art in (_PHONE, _PHONE_SMALL)
    case = art in (_MAGSAFE_CASE, _MAGSAFE_CASE_SMALL)
    for row, line in enumerate(art):
        screen = phone and 0 < row < len(art) - 1
        for col, ch in enumerate(line):
            fg, bg = shell, None
            if not active and ch in "ϟ❨❩":
                continue
            if active:
                if screen and abs(col - len(line) // 2) < len(art) // 2:
                    bg = lerp_color(theme.accent_dim, theme.load_dim, row / (len(art) - 1))
                elif art == _AIRPODS and ((row == 1 and 2 <= col <= 6) or (row == 3 and 1 <= col <= 7)):
                    bg = theme.track
                elif art == _MAGSAFE_CASE and row in (1, 2) and 1 <= col <= 7:
                    bg = theme.track
                if ch == "ϟ" or (case and ch in "┰╹"):
                    fg = theme.warn
                elif ch in "❨❩•":
                    fg = theme.good
                elif ch in "╱▪▬":
                    fg = 0 if phone else theme.accent
                elif ch in "◖◗" or (case and ch == "━"):
                    fg = theme.muted
            canvas.put_char(x + col, y + row, ch, fg=fg, bg=bg, bold=ch == "ϟ")
