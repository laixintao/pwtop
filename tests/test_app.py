"""End-to-end CLI and interactive sampling tests with deterministic readings."""

from __future__ import annotations

import io
import os
import re
import subprocess
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from pwtop.app import PwtopApp, main
from pwtop.telemetry import (
    DemoScenario,
    DemoTelemetryProvider,
    TopConsumersMonitor,
    parse_battery_dict,
    parse_macos_top_power,
    render_plain_text_report,
)
from pwtop.widgets import render_dashboard


class TestSnapshotOutput(unittest.TestCase):
    def setUp(self):
        for target, value in (("pwtop.app.platform.system", "Darwin"),
                              ("pwtop.app.shutil.get_terminal_size", os.terminal_size((116, 34)))):
            mocked = patch(target, return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)
        provider = patch("pwtop.app.SystemTelemetryProvider")
        self.read = provider.start().return_value.read_snapshot
        self.addCleanup(provider.stop)
        self.read.return_value = DemoTelemetryProvider.make_snapshot(DemoScenario.FULLY_CHARGED)
        run = patch("pwtop.telemetry.subprocess.run")
        self.top = run.start()
        self.addCleanup(run.stop)
        self.top.return_value.stdout = "PID COMMAND %CPU POWER\n42 Sample App 8.3 10.5\n"

    def cli(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main([*args, "--no-color"]), expected, err.getvalue())
        if expected:
            self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        self.assertNotIn("\x1b", out.getvalue())
        return out.getvalue()

    def test_macbook_single_frame_and_redirected_output_wait_for_top(self):
        for args in (("--once", "--size", "90x34"), ()):
            with self.subTest(args=args):
                self.top.reset_mock()
                text = self.cli(*args)
                self.assertIn("Sample App", text)
                self.assertNotIn("Sampling", text)
                self.top.assert_called_once()

    def test_no_top_when_ranking_hidden_or_simulated(self):
        self.assertNotIn("TOP CONSUMERS", self.cli("--once", "--size", "80x24"))
        self.assertIn("min 52x18", self.cli("--once", "--size", "116x16"))
        self.read.return_value = DemoTelemetryProvider.make_snapshot(DemoScenario.MAC_MINI)
        self.assertNotIn("TOP CONSUMERS", self.cli("--once", "--size", "79x24"))
        self.assertIn("VS Code", self.cli("--demo", "--once"))
        self.top.assert_not_called()

    def test_no_top_option_skips_process_sampling_and_preserves_other_readings(self):
        for scenario in (DemoScenario.ON_BATTERY, DemoScenario.MAC_MINI):
            self.read.return_value = DemoTelemetryProvider.make_snapshot(scenario)
            dashboard = self.cli("--no-top", "--once")
            self.assertIn("POWER BALANCE", dashboard)
            self.assertNotIn("TOP CONSUMERS", dashboard)
            report = self.cli("--no-top", "--plain")
            self.assertIn("System load power", report)
            self.assertNotIn("Top consumers", report)
        self.assertNotIn("Google Chrome", self.cli("--demo", "--no-top", "--plain"))
        self.top.assert_not_called()

    def test_missing_top_does_not_fail_the_snapshot_or_leave_it_pending(self):
        self.top.side_effect = subprocess.TimeoutExpired("top", 6)
        for lang, label in (("en", "No process data"), ("zh", "暂无进程数据")):
            self.assertIn(label, self.cli("--once", "--lang", lang))
        self.assertIn("Battery level", self.cli("--plain"))

    def test_primary_read_failure_is_reported_on_stderr_in_all_single_shot_modes(self):
        self.read.side_effect = OSError("sensor unavailable")
        for args in (("--once",), ("--plain",), ()):
            self.assertIn("sensor unavailable", self.cli(*args, expected=1))
        self.top.assert_not_called()

    def test_report_includes_load_on_battery_and_consumers_on_both_mac_types(self):
        self.read.return_value = DemoTelemetryProvider.make_snapshot(DemoScenario.ON_BATTERY)
        text = self.cli("--plain")
        self.assertIn("System load power (telemetry): 17.900 W", text)
        self.assertIn("Remaining capacity: 4734 mAh", text)
        self.assertIn("Battery health: 86.2 %", text)
        self.assertNotIn("Adapter loss", text)
        self.assertIn("Sample App: 10.5, 8.3%", text)
        self.read.return_value = DemoTelemetryProvider.make_snapshot(DemoScenario.MAC_MINI)
        self.assertEqual(self.cli("--plain").count("Sample App:"), 1)

    def test_load_estimates_and_missing_readings(self):
        for connected, data, reading in (
            (False, {"BatteryPower": -3400}, "(estimated from battery): 3.400 W"),
            (True, {"SystemPowerIn": 20000, "BatteryPower": 7000}, "(estimated from input and battery): 13.000 W"),
            (False, {"SystemLoad": 0, "BatteryPower": 0}, "(telemetry): Not available"),
        ):
            snap = parse_battery_dict({"ExternalConnected": connected, "PowerTelemetryData": data}, "Mac")
            text = render_plain_text_report(snap)
            self.assertIn("System load power " + reading, text)
            self.assertEqual(text.count("System load power"), 1)
            self.assertNotIn("Battery health", text)

    def test_invalid_top_rows_and_control_characters(self):
        entries = parse_macos_top_power(
            "  PID COMMAND %CPU POWER\n1 Bad nan 2\n2 Bad 1 inf\n3 Bad 2 -3\n4 A\x1bpp 3 4\n"
        )
        self.assertEqual([item.name for item in entries], ["App"])
        snap = parse_battery_dict({"ExternalConnected": True, "AdapterDetails": {"Name": "A\x1b\nB"}}, "Mac")
        self.assertIn("Charger device: AB", render_plain_text_report(snap))


class TestInteractiveUpdates(unittest.TestCase):
    def test_no_top_keeps_usb_and_battery_flow_without_starting_sampler(self):
        with patch("pwtop.app.TopConsumersMonitor") as monitor:
            live = PwtopApp(DemoTelemetryProvider(), show_top=False)
            live.poll_once()
            monitor.assert_not_called()
        app = PwtopApp(DemoTelemetryProvider(DemoScenario.USB), is_demo=True, show_top=False)
        app.poll_once()
        app.handle_key("v")
        text = app.render_frame(144, 34, truecolor=False)
        self.assertIn("BATTERY FLOW", text)
        self.assertIn("USB OUT", text)
        with patch("pwtop.app._copy_to_clipboard") as copy:
            app.handle_key("c")
            self.assertNotIn("Top consumers", copy.call_args.args[0])

    def test_animation_matches_a_full_redraw_including_covered_cells(self):
        for scenario, size, lang, help_open in (
            (DemoScenario.FAST_CHARGING, (116, 34), "en", False),
            (DemoScenario.USB, (198, 48), "zh", False),
            (DemoScenario.ON_BATTERY, (80, 24), "en", False),
            (DemoScenario.MAC_MINI, (90, 24), "zh", True),
        ):
            with self.subTest(scenario=scenario):
                app = PwtopApp(DemoTelemetryProvider(scenario), is_demo=True, lang=lang)
                app.poll_once()
                app.show_help = help_open
                canvas = render_dashboard(*size, app.build_state())
                for frame in (1, 2, 7):
                    before = [[cell.ch for cell in row] for row in canvas.grid]
                    update = canvas.render_pulses(frame, truecolor=False)
                    changed = {(int(y) - 1, int(x) - 1): ch
                               for y, x, ch in re.findall(r"\033\[(\d+);(\d+)H(.)", update)}
                    app.anim_frame = frame
                    expected = render_dashboard(*size, app.build_state())
                    self.assertEqual(changed, {(y, x): cell.ch for y, row in enumerate(expected.grid)
                                               for x, cell in enumerate(row) if cell.ch != before[y][x]})
                    self.assertEqual(canvas.render_ansi(), expected.render_ansi())
                    self.assertEqual(canvas.render_pulses(frame), "")
                if help_open:
                    app.handle_key("?")
                app.handle_key(" ")
                self.assertEqual(render_dashboard(*size, app.build_state()).render_pulses(8), "")

    def test_pause_blocks_new_top_calls_and_stop_wakes_the_sampler(self):
        monitor = TopConsumersMonitor(refresh_sec=60)
        sampled = threading.Event()
        with patch.object(monitor, "sample_once", side_effect=sampled.set):
            monitor.set_paused(True)
            monitor.start()
            try:
                self.assertFalse(sampled.wait(timeout=0.05))
                monitor.set_paused(False)
                self.assertTrue(sampled.wait(timeout=2))
                monitor.set_paused(True)
            finally:
                monitor.stop()
                monitor._thread.join(timeout=2)
            self.assertFalse(monitor._thread.is_alive())

    @patch("pwtop.app.TopConsumersMonitor")
    def test_paused_frame_and_clipboard_keep_the_same_process_sample(self, monitor):
        app = PwtopApp(DemoTelemetryProvider(DemoScenario.FULLY_CHARGED))
        sampler = monitor.return_value
        sampler.latest.return_value = None
        app.poll_once()
        app.handle_key("p")
        sampler.set_paused.assert_called_once_with(True)
        sampler.latest.return_value = DemoTelemetryProvider.make_demo_consumers()
        self.assertIsNone(app.build_state().consumers)
        with patch("pwtop.app._copy_to_clipboard") as copy:
            app.handle_key("c")
            self.assertNotIn("Google Chrome", copy.call_args.args[0])
            app.handle_key("2")
            sampler.set_paused.assert_called_with(False)
            app.poll_once()
            app.handle_key("c")
            self.assertIn("Google Chrome", copy.call_args.args[0])

    @patch("pwtop.telemetry.subprocess.run")
    def test_top_failure_clears_stale_readings_and_can_recover(self, run):
        monitor = TopConsumersMonitor()
        top = subprocess.CompletedProcess([], 0, "PID COMMAND %CPU POWER\n42 App 1 2")
        run.side_effect = [top, OSError("unavailable"), top]
        self.assertIsNone(monitor.latest())
        self.assertTrue(monitor.sample_once())
        self.assertEqual(monitor.sample_once(), [])
        self.assertEqual(monitor.latest(), [])
        self.assertTrue(monitor.sample_once())
