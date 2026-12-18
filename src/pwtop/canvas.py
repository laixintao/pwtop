"""Zero-dependency 2D cell-grid ANSI/TrueColor TUI engine with Braille lines & block gauges."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Optional

from .themes import Color, lerp_color

# Unicode Braille 2x4 sub-pixel bit masks: [row 0..3][col 0..1]
_BRAILLE_BITS = (
    (0x01, 0x08),
    (0x02, 0x10),
    (0x04, 0x20),
    (0x40, 0x80),
)

_H_PARTIALS = (" ", "▏", "▎", "▍", "▌", "▋", "▊", "▉")
_V_PARTIALS = (" ", "▁", "▂", "▃", "▄", "▅", "▆", "▇", "█")
_CONTINUATION = "\x00"


# All meters use the same four-column numerals. The decimal point occupies
# the normal inter-digit space, so the digits stay on the same grid.
_BIG_GLYPHS: dict[str, tuple[str, str, str]] = {
    "0": ("╭──╮", "│  │", "╰──╯"),
    "1": (" ╶╮ ", "  │ ", " ╶┴╴"),
    "2": ("╭──╮", "╭──╯", "└──╴"),
    "3": ("╶──╮", " ──┤", "╶──╯"),
    "4": ("╷  ╷", "╰──┤", "   ╵"),
    "5": ("┌──╴", "╰──╮", "╶──╯"),
    "6": ("╭──╴", "├──╮", "╰──╯"),
    "7": ("┌──╮", "   │", "   ╵"),
    "8": ("╭──╮", "├──┤", "╰──╯"),
    "9": ("╭──╮", "╰──┤", "╶──╯"),
    ".": (" ", " ", "·"),
    "+": (" ", "┼", " "),
    "-": (" ", "─", " "),
    "—": ("   ", "───", "   "),
}


def _big_rows(number_text: str) -> tuple[str, str, str]:
    top = middle = bottom = ""
    prev = ""
    for ch in number_text:
        gap = " " if prev and prev != "." and ch != "." else ""
        a, b, c = _BIG_GLYPHS.get(ch, (" ", " ", ch))
        top += gap + a
        middle += gap + b
        bottom += gap + c
        prev = ch
    return top, middle, bottom


def big_value_width(number_text: str, unit: str = "", tight: bool = False) -> int:
    """Measure a meter. Tight spacing only removes the space before its unit."""
    if not number_text:
        return 0
    width = text_width(_big_rows(number_text)[2])
    return width + (text_width(unit) + int(not tight) if unit else 0)


def char_width(ch: str) -> int:
    if not ch or ch == _CONTINUATION:
        return 0
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me", "Cf") or unicodedata.combining(ch):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def text_width(text: str) -> int:
    return sum(char_width(ch) for ch in text)


def truncate_text(text: str, max_width: int, ellipsis: str = "…") -> str:
    if max_width <= 0:
        return ""
    if text_width(text) <= max_width:
        return text
    ell_w = char_width(ellipsis)
    budget = max(0, max_width - ell_w)
    out: list[str] = []
    used = 0
    for ch in text:
        w = char_width(ch)
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out) + (ellipsis if max_width >= ell_w else "")


def _fg_sgr(color: Color) -> str:
    if color is None:
        return "39"
    if isinstance(color, int):
        if 0 <= color <= 7:
            return str(30 + color)
        if 8 <= color <= 15:
            return str(90 + (color - 8))
        return f"38;5;{color}"
    return f"38;2;{color[0]};{color[1]};{color[2]}"


def _bg_sgr(color: Color) -> str:
    if color is None:
        return "49"
    if isinstance(color, int):
        if 0 <= color <= 7:
            return str(40 + color)
        if 8 <= color <= 15:
            return str(100 + (color - 8))
        return f"48;5;{color}"
    return f"48;2;{color[0]};{color[1]};{color[2]}"


@dataclass
class Cell:
    ch: str
    fg: Color = None
    bg: Color = None
    bold: bool = False
    dim: bool = False
    reverse: bool = False

    def sgr(self) -> str:
        codes = ["0"]
        if self.bold:
            codes.append("1")
        if self.dim:
            codes.append("2")
        if self.reverse:
            codes.append("7")
        if self.fg is not None:
            codes.append(_fg_sgr(self.fg))
        if self.bg is not None:
            codes.append(_bg_sgr(self.bg))
        return f"\033[{';'.join(codes)}m"


@dataclass(frozen=True)
class _Pulse:
    x: int
    y: int
    cell: Cell
    track: str
    period: int
    offset: int

    def glyph(self, frame: int) -> str:
        return "●" if (frame - self.offset) % self.period == 0 else self.track


class Canvas:
    """2D character buffer with exact wide-character (CJK) handling and atomic ANSI output."""

    def __init__(self, width: int, height: int, fg: Color = None, bg: Color = None,
                 *, anim_frame: Optional[int] = None) -> None:
        self.width = max(1, width)
        self.height = max(1, height)
        self.default_fg = fg
        self.default_bg = bg
        self._anim_frame = anim_frame
        self._pulses: list[_Pulse] = []
        self.grid: list[list[Cell]] = [
            [Cell(" ", fg, bg) for _ in range(self.width)]
            for _ in range(self.height)
        ]

    def _clear_cell(self, x: int, y: int) -> None:
        if 0 <= x < self.width and 0 <= y < self.height:
            cur = self.grid[y][x]
            if cur.ch == _CONTINUATION and x > 0:
                self.grid[y][x - 1].ch = " "
            elif char_width(cur.ch) == 2 and x + 1 < self.width:
                self.grid[y][x + 1].ch = " "
            cur.ch = " "

    def fill_rect(self, x: int, y: int, w: int, h: int, bg: Color = None, fg: Color = None, ch: str = " ") -> None:
        x0 = max(0, x)
        y0 = max(0, y)
        x1 = min(self.width, x + w)
        y1 = min(self.height, y + h)
        if x0 >= x1 or y0 >= y1:
            return
        use_fg = fg if fg is not None else self.default_fg
        use_bg = bg if bg is not None else self.default_bg
        for row in range(y0, y1):
            self._clear_cell(x0, row)
            self._clear_cell(x1 - 1, row)
            line = self.grid[row]
            for col in range(x0, x1):
                line[col] = Cell(ch, use_fg, use_bg)

    def put_char(
        self,
        x: int,
        y: int,
        ch: str,
        fg: Color = None,
        bg: Color = None,
        bold: bool = False,
        dim: bool = False,
        reverse: bool = False,
        inherit_bg: bool = True,
    ) -> int:
        if not (0 <= y < self.height and 0 <= x < self.width):
            return 0
        w = char_width(ch)
        if w == 0 or (w == 2 and x + 1 >= self.width):
            return 0

        self._clear_cell(x, y)
        if w == 2:
            self._clear_cell(x + 1, y)

        cur = self.grid[y][x]
        use_fg = fg if fg is not None else self.default_fg
        use_bg = bg if (bg is not None or not inherit_bg) else cur.bg
        self.grid[y][x] = Cell(ch, use_fg, use_bg, bold=bold, dim=dim, reverse=reverse)
        if w == 2:
            self.grid[y][x + 1] = Cell(_CONTINUATION, use_fg, use_bg, bold=bold, dim=dim, reverse=reverse)
        return w

    def put_pulse(self, x: int, y: int, track: str, fg: Color, *, period: int, offset: int = 0) -> None:
        """Draw a single-cell track and register its moving dot unless paused."""
        if self.put_char(x, y, track, fg=fg, bold=True) and self._anim_frame is not None:
            pulse = _Pulse(x, y, self.grid[y][x], track, period, offset)
            pulse.cell.ch = pulse.glyph(self._anim_frame)
            self._pulses.append(pulse)

    def render_pulses(self, frame: int, truecolor: bool = True) -> str:
        """Update only moving dots between dashboard redraws."""
        if self._anim_frame is None:
            return ""
        self._anim_frame = frame
        parts = []
        for pulse in self._pulses:
            cell = pulse.cell
            glyph = pulse.glyph(frame)
            # Later drawing (e.g. the help overlay) can cover a track.
            if self.grid[pulse.y][pulse.x] is not cell or cell.ch == glyph:
                continue
            cell.ch = glyph
            parts.append(f"\033[{pulse.y + 1};{pulse.x + 1}H")
            if truecolor:
                parts.append(cell.sgr())
            parts.append(glyph)
        if not parts:
            return ""
        if truecolor:
            parts.append("\033[0m")
        return "\033[?2026h" + "".join(parts) + "\033[?2026l"

    def put_text(
        self,
        x: int,
        y: int,
        text: str,
        fg: Color = None,
        bg: Color = None,
        bold: bool = False,
        dim: bool = False,
        reverse: bool = False,
        max_width: Optional[int] = None,
    ) -> int:
        if not (0 <= y < self.height):
            return 0
        if max_width is not None:
            text = truncate_text(text, max_width)
        cursor = x
        for ch in text:
            w = char_width(ch)
            if w == 0:
                continue
            if cursor < 0:
                cursor += w
                continue
            if cursor + w > self.width:
                break
            self.put_char(cursor, y, ch, fg=fg, bg=bg, bold=bold, dim=dim, reverse=reverse)
            cursor += w
        return cursor - x

    def put_centered(
        self,
        x: int,
        y: int,
        width: int,
        text: str,
        fg: Color = None,
        bg: Color = None,
        bold: bool = False,
        dim: bool = False,
        reverse: bool = False,
    ) -> None:
        clipped = truncate_text(text, width)
        tw = text_width(clipped)
        start_x = x + max(0, (width - tw) // 2)
        self.put_text(start_x, y, clipped, fg=fg, bg=bg, bold=bold, dim=dim, reverse=reverse)

    def put_right(
        self,
        x: int,
        y: int,
        width: int,
        text: str,
        fg: Color = None,
        bg: Color = None,
        bold: bool = False,
        dim: bool = False,
        reverse: bool = False,
    ) -> None:
        clipped = truncate_text(text, width)
        tw = text_width(clipped)
        start_x = x + max(0, width - tw)
        self.put_text(start_x, y, clipped, fg=fg, bg=bg, bold=bold, dim=dim, reverse=reverse)

    def draw_hline(self, x: int, y: int, width: int, ch: str = "─", fg: Color = None, dim: bool = False) -> None:
        for col in range(x, min(self.width, x + width)):
            self.put_char(col, y, ch, fg=fg, dim=dim)

    def draw_box(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        border_fg: Color = None,
        title: Optional[str] = None,
        title_fg: Color = None,
        right_label: Optional[str] = None,
        right_fg: Color = None,
        rounded: bool = True,
        clear: bool = False,
    ) -> None:
        if w < 2 or h < 2:
            return
        if clear:
            self.fill_rect(x, y, w, h)

        tl, tr, bl, br = ("╭", "╮", "╰", "╯") if rounded else ("┌", "┐", "└", "┘")
        self.put_char(x, y, tl, fg=border_fg)
        self.put_char(x + w - 1, y, tr, fg=border_fg)
        self.put_char(x, y + h - 1, bl, fg=border_fg)
        self.put_char(x + w - 1, y + h - 1, br, fg=border_fg)

        for col in range(x + 1, x + w - 1):
            self.put_char(col, y, "─", fg=border_fg)
            self.put_char(col, y + h - 1, "─", fg=border_fg)

        for row in range(y + 1, y + h - 1):
            self.put_char(x, row, "│", fg=border_fg)
            self.put_char(x + w - 1, row, "│", fg=border_fg)

        title_end = x + 2
        if title:
            clipped = truncate_text(title, max(4, w - 6))
            title_end = x + 2 + self.put_text(x + 2, y, f" {clipped} ", fg=title_fg, bold=True)

        if right_label:
            clipped_r = truncate_text(right_label, max(4, w // 2))
            rw = text_width(clipped_r) + 2
            rx = x + w - 2 - rw
            if rx >= title_end + 1:
                self.put_text(rx, y, f" {clipped_r} ", fg=right_fg or border_fg)

    def draw_hbar_gradient(
        self,
        x: int,
        y: int,
        width: int,
        fraction: float,
        start_fg: Color,
        end_fg: Color,
        track_fg: Color,
        track_ch: str = "░",
        full_ch: str = "█",
    ) -> None:
        """Crisp 8-subcell horizontal gradient meter."""
        if width <= 0:
            return
        frac = max(0.0, min(1.0, fraction))
        exact = frac * width
        full = int(exact)
        rem = exact - full
        for i in range(width):
            t = i / max(1, width - 1)
            col_c = lerp_color(start_fg, end_fg, t)
            if i < full:
                self.put_char(x + i, y, full_ch, fg=col_c)
            elif i == full and rem >= 0.125 and full_ch == "█":
                self.put_char(x + i, y, _H_PARTIALS[min(7, int(rem * 8))], fg=col_c)
            else:
                self.put_char(x + i, y, track_ch, fg=track_fg)

    def draw_vbar(
        self,
        x: int,
        top_y: int,
        height: int,
        bar_width: int,
        fraction: float,
        top_fg: Color,
        bottom_fg: Color,
        track_fg: Color,
    ) -> None:
        """8-level sub-cell precision vertical bar chart pillar."""
        if height <= 0 or bar_width <= 0:
            return
        frac = max(0.0, min(1.0, fraction))
        total_eighths = int(round(frac * height * 8))
        for row_from_bottom in range(height):
            ry = top_y + (height - 1 - row_from_bottom)
            row_eighths = max(0, min(8, total_eighths - row_from_bottom * 8))
            t = row_from_bottom / max(1, height - 1)
            c = lerp_color(bottom_fg, top_fg, t)
            if row_eighths > 0:
                ch = _V_PARTIALS[row_eighths]
                for dx in range(bar_width):
                    self.put_char(x + dx, ry, ch, fg=c)
            else:
                for dx in range(bar_width):
                    self.put_char(x + dx, ry, "·", fg=track_fg, dim=True)

    def draw_big_value(
        self,
        x: int,
        y: int,
        width: int,
        number_text: str,
        unit: str = "",
        fg: Color = None,
        unit_fg: Color = None,
        align: str = "center",
    ) -> None:
        """Draw a three-row meter with a baseline-aligned unit."""
        tight = big_value_width(number_text, unit) > width
        total_w = big_value_width(number_text, unit, tight=tight)
        if total_w > width:
            label = f"{number_text}{unit}"
            if align == "left":
                self.put_text(x, y + 1, label, fg=fg, bold=True, max_width=width)
            elif align == "right":
                self.put_right(x, y + 1, width, label, fg=fg, bold=True)
            else:
                self.put_centered(x, y + 1, width, label, fg=fg, bold=True)
            return

        if align == "right":
            x += width - total_w
        elif align != "left":
            x += (width - total_w) // 2

        for row, line in enumerate(_big_rows(number_text)):
            self.put_text(x, y + row, line, fg=fg, bold=True)
        if unit:
            self.put_text(x + total_w - text_width(unit), y + 2, unit,
                          fg=unit_fg if unit_fg is not None else fg, bold=True)

    def draw_bidirectional_bar(
        self,
        x: int,
        y: int,
        width: int,
        signed_fraction: float,
        pos_fg: Color,
        neg_fg: Color,
        track_fg: Color,
    ) -> None:
        """Center-zero directional gauge: ◀████┼───── (negative) or ─────┼████▶ (positive)."""
        if width < 5:
            return
        center = width // 2
        half = center
        frac = max(-1.0, min(1.0, signed_fraction))

        # Draw track
        for i in range(width):
            self.put_char(x + i, y, "─", fg=track_fg)
        self.put_char(x + center, y, "┼", fg=track_fg, bold=True)

        if frac > 0.02:
            span = max(1, int(round(frac * (width - center - 1))))
            for i in range(1, span + 1):
                ch = "▸" if i == span and span > 1 else "█"
                self.put_char(x + center + i, y, ch, fg=pos_fg, bold=(ch == "▸"))
        elif frac < -0.02:
            span = max(1, int(round(abs(frac) * half)))
            for i in range(1, span + 1):
                ch = "◂" if i == span and span > 1 else "█"
                self.put_char(x + center - i, y, ch, fg=neg_fg, bold=(ch == "◂"))

    def render_ansi(self, truecolor: bool = True, full_screen: bool = True) -> str:
        parts: list[str] = []
        if full_screen:
            parts.append("\033[?2026h\033[H")

        for row_idx, row in enumerate(self.grid):
            if row_idx > 0:
                parts.append("\r\n" if full_screen else "\n")

            cur_state: Optional[tuple[Color, Color, bool, bool, bool]] = None

            for cell in row:
                if cell.ch == _CONTINUATION:
                    continue
                state = (cell.fg, cell.bg, cell.bold, cell.dim, cell.reverse)
                if state != cur_state:
                    if truecolor:
                        parts.append(cell.sgr())
                    cur_state = state
                parts.append(cell.ch)
            if truecolor:
                parts.append("\033[0m")

        if full_screen:
            parts.append("\033[?2026l")
        return "".join(parts)


class BrailleCanvas:
    """High-resolution 2x4 sub-pixel Unicode Braille line plotting buffer."""

    def __init__(self, cell_width: int, cell_height: int) -> None:
        self.cell_width = max(1, cell_width)
        self.cell_height = max(1, cell_height)
        self.px_width = self.cell_width * 2
        self.px_height = self.cell_height * 4
        self.bits: list[list[int]] = [[0] * self.cell_width for _ in range(self.cell_height)]
        self.colors: list[list[Color]] = [[None] * self.cell_width for _ in range(self.cell_height)]

    def set_pixel(self, px: int, py: int, color: Color) -> None:
        if not (0 <= px < self.px_width and 0 <= py < self.px_height):
            return
        cx, dx = divmod(px, 2)
        cy, dy = divmod(py, 4)
        # A terminal cell has one foreground. Alternate the first and last
        # strokes where lines coincide so neither series hides the other.
        if not self.bits[cy][cx] or (cx // 2) % 2:
            self.colors[cy][cx] = color
        self.bits[cy][cx] |= _BRAILLE_BITS[dy][dx]

    def draw_line(self, x0: int, y0: int, x1: int, y1: int, color: Color) -> None:
        dx = abs(x1 - x0)
        dy = -abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx + dy
        while True:
            self.set_pixel(x0, y0, color)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def blit_to(self, canvas: Canvas, x: int, y: int) -> None:
        """Overlay the line without erasing guides in empty cells."""
        for cy in range(self.cell_height):
            for cx in range(self.cell_width):
                mask = self.bits[cy][cx]
                if mask:
                    canvas.put_char(x + cx, y + cy, chr(0x2800 + mask), fg=self.colors[cy][cx])
