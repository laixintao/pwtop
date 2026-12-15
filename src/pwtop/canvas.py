"""Zero-dependency 2D cell-grid ANSI/TrueColor TUI engine with filled Braille waves & block gauges."""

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

# Crisp 3-row continuous rounded vector digits (uniform stroke weight, seamless corners)
_BIG_GLYPHS: dict[str, tuple[str, str, str]] = {
    "0": ("╭─╮", "│ │", "╰─╯"),
    "1": (" ╮ ", " │ ", " ┴ "),
    "2": ("──╮", "╭─╯", "╰──"),
    "3": ("──╮", " ─┤", "──╯"),
    "4": ("╷ ╷", "╰─┤", "  ╵"),
    "5": ("╭──", "╰─╮", "──╯"),
    "6": ("╭──", "├─╮", "╰─╯"),
    "7": ("──╮", "  │", "  ╵"),
    "8": ("╭─╮", "├─┤", "╰─╯"),
    "9": ("╭─╮", "╰─┤", "──╯"),
    ".": (" ", " ", "●"),
    "+": (" ", "┼", " "),
    "-": ("  ", "──", "  "),
    "—": ("   ", "───", "   "),
}


def big_value_width(number_text: str, unit: str = "", tight: bool = False) -> int:
    if not number_text:
        return 0
    sep = 0 if tight else 1
    total = 0
    for idx, ch in enumerate(number_text):
        glyph = _BIG_GLYPHS.get(ch)
        w = len(glyph[0]) if glyph else 1
        if idx > 0:
            # Keep decimal point snug without wide gaps when tight
            prev = number_text[idx - 1]
            gap = 0 if (tight and (ch == "." or prev == ".")) else (1 if not tight else 1)
            if ch == "." or prev == ".":
                gap = 0 if tight else 1
            elif prev in ("+", "-"):
                gap = 1
            else:
                gap = sep if sep else 1
            total += gap
        total += w
    if unit:
        total += (1 if not tight else 0) + text_width(unit)
    return total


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


class Canvas:
    """2D character buffer with exact wide-character (CJK) handling and atomic ANSI output."""

    def __init__(self, width: int, height: int, fg: Color = None, bg: Color = None) -> None:
        self.width = max(1, width)
        self.height = max(1, height)
        self.default_fg = fg
        self.default_bg = bg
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
        """Draws crisp 3-row heavy-line big digits with a baseline-aligned unit (e.g. '82' + '%', '70.5' + 'W')."""
        tight = big_value_width(number_text, unit, tight=False) > width
        total_w = big_value_width(number_text, unit, tight=tight)
        if total_w > width:
            # Ultra-compact fallback if container is tiny
            label = f"{number_text}{unit}"
            if align == "left":
                self.put_text(x, y + 1, label, fg=fg, bold=True, max_width=width)
            else:
                self.put_centered(x, y + 1, width, label, fg=fg, bold=True)
            return

        if align == "left":
            cx = x
        elif align == "right":
            cx = x + max(0, width - total_w)
        else:
            cx = x + max(0, (width - total_w) // 2)

        for idx, ch in enumerate(number_text):
            if idx > 0:
                prev = number_text[idx - 1]
                if tight and (ch == "." or prev == "."):
                    pass
                else:
                    cx += 1
            glyph = _BIG_GLYPHS.get(ch)
            if glyph:
                for row_i in range(3):
                    self.put_text(cx, y + row_i, glyph[row_i], fg=fg, bold=True)
                cx += len(glyph[0])
            else:
                self.put_text(cx, y + 2, ch, fg=fg, bold=True)
                cx += 1

        if unit:
            if not tight:
                cx += 1
            self.put_text(cx, y + 2, unit, fg=unit_fg if unit_fg is not None else fg, bold=True)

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
                        sgr: list[str] = ["0"]
                        if cell.bold:
                            sgr.append("1")
                        if cell.dim:
                            sgr.append("2")
                        if cell.reverse:
                            sgr.append("7")
                        if cell.fg is not None:
                            sgr.append(_fg_sgr(cell.fg))
                        if cell.bg is not None:
                            sgr.append(_bg_sgr(cell.bg))
                        parts.append(f"\033[{';'.join(sgr)}m")
                    cur_state = state
                parts.append(cell.ch)
            if truecolor:
                parts.append("\033[0m")

        if full_screen:
            parts.append("\033[?2026l")
        return "".join(parts)


class BrailleCanvas:
    """High-resolution 2x4 sub-pixel Unicode Braille plotting buffer supporting filled area gradients."""

    def __init__(self, cell_width: int, cell_height: int) -> None:
        self.cell_width = max(1, cell_width)
        self.cell_height = max(1, cell_height)
        self.px_width = self.cell_width * 2
        self.px_height = self.cell_height * 4
        self.bits: list[list[int]] = [[0] * self.cell_width for _ in range(self.cell_height)]
        self.colors: list[list[Color]] = [[None] * self.cell_width for _ in range(self.cell_height)]
        self.priority: list[list[int]] = [[0] * self.cell_width for _ in range(self.cell_height)]

    def set_pixel(self, px: int, py: int, color: Color, prio: int = 10) -> None:
        if not (0 <= px < self.px_width and 0 <= py < self.px_height):
            return
        cx, dx = divmod(px, 2)
        cy, dy = divmod(py, 4)
        self.bits[cy][cx] |= _BRAILLE_BITS[dy][dx]
        if prio >= self.priority[cy][cx]:
            self.colors[cy][cx] = color
            self.priority[cy][cx] = prio

    def draw_line(self, x0: int, y0: int, x1: int, y1: int, color: Color, prio: int = 20) -> None:
        dx = abs(x1 - x0)
        dy = -abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx + dy
        while True:
            self.set_pixel(x0, y0, color, prio=prio)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def fill_area(
        self,
        xs_ys: list[tuple[int, int]],
        zero_py: int,
        crest_color: Color,
        base_color: Color,
        prio: int = 10,
    ) -> None:
        """Draws a smooth interpolated curve and fills vertically toward zero_py with a color gradient."""
        if not xs_ys:
            return
        # Build per-px-column interpolated curve Y
        col_y: dict[int, int] = {}
        if len(xs_ys) == 1:
            col_y[xs_ys[0][0]] = xs_ys[0][1]
        else:
            for (x0, y0), (x1, y1) in zip(xs_ys, xs_ys[1:]):
                if x1 == x0:
                    col_y[x0] = y0
                    continue
                step = 1 if x1 > x0 else -1
                span = abs(x1 - x0)
                for px in range(x0, x1 + step, step):
                    t = abs(px - x0) / span
                    col_y[px] = int(round(y0 + (y1 - y0) * t))

        for px, py in col_y.items():
            lo = min(py, zero_py)
            hi = max(py, zero_py)
            span = max(1, hi - lo)
            for y_cur in range(lo, hi + 1):
                # 0.0 at crest (py) -> 1.0 at zero baseline (zero_py)
                dist_from_crest = abs(y_cur - py) / span
                c = lerp_color(crest_color, base_color, dist_from_crest * 0.88)
                is_crest = abs(y_cur - py) <= 1
                self.set_pixel(px, y_cur, crest_color if is_crest else c, prio=(prio + 5 if is_crest else prio))

    def fill_stacked_band(
        self,
        xs_ylow_yhigh: list[tuple[int, int, int]],
        crest_color: Color,
        base_color: Color,
        prio: int = 10,
    ) -> None:
        """Fills a non-overlapping stacked band between y_low (bottom, larger py) and y_high (top, smaller py)."""
        if not xs_ylow_yhigh:
            return
        col_bounds: dict[int, tuple[int, int]] = {}
        if len(xs_ylow_yhigh) == 1:
            x0, yl, yh = xs_ylow_yhigh[0]
            col_bounds[x0] = (yl, yh)
        else:
            for (x0, yl0, yh0), (x1, yl1, yh1) in zip(xs_ylow_yhigh, xs_ylow_yhigh[1:]):
                if x1 == x0:
                    col_bounds[x0] = (yl1, yh1)
                    continue
                both_active = (yh0 < yl0) and (yh1 < yl1)
                step = 1 if x1 > x0 else -1
                span = abs(x1 - x0)
                for px in range(x0, x1 + step, step):
                    if both_active:
                        t = abs(px - x0) / span
                        yl = int(round(yl0 + (yl1 - yl0) * t))
                        yh = int(round(yh0 + (yh1 - yh0) * t))
                    else:
                        # Step cleanly at zero-to-nonzero boundaries so plug/unplug transitions stay crisp
                        use_left = abs(px - x0) < (span / 2.0)
                        yl, yh = (yl0, yh0) if use_left else (yl1, yh1)
                    col_bounds[px] = (yl, yh)

        for px, (y_low, y_high) in col_bounds.items():
            if y_high >= y_low:
                continue  # Zero-thickness band at this column
            span = max(1, y_low - y_high)
            for y_cur in range(y_high, y_low):
                dist = (y_cur - y_high) / span
                c = lerp_color(crest_color, base_color, dist * 0.72)
                is_top = (y_cur - y_high) <= 1
                self.set_pixel(px, y_cur, crest_color if is_top else c, prio=(prio + 4 if is_top else prio))

    def blit_to(
        self,
        canvas: Canvas,
        x: int,
        y: int,
        grid_fg: Color,
        zero_row: Optional[int] = None,
    ) -> None:
        for cy in range(self.cell_height):
            for cx in range(self.cell_width):
                mask = self.bits[cy][cx]
                if mask:
                    canvas.put_char(x + cx, y + cy, chr(0x2800 + mask), fg=self.colors[cy][cx])
                elif zero_row is not None and cy == zero_row:
                    canvas.put_char(x + cx, y + cy, "─", fg=grid_fg, dim=True)
                else:
                    canvas.put_char(x + cx, y + cy, " ")
