"""Graphic-first transparent-background themes with smooth gradient stops."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Union

RGB = tuple[int, int, int]
Color = Optional[Union[int, RGB]]


def lerp_rgb(c1: RGB, c2: RGB, t: float) -> RGB:
    t = max(0.0, min(1.0, t))
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def lerp_color(c1: Color, c2: Color, t: float) -> Color:
    if isinstance(c1, tuple) and isinstance(c2, tuple):
        return lerp_rgb(c1, c2, t)
    return c1 if t < 0.5 else c2


@dataclass(frozen=True)
class Theme:
    name: str
    bg: Color
    text: Color
    muted: Color
    border: Color
    track: Color
    # Primary graphic colors + deeper base stops for filled Braille area gradients
    good: Color
    good_dim: Color
    accent: Color
    accent_dim: Color
    load: Color
    load_dim: Color
    warn: Color
    warn_dim: Color
    danger: Color
    danger_dim: Color


# Default: Luminous TrueColor graphics on your terminal's own transparent background
VIVID = Theme(
    name="vivid",
    bg=None,
    text=None,
    muted=(128, 138, 158),
    border=(64, 72, 88),
    track=(46, 52, 66),
    good=(56, 224, 152),
    good_dim=(24, 92, 68),
    accent=(56, 198, 248),
    accent_dim=(24, 82, 112),
    load=(156, 132, 252),
    load_dim=(68, 56, 122),
    warn=(248, 182, 64),
    warn_dim=(116, 82, 26),
    danger=(246, 96, 108),
    danger_dim=(116, 40, 48),
)

# High-contrast saturated inks for Light / White terminals (transparent bg)
LIGHT = Theme(
    name="light",
    bg=None,
    text=(24, 28, 36),
    muted=(110, 118, 134),
    border=(182, 188, 200),
    track=(216, 222, 232),
    good=(16, 158, 92),
    good_dim=(130, 212, 170),
    accent=(14, 132, 198),
    accent_dim=(132, 198, 234),
    load=(112, 82, 214),
    load_dim=(182, 168, 236),
    warn=(208, 120, 14),
    warn_dim=(238, 196, 134),
    danger=(212, 46, 62),
    danger_dim=(238, 154, 162),
)

# Minimal monochrome hardware oscilloscope (silver + subtle emerald/amber)
MONO = Theme(
    name="mono",
    bg=None,
    text=None,
    muted=(126, 130, 138),
    border=(66, 70, 76),
    track=(44, 48, 54),
    good=(126, 218, 164),
    good_dim=(44, 88, 64),
    accent=(206, 214, 224),
    accent_dim=(82, 88, 98),
    load=(154, 160, 172),
    load_dim=(64, 68, 76),
    warn=(238, 184, 88),
    warn_dim=(104, 78, 36),
    danger=(226, 102, 102),
    danger_dim=(98, 44, 44),
)

# Pure ANSI 16-color terminal native palette (no RGB overrides)
ANSI = Theme(
    name="ansi",
    bg=None,
    text=None,
    muted=8,
    border=8,
    track=8,
    good=2,
    good_dim=2,
    accent=6,
    accent_dim=6,
    load=5,
    load_dim=5,
    warn=3,
    warn_dim=3,
    danger=1,
    danger_dim=1,
)

THEMES: tuple[Theme, ...] = (VIVID, LIGHT, MONO, ANSI)


def theme_by_name(name: str) -> Theme:
    key = name.strip().lower().replace("-", " ").replace("_", " ")
    for t in THEMES:
        if t.name == key or t.name.startswith(key):
            return t
    return VIVID
