"""Readability, timeline and navigation checks for the power history."""

from __future__ import annotations

import datetime
import re
import unittest
from dataclasses import replace

from pwtop.app import PwtopApp
from pwtop.canvas import Canvas, text_width
from pwtop.components import ComponentPower
from pwtop.i18n import Strings
from pwtop.telemetry import DemoScenario, DemoTelemetryProvider, TelemetrySample
from pwtop.themes import THEMES, VIVID
from pwtop.widgets import DashboardState, render_dashboard


def chart_text(canvas: Canvas) -> str:
    rows = canvas.render_ansi(truecolor=False, full_screen=False).splitlines()
    titles = ("POWER BALANCE", "功率收支", "BATTERY FLOW", "电池净功率")
    start = next(i for i, line in enumerate(rows) if any(title in line for title in titles))
    return "\n".join(rows[start:-1])


def trace_columns(canvas: Canvas) -> set[int]:
    return {x for row in canvas.grid for x, c in enumerate(row) if "⠁" <= c.ch <= "⣿"}


class TestPowerHistory(unittest.TestCase):
    def setUp(self) -> None:
        snapshot = DemoTelemetryProvider.make_snapshot(DemoScenario.FAST_CHARGING)
        start = datetime.datetime(2026, 1, 1, 12)
        # Measured input is 2 W above the sum of the two branch readings.
        history = [
            TelemetrySample(start + datetime.timedelta(seconds=i), 86.0, 38.0, 46.0, 80)
            for i in range(6)
        ]
        self.state = DashboardState(snapshot, history, VIVID, Strings("en"))

    def test_three_lines_and_share_bar_use_measured_input(self) -> None:
        canvas = render_dashboard(156, 72, self.state)
        chart = chart_text(canvas)
        self.assertIn("Input 86.0W → Load 38.0W (44%) · Battery +46.0W (53%)", chart)
        self.assertIn("Δ 2.0W", chart)
        self.assertIn("11:58:05–12:00:05", chart)
        self.assertRegex(chart, r"-120s +-60s +0s")
        self.assertEqual(chart.count("0W ┣"), 1)
        self.assertRegex(chart, "0W ┣━+╋━+┫")
        for label in ("0W", "0s"):
            self.assertTrue(any(label in "".join(c.ch if c.reverse and c.bold else " " for c in row)
                                for row in canvas.grid))

        zero = next(y for y, row in enumerate(canvas.grid) if "0W ┣" in "".join(c.ch for c in row))
        rows = [y for y, row in enumerate(canvas.grid) if any("⠁" <= c.ch <= "⣿" for c in row)]
        self.assertEqual(len(rows), 3)
        for y, color, watts in zip(rows, (VIVID.accent, VIVID.good, VIVID.load), (86, 46, 38)):
            self.assertAlmostEqual((zero - y) / (zero - rows[0]), watts / 86, delta=0.03)
            for x in trace_columns(canvas):
                cell = canvas.grid[y][x]
                self.assertEqual(cell.fg, color)
                self.assertIn(cell.ch, "⠁⠈⠉⠂⠐⠒⠄⠠⠤⡀⢀⣀")

        # The chip pins in SYSTEM also contain ╺. Sample the actual share bar.
        bar = next(row for row in canvas.grid if "Δ 2.0W" in "".join(c.ch for c in row))
        colors = [c.fg for c in bar if c.ch in "━╺"]
        for color, watts in ((VIVID.load, 38), (VIVID.good, 46), (VIVID.border, 2)):
            self.assertAlmostEqual(colors.count(color) / len(colors), watts / 86, delta=1 / len(colors))

    def test_discharge_compares_sources_and_idle_avoids_dividing_by_zero(self) -> None:
        for supply, load, net, expected in (
            (30, 40, -10, "Input 30.0W (75%) · Battery -10.0W (25%) → Load 40.0W"),
            (0, 40, -40, "Input 0.0W (0%) · Battery -40.0W (100%) → Load 40.0W"),
            (0, 0, 0, "Input 0.0W · Load 0.0W · Battery 0.0W"),
        ):
            self.state.history[-1] = replace(self.state.history[-1], input_power_w=supply,
                                             system_load_w=load, net_battery_power_w=net)
            self.assertIn(expected, chart_text(render_dashboard(116, 34, self.state)))

    def test_inconsistent_readings_keep_the_difference_without_a_false_split(self) -> None:
        self.state.history[-1] = replace(self.state.history[-1], input_power_w=80)
        chart = chart_text(render_dashboard(116, 34, self.state))
        self.assertIn("Δ -4.0W", chart)
        self.assertNotIn("╺", chart)

    def test_battery_keeps_both_directions_across_a_zero_crossing(self) -> None:
        self.state.chart_mode = "battery"
        self.state.window_sec = 15
        self.state.history = [
            replace(pt, net_battery_power_w=w)
            for pt, w in zip(self.state.history, (40, 40, 40, -20, -20, -20))
        ]
        for theme in THEMES:
            self.state.theme = theme
            canvas = render_dashboard(116, 34, self.state)
            chart = chart_text(canvas)
            self.assertIn("-20.0W", chart)
            self.assertRegex(chart, "0W ┣━+╋━+┫")
            zero = next(y for y, row in enumerate(canvas.grid) if "0W ┣" in "".join(c.ch for c in row))
            trace = [(y, c.fg) for y, row in enumerate(canvas.grid) for c in row if "⠁" <= c.ch <= "⣿"]
            self.assertEqual({color for _, color in trace}, {theme.good, theme.warn})
            self.assertLess(max(y for y, color in trace if color == theme.good), zero)
            self.assertGreater(min(y for y, color in trace if color == theme.warn), zero)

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
        for lang, names in (("en", ("In(?:put)?", "Load", "Bat(?:tery)?")), ("zh", ("输入", "负载", "电池"))):
            self.state.strings = Strings(lang)
            for width, height in ((52, 18), (80, 24), (90, 26), (116, 34)):
                for mode in ("all", "input", "load", "battery"):
                    with self.subTest(lang=lang, size=(width, height), mode=mode):
                        self.state.chart_mode = mode
                        chart = chart_text(render_dashboard(width, height, self.state))
                        for key, label in zip(("input", "load", "battery"), names):
                            self.assertEqual(len(re.findall(label + " ", chart)), int(mode in ("all", key)))
                        for row in chart.splitlines():
                            self.assertEqual(text_width(row), width)
                        for label in ("0W ┣", "-120s", " 0s"):
                            self.assertIn(label, chart)
                        if mode == "all":
                            for label in ("+46.0W", "44%", "53%"):
                                self.assertIn(label, chart)

    def test_flow_view_shares_the_axes_and_does_not_repeat_battery(self) -> None:
        self.state.right_panel_mode = "battery_wave"
        self.state.history = DemoTelemetryProvider.make_demo_history(DemoScenario.ON_BATTERY, count=180)
        for width in (90, 91, 116):
            chart = chart_text(render_dashboard(width, 34, self.state))
            self.assertIn("BATTERY FLOW", chart)
            self.assertEqual(chart.count("■ Battery"), 1)
            times = re.findall(r"\d\d:\d\d:\d\d", chart)
            self.assertEqual(len(times), 4)
            self.assertEqual(times[:2], times[2:])
            self.assertTrue(any(row.count("0W ┣") == 2 for row in chart.splitlines()))
        self.state.chart_mode = "battery"
        self.assertEqual(chart_text(render_dashboard(116, 34, self.state)).count("■ Battery"), 1)

    def test_out_of_view_peak_cannot_flatten_the_visible_trace(self) -> None:
        self.state.history = DemoTelemetryProvider.make_demo_history(DemoScenario.FAST_CHARGING, count=180)
        chart = chart_text(render_dashboard(116, 34, self.state))
        self.state.history[0] = replace(self.state.history[0], input_power_w=250, system_load_w=220)
        self.assertEqual(chart, chart_text(render_dashboard(116, 34, self.state)))

    def test_empty_history_then_uniform_leftward_scroll_from_the_right_edge(self) -> None:
        sample = self.state.history[0]
        self.state.history = []
        canvas = render_dashboard(80, 24, self.state)
        self.assertIn(self.state.strings.chart_waiting, chart_text(canvas))
        self.assertFalse(trace_columns(canvas))
        for seconds in (0, 10, 20, 30, 60, 120):
            self.state.history.append(replace(sample, timestamp=sample.timestamp + datetime.timedelta(seconds=seconds)))
            canvas = render_dashboard(80, 24, self.state)
            axis = next(line for line in chart_text(canvas).splitlines() if "┣" in line)
            left, right = axis.index("┣") + 1, axis.index("┫")
            columns = trace_columns(canvas)
            self.assertEqual(max(columns), right)
            self.assertAlmostEqual(right - min(columns), (right - left) * seconds / 120, delta=1)
            self.assertIn("-120s", chart_text(canvas))

    def test_irregular_samples_keep_their_time_positions_when_zooming(self) -> None:
        self.state.chart_mode = "load"
        sample = self.state.history[0]
        self.state.history = [
            replace(sample, timestamp=sample.timestamp + datetime.timedelta(seconds=t), system_load_w=load)
            for t, load in ((0, 10), (1, 80), (4, 10))
        ]
        for duration in (15, 30, 60):
            self.state.window_sec = duration
            canvas = render_dashboard(156, 72, self.state)
            axis = next(line for line in chart_text(canvas).splitlines() if "┣" in line)
            left, right = axis.index("┣") + 1, axis.index("┫")
            peak = next(x for row in canvas.grid for x, c in enumerate(row) if "⠁" <= c.ch <= "⣿")
            self.assertAlmostEqual(right - peak, (right - left) * 3 / duration, delta=1)

    def test_wide_statistics_follow_the_selected_window_and_replay_cursor(self) -> None:
        sample = self.state.history[0]
        self.state.history = [
            replace(sample, timestamp=sample.timestamp + datetime.timedelta(seconds=t), system_load_w=load)
            for t, load in ((0, 150), (16, 10), (20, 25), (30, 19), (31, 100))
        ]
        self.state.window_sec = 15
        self.state.replay_index = 3
        rows = render_dashboard(268, 90, self.state).render_ansi(truecolor=False, full_screen=False).splitlines()
        column = rows[1].rindex("╭")
        stats = [row[column:] for row in rows[:15]]
        self.assertIn("POWER STATS (W)", stats[1])
        self.assertIn("14s · 3 samples", stats[1])
        self.assertRegex(next(row for row in stats if "■ Load" in row), r"10\.0 +18\.0 +25\.0")
        self.assertIn("REPLAY 12:00:30", "\n".join(rows))
        self.assertNotIn("POWER STATS", render_dashboard(156, 42, self.state).render_ansi(False, False))

    def test_wide_idle_chart_marks_the_expanded_range_only_for_a_zero_battery(self) -> None:
        self.state.history = [replace(pt, input_power_w=26, system_load_w=26, net_battery_power_w=0)
                              for pt in self.state.history]
        chart = chart_text(render_dashboard(268, 90, self.state))
        self.assertIn("21–31W", chart)
        self.assertIn("21W ┤", chart)
        self.assertIn("Battery 0.0W", chart)
        self.assertNotIn("0W ┣", chart)
        self.state.right_panel_mode = "battery_wave"
        paired = chart_text(render_dashboard(268, 90, self.state))
        self.assertTrue(any(row.count("0W ┣") == 2 for row in paired.splitlines()))
        self.assertEqual(paired.count("-15s"), 2)
        self.state.right_panel_mode = "top"
        self.state.history[-1] = replace(self.state.history[-1], net_battery_power_w=-0.5)
        self.assertIn("0W ┣", chart_text(render_dashboard(268, 90, self.state)))

    def test_component_curves_share_the_time_axis_and_leave_sensor_gaps_blank(self) -> None:
        self.assertNotIn("COMPONENT POWER", chart_text(render_dashboard(268, 90, self.state)))
        self.state.history[0] = replace(self.state.history[0], components=ComponentPower(3, 1))
        self.state.history[-1] = replace(self.state.history[-1], components=ComponentPower(4, 2, True))
        chart = chart_text(render_dashboard(268, 90, self.state))
        main, detail = chart.split("COMPONENT POWER (W)")
        self.assertIn("CPU ~4.0W", detail)
        self.assertIn("GPU 2.0W", detail)
        self.assertEqual(chart.count("-15s"), 1)
        def columns(text):
            return {x for row in text.splitlines() for x, ch in enumerate(row) if "⠁" <= ch <= "⣿"}
        self.assertEqual(columns(detail), {min(columns(main)), max(columns(main))})
        self.assertNotIn("COMPONENT POWER", chart_text(render_dashboard(268, 42, self.state)))
        self.state.chart_mode = "load"
        self.assertNotIn("COMPONENT POWER", chart_text(render_dashboard(268, 90, self.state)))


class TestHistoryControls(unittest.TestCase):
    def setUp(self) -> None:
        self.app = PwtopApp(DemoTelemetryProvider(), is_demo=True)
        self.app.history = DemoTelemetryProvider.make_demo_history(DemoScenario.FAST_CHARGING, count=12)
        self.app.poll_once()

    def chart(self) -> str:
        return chart_text(render_dashboard(116, 34, self.app.build_state()))

    def test_wide_startup_expands_until_manual_zoom(self) -> None:
        def wide():
            return self.app.render_frame(268, 46, truecolor=False, full_screen=False)

        self.app.history = self.app.history[-4:]
        self.assertIn("-15s", wide())
        self.assertIn("-120s", self.chart())
        self.app.history = DemoTelemetryProvider.make_demo_history(DemoScenario.FAST_CHARGING, count=12)
        self.assertIn("-30s", wide())
        self.app.handle_input("+")
        self.assertIn("-15s", wide())
        self.app.handle_input("---")
        self.assertIn("-120s", wide())

    def test_replay_stays_on_selected_sample_while_live_polling_continues(self) -> None:
        app = self.app
        app.handle_input("v\x1b[")
        app.handle_input("D\x1b[D\x1b[C")
        selected = app.history[-2]
        chart = self.chart()
        self.assertIn(f"REPLAY {selected.timestamp:%H:%M:%S}", chart)
        self.assertIn(f"Input {selected.input_power_w:.1f}W", chart)
        app.poll_once()
        self.assertFalse(app.paused)
        self.assertEqual(chart, self.chart())
        app.handle_input("\x1bOC\x1bOC")
        self.assertNotIn("REPLAY", self.chart())
        self.assertIn(f"Input {app.history[-1].input_power_w:.1f}W", self.chart())

    def test_zoom_and_panel_switch_preserve_replay_and_poll_rate(self) -> None:
        self.app.handle_input("5\x1b[Dv+")
        self.assertEqual(self.chart().count("-60s"), 2)
        self.assertEqual(self.chart().count("REPLAY"), 2)
        self.app.handle_input("-")
        self.assertEqual(self.chart().count("-120s"), 2)
        self.app.handle_input("+" * 10)
        self.assertIn("-15s", self.chart())
        self.app.handle_input("-" * 10 + "0")
        self.assertIn("-600s", self.chart())
        self.assertNotIn("REPLAY", self.chart())
        self.assertEqual(self.app.interval_sec, 5.0)

    def test_arrow_closes_help_without_moving_and_other_escape_sequences_are_ignored(self) -> None:
        self.app.handle_input("?\x1b[D")
        self.assertFalse(self.app.show_help)
        self.assertIsNone(self.app.replay_index)
        self.app.handle_input("\x1b[1;5D\x1b[A\x1b[B")
        self.assertIsNone(self.app.replay_index)
        self.assertEqual(len(self.app.history), 13)
        self.app.handle_input("\x1b[D\x1b[F")
        self.assertIsNone(self.app.replay_index)

    def test_navigation_clamps_to_retained_samples_and_resets_on_scenario_change(self) -> None:
        app = self.app
        app.max_history = len(app.history)
        app.handle_input("\x1bOD" * 20)
        self.assertEqual(app.replay_index, 0)
        app.poll_once()
        self.assertEqual(app.replay_index, 0)
        app.handle_input("\x1b[C")
        selected = app.history[1]
        app.poll_once()
        self.assertEqual(app.history[app.replay_index], selected)
        app.handle_input("d")
        self.assertIsNone(app.replay_index)
        self.assertEqual(len(app.history), 1)
        self.assertEqual(len(trace_columns(render_dashboard(116, 34, app.build_state()))), 1)
        app.handle_input("\x1b[D")
        self.assertIsNone(app.replay_index)
