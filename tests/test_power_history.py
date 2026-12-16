"""Readability and data checks for the power history in the terminal grid."""

from __future__ import annotations

import datetime
import re
import unittest
from dataclasses import replace

from pwtop.canvas import Canvas, text_width
from pwtop.i18n import Strings
from pwtop.telemetry import DemoScenario, DemoTelemetryProvider, TelemetrySample
from pwtop.themes import THEMES, VIVID
from pwtop.widgets import DashboardState, render_dashboard


def chart_text(canvas: Canvas) -> str:
    rows = canvas.render_ansi(truecolor=False, full_screen=False).splitlines()
    titles = ("POWER BALANCE", "功率收支", "BATTERY FLOW", "电池净功率")
    start = next(i for i, line in enumerate(rows) if any(title in line for title in titles))
    return "\n".join(rows[start:-1])


class TestPowerHistory(unittest.TestCase):
    def setUp(self) -> None:
        snapshot = DemoTelemetryProvider.make_snapshot(DemoScenario.FAST_CHARGING)
        start = datetime.datetime(2026, 1, 1, 12)
        # Input includes conversion loss. Load plus battery power would give 84 W.
        history = [
            TelemetrySample(start + datetime.timedelta(seconds=i), 86.0, 38.0, 46.0, 80)
            for i in range(6)
        ]
        self.state = DashboardState(snapshot, history, VIVID, Strings("en"))

    def test_constant_readings_are_three_aligned_lines_without_area_fill(self) -> None:
        canvas = render_dashboard(156, 72, self.state)
        chart = chart_text(canvas)
        for text in ("■ Input", "86.0W", "■ Load", "38.0W", "■ Battery", "+46.0W", "12:00:00", "12:00:05"):
            self.assertIn(text, chart)
        traces = [[(x, c) for x, c in enumerate(row) if "⠁" <= c.ch <= "⣿"] for row in canvas.grid]
        traces = [line for line in traces if line]
        self.assertEqual(len(traces), 3)
        for line, color in zip(traces, (VIVID.accent, VIVID.load, VIVID.good)):
            self.assertEqual([x for x, _ in line], [x for x, _ in traces[0]])
            for _, cell in line:
                self.assertEqual(cell.fg, color)
                self.assertIn(cell.ch, "⠉⠒⠤⣀")

    def test_battery_keeps_both_directions_across_a_zero_crossing(self) -> None:
        self.state.chart_mode = "battery"
        self.state.history = [
            replace(pt, net_battery_power_w=w)
            for pt, w in zip(self.state.history, (40, 40, 40, -20, -20, -20))
        ]
        for theme in THEMES:
            self.state.theme = theme
            canvas = render_dashboard(116, 34, self.state)
            chart = chart_text(canvas)
            self.assertIn("-20.0W", chart)
            self.assertIn(" 0 ┤", chart)
            trace = [(y, c.fg) for y, row in enumerate(canvas.grid) for c in row if "⠁" <= c.ch <= "⣿"]
            self.assertEqual({color for _, color in trace}, {theme.good, theme.warn})
            charging = [y for y, color in trace if color == theme.good]
            discharging = [y for y, color in trace if color == theme.warn]
            self.assertLessEqual(max(charging), min(discharging))

    def test_desktop_with_matching_meters_keeps_both_lines(self) -> None:
        self.state.snapshot = DemoTelemetryProvider.make_snapshot(DemoScenario.MAC_MINI)
        self.state.history = DemoTelemetryProvider.make_demo_history(DemoScenario.MAC_MINI)
        canvas = render_dashboard(80, 24, self.state)
        chart = chart_text(canvas)
        self.assertIn("■ Input", chart)
        self.assertIn("■ Load", chart)
        self.assertNotIn("■ Battery", chart)
        colors = {c.fg for row in canvas.grid for c in row if "⠁" <= c.ch <= "⣿"}
        self.assertEqual(colors, {VIVID.accent, VIVID.load})

    def test_compact_labels_and_focus_modes_are_readable_without_color(self) -> None:
        for lang, names in (("en", ("Input", "Load", "Battery")), ("zh", ("输入", "负载", "电池"))):
            self.state.strings = Strings(lang)
            for width, height in ((52, 18), (80, 24), (90, 26), (116, 34)):
                for mode in ("all", "input", "load", "battery"):
                    with self.subTest(lang=lang, size=(width, height), mode=mode):
                        self.state.chart_mode = mode
                        chart = chart_text(render_dashboard(width, height, self.state))
                        for key, label in zip(("input", "load", "battery"), names):
                            self.assertEqual(chart.count("■ " + label), int(mode in ("all", key)))
                        for row in chart.splitlines():
                            self.assertEqual(text_width(row), width)
                        if mode == "all":
                            self.assertIn("+46.0W", chart)

    def test_flow_view_shares_the_time_window_and_does_not_repeat_battery(self) -> None:
        self.state.right_panel_mode = "battery_wave"
        self.state.history = DemoTelemetryProvider.make_demo_history(DemoScenario.ON_BATTERY, count=180)
        for width in (90, 91, 116):
            chart = chart_text(render_dashboard(width, 34, self.state))
            self.assertIn("BATTERY FLOW", chart)
            self.assertEqual(chart.count("■ Battery"), 1)
            times = re.findall(r"\d\d:\d\d:\d\d", chart)
            self.assertEqual(len(times), 4)
            self.assertEqual(times[:2], times[2:])
        self.state.chart_mode = "battery"
        self.assertEqual(chart_text(render_dashboard(116, 34, self.state)).count("■ Battery"), 1)

    def test_out_of_view_peak_cannot_flatten_the_visible_trace(self) -> None:
        self.state.history = DemoTelemetryProvider.make_demo_history(DemoScenario.FAST_CHARGING, count=180)
        chart = chart_text(render_dashboard(116, 34, self.state))
        self.state.history[0] = replace(self.state.history[0], input_power_w=250, system_load_w=220)
        self.assertEqual(chart, chart_text(render_dashboard(116, 34, self.state)))

    def test_wait_for_two_samples(self) -> None:
        self.state.history = self.state.history[:1]
        self.assertIn(self.state.strings.chart_waiting, chart_text(render_dashboard(80, 24, self.state)))
