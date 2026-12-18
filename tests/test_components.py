from __future__ import annotations

import plistlib
import struct
import unittest
from dataclasses import replace
from unittest.mock import patch

from pwtop.smc import _cell_mv, _decode_sensor, read_battery_sensors, read_power_sensors, valid_cells
from pwtop.components import ComponentPower, ComponentSampler, _power_between, _Sample
from pwtop.i18n import Strings
from pwtop.telemetry import (
    DemoScenario,
    DemoTelemetryProvider,
    SystemTelemetryProvider,
    parse_battery_dict,
    render_plain_text_report,
)
from pwtop.themes import THEMES
from pwtop.widgets import DashboardState, render_dashboard


class TestComponentPower(unittest.TestCase):
    def test_energy_delta_uses_elapsed_time_and_one_gpu_channel(self):
        a = _Sample(100, {b"CPU Energy": 200, b"GPU Energy": 300, b"GPU": 17}, {(7, 1): 50})
        b = _Sample(600, {b"CPU Energy": 1700, b"GPU Energy": 925, b"GPU": 817}, {(7, 1): 80})
        self.assertEqual(_power_between(a, b), ComponentPower(3.0, 1.25))
        self.assertEqual(_power_between(b, a), ComponentPower())
        self.assertEqual(_power_between(a, a), ComponentPower())

    def test_frozen_cpu_uses_only_matching_process_lifetimes(self):
        a = _Sample(100, {b"CPU Energy": 90, b"GPU": 100}, {(1, 1): 300, (2, 2): 43, (3, 3): 50})
        b = _Sample(200, {b"CPU Energy": 90, b"GPU": 300}, {(1, 1): 725, (2, 8): 999, (3, 3): 10})
        self.assertEqual(_power_between(a, b), ComponentPower(4.25, 2.0, True))

    def test_missing_and_reset_counters_are_not_zero_watts(self):
        a = _Sample(10, {b"CPU Energy": 900, b"GPU Energy": 800}, {})
        b = _Sample(20, {b"CPU Energy": 500, b"GPU Energy": 800}, {})
        self.assertEqual(_power_between(a, b), ComponentPower())
        self.assertEqual(_power_between(a, _Sample(20, {}, {})), ComponentPower())

    @patch("pwtop.components._EnergyModel", side_effect=OSError)
    @patch("pwtop.components._process_energy", return_value={})
    @patch("pwtop.components.time.sleep")
    def test_unavailable_sensors(self, sleep, *_):
        self.assertEqual(ComponentSampler().read(), ComponentPower())
        sleep.assert_not_called()

    @patch("pwtop.components._EnergyModel")
    @patch("pwtop.components._process_energy", return_value={})
    @patch("pwtop.components.time.monotonic_ns", side_effect=[10, 110, 310])
    @patch("pwtop.components.time.sleep")
    def test_only_first_measurement_waits(self, sleep, clock, processes, model):
        model.return_value.read.side_effect = [{b"CPU Energy": n} for n in (1000, 1250, 2050)]
        sampler = ComponentSampler()
        self.assertEqual(sampler.read().cpu_w, 2.5)
        self.assertEqual(sampler.read().cpu_w, 4.0)
        sleep.assert_called_once()
        self.assertEqual(processes.call_count, 2)


class TestBatterySensors(unittest.TestCase):
    def test_smc_units_and_invalid_values(self):
        self.assertEqual(_cell_mv(b"ui16", bytes.fromhex("9210")), 4242)
        self.assertEqual(_cell_mv(b"ui16", bytes.fromhex("1092")), 4242)
        self.assertIsNone(_cell_mv(b"ui16", b"\xff\xff"))
        self.assertIsNone(_cell_mv(b"si16", b"\x92\x10"))
        self.assertAlmostEqual(_decode_sensor(b"flt ", struct.pack("<f", 32.1)), 32.1, places=3)
        self.assertEqual(_decode_sensor(b"sp78", b"\x20\x80"), 32.5)
        self.assertIsNone(_decode_sensor(b"flt ", struct.pack("<f", float("nan"))))
        self.assertEqual(valid_cells((4242, 4242), 12724), ())
        self.assertEqual(valid_cells((4000, 0, 4000), 8000), ())

    @patch("pwtop.smc._read_sensors")
    def test_smc_battery_keys_are_separate_from_desktop_keys(self, read):
        read.return_value = {"PSTR": 25.5}
        self.assertEqual(read_power_sensors(), {"PSTR": 25.5})
        read.assert_called_once_with(("PSTR", "PDTR", "PD0R", "VD0R", "ID0R"))
        read.reset_mock()
        read.return_value = {"TB0T": 32.2, "BC1V": 4242, "BC2V": 4242, "BC3V": 4241}
        self.assertEqual(read_battery_sensors(12724), (32.2, (4242, 4242, 4241)))
        read.assert_called_once_with(("TB0T", "BC1V", "BC2V", "BC3V", "BC4V"))
        read.return_value = {"TB0T": 127.0, "BC1V": 4242, "BC3V": 4241}
        self.assertEqual(read_battery_sensors(12724), (None, ()))

    def test_ioreg_trailing_padding_and_missing_values(self):
        battery = parse_battery_dict({
            "Voltage": 12724, "Temperature": 3220,
            "BatteryData": {"CellVoltage": [4242, 4242, 4241, 0]},
        }, "Mac").battery
        self.assertEqual(battery.temperature_c, 32.2)
        self.assertEqual(battery.cell_voltages_mv, (4242, 4242, 4241))
        self.assertEqual(battery.cell_spread_mv, 1)
        for raw in ([4000, "?", 4000], None, [0, 0, 0], [12724]):
            battery = parse_battery_dict({"Temperature": 65535, "CellVoltage": raw}, "Mac").battery
            self.assertIsNone(battery.temperature_c)
            self.assertEqual(battery.cell_voltages_mv, ())
            self.assertIsNone(battery.cell_spread_mv)

    @patch("pwtop.telemetry.read_desktop_usb_outputs", return_value=())
    @patch("pwtop.telemetry.read_power_sensors", return_value={})
    @patch.object(SystemTelemetryProvider, "_read_sysctl", return_value="Mac")
    @patch("pwtop.telemetry.subprocess.run")
    @patch("pwtop.telemetry.ComponentSampler")
    @patch("pwtop.telemetry.read_battery_sensors")
    def test_provider_augments_laptops_only(self, sensors, sampler, run, sysctl, desktop, usb):
        run.return_value.stdout = b""
        provider = SystemTelemetryProvider()
        self.assertIsNone(provider.read_snapshot().battery)
        desktop.assert_called_once_with()
        sensors.assert_not_called()
        sampler.assert_not_called()
        run.return_value.stdout = plistlib.dumps([{"Voltage": 12724, "Temperature": 3240}])
        sensors.return_value = (31.4, (4242, 4242, 4241))
        sampler.return_value.read.return_value = ComponentPower(4.25, 1.91, True)
        report = render_plain_text_report(provider.read_snapshot())
        desktop.assert_called_once_with()
        usb.assert_called_once_with(())
        self.assertIn("32.4 °C", report)
        self.assertIn("4.242 V / 4.242 V / 4.241 V (spread 1 mV)", report)
        self.assertIn("CPU power (visible processes, estimate): 4.25 W", report)
        self.assertIn("GPU power (IOReport): 1.91 W", report)


class TestSensorCards(unittest.TestCase):
    def setUp(self):
        self.snap = DemoTelemetryProvider.make_snapshot(DemoScenario.FULLY_CHARGED)

    def render(self, snap, width=128, height=34, lang="en"):
        state = DashboardState(snap, [], THEMES[0], Strings(lang), DemoTelemetryProvider.make_demo_consumers())
        return render_dashboard(width, height, state).render_ansi(truecolor=False, full_screen=False)

    def test_full_width_and_compact(self):
        for lang in ("en", "zh"):
            for width in (112, 128, 150):
                text = self.render(self.snap, width=width, lang=lang)
                self.assertIn("CPU ~6.2W", text)
                self.assertIn("GPU 3.1W", text)
                self.assertIn("WindowServer", text)
                self.assertIn("Cell 3" if lang == "en" else "电芯 3", text)
                self.assertIn("4.318V", text)
                self.assertIn("4mV", text)
                self.assertIn("32.1°C", text)
                self.assertEqual(text.count("7397/7397 mAh"), 1)
                self.assertNotRegex(text, r"\b(CUR|MAX|DSN)\b")
            compact = self.render(self.snap, 80, 24, lang)
            self.assertIn("C3", compact)
            self.assertIn("4.318V", compact)
            self.assertIn("~6.2W", compact)
            self.assertIn("GPU 3.1W", compact)

    def test_wide_battery_card_centers_readings_as_one_group(self):
        no_cells = replace(self.snap, battery=replace(self.snap.battery, cell_voltages_mv=()))
        for snap in (self.snap, no_cells):
            reference = None
            for width in (128, 180, 254, 320):
                with self.subTest(width=width, cells=bool(snap.battery.cell_voltages_mv)):
                    rows = self.render(snap, width=width).splitlines()
                    top = next(i for i, row in enumerate(rows) if " BATTERY · " in row)
                    left, right = rows[top].index("╭") + 1, rows[top].index("╮")
                    body = [row[left:right] for row in rows[top + 1:top + 6]]
                    start = min(len(row) - len(row.lstrip()) for row in body)
                    end = max(len(row.rstrip()) for row in body)
                    if snap.battery.cell_voltages_mv:
                        self.assertLessEqual(abs(start - (right - left - end)), 1)
                    else:
                        # Without cells the two meters share the card equally,
                        # even when 0.0 W uses fewer columns than 100%.
                        divider = body[-1].index("│")
                        self.assertLessEqual(abs(divider - (len(body[-1]) - divider - 1)), 1)
                    content = [row[start:end] for row in body]
                    if reference is None:
                        reference = content
                    self.assertEqual(content, reference)

    def test_fallback_and_independent_readings(self):
        bare = replace(self.snap, components=ComponentPower(),
                       battery=replace(self.snap.battery, temperature_c=None, cell_voltages_mv=()))
        text = self.render(bare)
        self.assertIn("25% of 90W", text)
        self.assertNotIn("°C", text)
        self.assertNotIn("Cell 1", text)
        self.assertNotIn("GPU 0.0W", text)
        single = replace(bare, components=ComponentPower(gpu_w=2.5),
                         battery=replace(bare.battery, temperature_c=31.9))
        text = self.render(single)
        self.assertIn("GPU 2.5W", text)
        self.assertNotIn("CPU", text)
        self.assertIn("31.9°C", text)
        self.assertNotIn("Cell 1", text)
