"""Cross-Mac hardware matrix & edge-case tests covering Apple Silicon, Intel, MagSafe, Desktop Macs, & live macOS."""

from __future__ import annotations

import datetime
import plistlib
import subprocess
import sys
import unittest
from typing import Any
from unittest.mock import patch

from pwtop.app import PwtopApp
from pwtop.canvas import text_width
from pwtop.components import ComponentPower
from pwtop.i18n import Strings
from pwtop.smc import read_power_sensors
from pwtop.telemetry import (
    DemoScenario,
    DemoTelemetryProvider,
    PowerStatus,
    SystemTelemetryProvider,
    TelemetrySample,
    TopConsumersMonitor,
    parse_battery_dict,
    parse_ioreg_plist,
    render_plain_text_report,
)
from pwtop.themes import THEMES
from pwtop.widgets import DashboardState, render_dashboard


def _render_and_assert_widths(tc: unittest.TestCase, snap, history=None, sizes=((80, 24), (116, 34), (140, 40))):
    hist = history if history is not None else DemoTelemetryProvider.make_demo_history(DemoScenario.FAST_CHARGING, count=30)
    consumers = DemoTelemetryProvider.make_demo_consumers(step=1)
    for w, h in sizes:
        for lang in ("en", "zh"):
            for theme in (THEMES[0], THEMES[1]):
                state = DashboardState(
                    snapshot=snap,
                    history=hist,
                    consumers=consumers,
                    theme=theme,
                    strings=Strings(lang),
                    anim_frame=2,
                )
                canvas = render_dashboard(w, h, state)
                lines = canvas.render_ansi(truecolor=False, full_screen=False).split("\n")
                tc.assertEqual(len(lines), h)
                for row_idx, line in enumerate(lines):
                    clean = line.replace("\033[0m", "")
                    tc.assertEqual(text_width(clean), w, f"Row {row_idx} drift on {w}x{h} {lang} {snap.mac_model}")


class TestMacBookDirectPower(unittest.TestCase):
    """Replay synthetic AppleSmartBattery plists on runners without a battery."""

    def sample(self, fields, sensors, connected=True):
        battery = {
            "BatteryInstalled": True, "ExternalConnected": connected,
            "AdapterDetails": {"Watts": 90, "AdapterVoltage": 20000, "Current": 4500},
        }
        if fields is not None:
            battery["PowerTelemetryData"] = fields
        response = subprocess.CompletedProcess([], 0, stdout=plistlib.dumps([battery]))
        with patch.object(SystemTelemetryProvider, "_read_sysctl", side_effect=["Mac16,7", "Apple M4 Pro"]), patch(
            "pwtop.telemetry.subprocess.run", return_value=response
        ), patch("pwtop.telemetry.read_ports", return_value=()), patch(
            "pwtop.telemetry.read_fans", return_value=()
        ), patch("pwtop.telemetry.read_battery_sensors", return_value=(None, ())), patch(
            "pwtop.telemetry.ComponentSampler"
        ) as sampler, patch("pwtop.telemetry.read_power_sensors", return_value=sensors) as read:
            sampler.return_value.read.return_value = ComponentPower()
            snap = SystemTelemetryProvider().read_snapshot()
        state = DashboardState(snap, [], THEMES[0], Strings("en"))
        frame = render_dashboard(154, 34, state).render_ansi(truecolor=False, full_screen=False)
        return snap, frame, read

    def test_missing_power_dictionary_uses_independent_smc_readings(self):
        snap, frame, _ = self.sample(None, {"PDTR": 21.25, "PSTR": 14.7})
        self.assertIn("DIRECT  14.7W", frame)
        self.assertIn("▶", frame)
        self.assertIn("DC input power (PDTR): 21.250 W", render_plain_text_report(snap))
        self.assertIn("System load power (PSTR): 14.700 W", render_plain_text_report(snap))
        self.assertIsNone(snap.battery.net_power_w)

    @unittest.skipUnless(sys.platform == "darwin", "AppleSMC is only available on macOS")
    def test_live_smc_with_simulated_macbook_on_ac(self):
        # Replay the same live sample so sensor changes cannot race the assertions.
        sensors = read_power_sensors()
        snap, frame, _ = self.sample(None, sensors)
        supply = sensors.get("PDTR", sensors.get("PD0R"))
        load = sensors.get("PSTR")
        for actual, measured in ((snap.effective_input_w, supply), (snap.effective_system_load_w, load)):
            if measured is None:
                self.assertIsNone(actual)
            else:
                self.assertAlmostEqual(actual, measured, delta=0.00051)
        flowing = (snap.effective_input_w or 0) > 0.1 and (snap.effective_system_load_w or 0) > 0.1
        self.assertEqual("▶" in frame, flowing)

    def test_single_input_rail_keeps_battery_load_estimate(self):
        snap, frame, _ = self.sample({"BatteryPower": 5000}, {"PD0R": 20.0})
        self.assertIn("DIRECT", frame)
        self.assertIn("DC input power (PD0R): 20.000 W", render_plain_text_report(snap))
        self.assertIn("estimated from input and battery): 15.000 W", render_plain_text_report(snap))

    def test_partial_telemetry_preserves_each_available_wattmeter(self):
        for fields in ({"SystemLoad": 14700}, {"SystemPowerIn": 21100}):
            with self.subTest(fields=fields):
                snap, frame, _ = self.sample(fields, {"PDTR": 20.5, "PSTR": 12.5})
                self.assertEqual(snap.effective_input_w, 21.1 if "SystemPowerIn" in fields else 20.5)
                self.assertEqual(snap.effective_system_load_w, 14.7 if "SystemLoad" in fields else 12.5)
                self.assertIn("DIRECT", frame)

    def test_absent_sensors_never_turn_adapter_limits_or_load_into_input(self):
        for sensors in ({}, {"PSTR": 14.7}):
            snap, frame, _ = self.sample(None, sensors)
            self.assertIsNone(snap.effective_input_w)
            self.assertNotIn("DIRECT", frame)
            self.assertNotIn("▶", frame)

    def test_no_smc_override_on_battery_or_with_complete_readings(self):
        for connected, fields, direct in (
            (False, {"BatteryPower": -14700}, False),
            (True, {"SystemPowerIn": 0, "SystemLoad": 14700}, False),
            (True, {"SystemPowerIn": 14700, "SystemLoad": 14700}, True),
        ):
            with self.subTest(connected=connected, fields=fields):
                _, frame, read = self.sample(fields, {"PDTR": 30, "PSTR": 27}, connected)
                read.assert_not_called()
                self.assertEqual("DIRECT" in frame, direct)


class TestCrossMacHardwareMatrix(unittest.TestCase):
    def test_paused_battery_without_apple_raw_capacities(self) -> None:
        # Simulate the alternate capacity fields without the AppleRaw pair.
        fields = {
            "ExternalConnected": True, "IsCharging": False, "CycleCount": 84,
            "CurrentCapacity": 80, "MaxCapacity": 100,
            "BatteryData": {"RemainingCapacity": 6400, "FullChargeCapacity": 8000, "DesignCapacity": 8579},
        }
        snap = parse_ioreg_plist(plistlib.dumps([fields]), "Mac16,5", "Apple M4 Max")
        state = DashboardState(snap, [], THEMES[0], Strings("en"))
        frame = render_dashboard(174, 48, state).render_ansi(truecolor=False, full_screen=False)
        self.assertIn("CHARGING PAUSED", frame)
        self.assertIn("6400/8000 mAh", frame)
        self.assertIn("HP 93.3% · 84 cyc", frame)

    def test_capacity_precedence_and_missing_health(self) -> None:
        fields = {"CurrentCapacity": 80, "MaxCapacity": 100}
        for full in (None, 0, 100, 65535):
            with self.subTest(full=full):
                b = parse_battery_dict({**fields, "FullChargeCapacity": full, "DesignCapacity": 8579}, "Mac").battery
                assert b is not None
                self.assertIsNone(b.raw_max_capacity_mah)
                self.assertIsNone(b.health_percent)

        gauge = {"RemainingCapacity": 0, "FullChargeCapacity": 8000}
        b = parse_battery_dict({**fields, **gauge}, "Mac").battery
        assert b is not None
        self.assertEqual((b.raw_current_capacity_mah, b.raw_max_capacity_mah), (0, 8000))
        self.assertIsNone(b.health_percent)  # No design capacity.

        b = parse_battery_dict({
            **fields, **gauge, "BatteryData": {"AppleRawCurrentCapacity": 100, "AppleRawMaxCapacity": 7316},
        }, "Mac").battery
        assert b is not None
        self.assertEqual((b.raw_current_capacity_mah, b.raw_max_capacity_mah), (100, 7316))

    def test_apple_silicon_m4_140w_epr_full_speed(self) -> None:
        """Apple Silicon M4 Pro + Apple 140W USB-C Power Adapter via MagSafe 3 / EPR (28V x 5A, Index=7)."""
        payload: list[dict[str, Any]] = [
            {
                "BatteryInstalled": True,
                "ExternalConnected": True,
                "IsCharging": True,
                "FullyCharged": False,
                "CurrentCapacity": 82,
                "MaxCapacity": 100,
                "Voltage": 12806,
                "InstantAmperage": 2337,
                "DeviceName": "bq40z651",
                "CycleCount": 168,
                "AvgTimeToFull": 24,
                "BatteryData": {
                    "AppleRawCurrentCapacity": 6050,
                    "AppleRawMaxCapacity": 7382,
                    "DesignCapacity": 8579,
                    "BatteryPower": 29927,
                },
                "AdapterDetails": {
                    "Name": "140W USB-C Power Adapter",
                    "Manufacturer": "Apple Inc.",
                    "Model": "0x7019",
                    "Watts": 140,
                    "AdapterVoltage": 28000,
                    "Current": 4990,
                    "UsbHvcHvcIndex": 7,
                    "UsbHvcMenu": [
                        {"Index": 0, "MaxVoltage": 5000, "MaxCurrent": 2960},
                        {"Index": 1, "MaxVoltage": 9000, "MaxCurrent": 2980},
                        {"Index": 2, "MaxVoltage": 15000, "MaxCurrent": 2990},
                        {"Index": 3, "MaxVoltage": 20000, "MaxCurrent": 4990},
                    ],
                },
                "PowerTelemetryData": {
                    "SystemPowerIn": 47612,
                    "SystemVoltageIn": 27527,
                    "SystemCurrentIn": 1730,
                    "SystemLoad": 17636,
                    "BatteryPower": 29976,
                    "AdapterEfficiencyLoss": 1072,
                },
                "PowerOutDetails": [{"Watts": 820}],
            }
        ]
        snap = parse_ioreg_plist(plistlib.dumps(payload), mac_model="Mac16,7", chip_name="Apple M4 Pro")
        self.assertEqual(snap.status, PowerStatus.CHARGING)
        assert snap.charger is not None
        self.assertEqual(len(snap.charger.usb_pd_profiles), 5)
        self.assertTrue(snap.charger.usb_pd_profiles[-1].is_active)
        self.assertEqual(snap.charger.usb_pd_profiles[-1].max_voltage_mv, 28000)
        assert snap.telemetry is not None
        self.assertAlmostEqual(snap.telemetry.usb_power_out_w or 0.0, 0.82, places=2)
        _render_and_assert_widths(self, snap)

    def test_apple_silicon_140w_throttled_to_60w_non_emarker_cable(self) -> None:
        """Apple 140W brick over a 3A/60W cable: name says 140W while negotiated limit is 60W (20V x 3A)."""
        snap = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": True,
                "IsCharging": True,
                "FullyCharged": False,
                "CurrentCapacity": 90,
                "MaxCapacity": 100,
                "Voltage": 12782,
                "DeviceName": "bq40z651",
                "CycleCount": 168,
                "AdapterDetails": {
                    "Name": "140W USB-C Power Adapter",
                    "Manufacturer": "Apple Inc.",
                    "Model": "0x7019",
                    "Watts": 60,
                    "AdapterVoltage": 20000,
                    "Current": 3000,
                    "UsbHvcHvcIndex": 3,
                    "UsbHvcMenu": [
                        {"Index": 0, "MaxVoltage": 5000, "MaxCurrent": 3000},
                        {"Index": 1, "MaxVoltage": 9000, "MaxCurrent": 3000},
                        {"Index": 2, "MaxVoltage": 15000, "MaxCurrent": 3000},
                        {"Index": 3, "MaxVoltage": 20000, "MaxCurrent": 3000},
                    ],
                },
                "PowerTelemetryData": {
                    "SystemPowerIn": 51673,
                    "SystemVoltageIn": 19869,
                    "SystemCurrentIn": 2601,
                    "SystemLoad": 18322,
                    "BatteryPower": 33351,
                    "AdapterEfficiencyLoss": 1460,
                },
            },
            mac_model="Mac16,7",
            chip_name="Apple M4 Pro",
        )
        canvas = render_dashboard(116, 34, DashboardState(snapshot=snap, history=[], theme=THEMES[0], strings=Strings("en")))
        row1 = "".join(c.ch for c in canvas.grid[1] if c.ch != "\x00")
        self.assertIn("140W USB-C Power Adapter · 60W", row1)
        _render_and_assert_widths(self, snap)

    def test_apple_silicon_heavy_load_hybrid_discharge(self) -> None:
        """Weak 30W USB-C charger under 64W compile load: AC covers 29.5W and battery discharges -35.0W."""
        now = datetime.datetime.now().astimezone()
        snap = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": True,
                "IsCharging": False,
                "FullyCharged": False,
                "CurrentCapacity": 68,
                "MaxCapacity": 100,
                "Voltage": 11920,
                "DeviceName": "bq40z651",
                "CycleCount": 95,
                "AdapterDetails": {
                    "Name": "30W USB-C Power Adapter",
                    "Manufacturer": "Apple Inc.",
                    "Watts": 30,
                    "AdapterVoltage": 20000,
                    "Current": 1500,
                    "UsbHvcHvcIndex": 2,
                    "UsbHvcMenu": [
                        {"Index": 0, "MaxVoltage": 5000, "MaxCurrent": 3000},
                        {"Index": 1, "MaxVoltage": 9000, "MaxCurrent": 3000},
                        {"Index": 2, "MaxVoltage": 20000, "MaxCurrent": 1500},
                    ],
                },
                "PowerTelemetryData": {
                    "SystemPowerIn": 29500,
                    "SystemVoltageIn": 19800,
                    "SystemCurrentIn": 1490,
                    "SystemLoad": 64000,
                    "BatteryPower": -35000,
                },
            },
            mac_model="Mac15,9",
            chip_name="Apple M3 Max",
            sample_time=now,
        )
        self.assertEqual(snap.status, PowerStatus.EXTERNAL_NOT_CHARGING)
        assert snap.battery is not None
        self.assertAlmostEqual(snap.battery.net_power_w or 0.0, -35.0, places=2)
        self.assertAlmostEqual(snap.effective_system_load_w or 0.0, 64.0, places=2)
        hist = [
            TelemetrySample(now - datetime.timedelta(seconds=i * 2), 29.5, 64.0, -35.0, 68.0)
            for i in range(20, 0, -1)
        ]
        _render_and_assert_widths(self, snap, history=hist)

    def test_apple_silicon_optimized_charging_80_percent_hold(self) -> None:
        """Optimized Battery Charging / charge limiter holding battery steady at 80% on AC."""
        snap = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": True,
                "IsCharging": False,
                "FullyCharged": False,
                "CurrentCapacity": 80,
                "MaxCapacity": 100,
                "Voltage": 12450,
                "InstantAmperage": 0,
                "DeviceName": "bq40z651",
                "CycleCount": 42,
                "AdapterDetails": {
                    "Watts": 65,
                    "AdapterVoltage": 20000,
                    "Current": 3250,
                    "UsbHvcHvcIndex": 4,
                    "UsbHvcMenu": [
                        {"Index": 0, "MaxVoltage": 5000, "MaxCurrent": 3000},
                        {"Index": 1, "MaxVoltage": 9000, "MaxCurrent": 3000},
                        {"Index": 2, "MaxVoltage": 12000, "MaxCurrent": 3000},
                        {"Index": 3, "MaxVoltage": 15000, "MaxCurrent": 3000},
                        {"Index": 4, "MaxVoltage": 20000, "MaxCurrent": 3250},
                    ],
                },
                "PowerTelemetryData": {
                    "SystemPowerIn": 18200,
                    "SystemVoltageIn": 19950,
                    "SystemCurrentIn": 912,
                    "SystemLoad": 17900,
                    "BatteryPower": 0,
                },
            },
            mac_model="Mac14,2",
            chip_name="Apple M2",
        )
        self.assertEqual(snap.status, PowerStatus.EXTERNAL_NOT_CHARGING)
        assert snap.battery is not None
        self.assertAlmostEqual(snap.battery.level_percent or 0.0, 80.0, places=1)
        self.assertAlmostEqual(snap.battery.net_power_w or 0.0, 0.0, places=2)
        _render_and_assert_widths(self, snap)

    def test_intel_usbc_macbook_pro_without_power_telemetry_data(self) -> None:
        """2018-2019 Intel MacBook Pro (MacBookPro15,1) with NO PowerTelemetryData dict."""
        snap_chg = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": True,
                "IsCharging": True,
                "FullyCharged": False,
                "CurrentCapacity": 62,
                "MaxCapacity": 100,
                "AppleRawCurrentCapacity": 4200,
                "AppleRawMaxCapacity": 6800,
                "DesignCapacity": 7336,
                "Voltage": 12210,
                "InstantAmperage": 3150,
                "DeviceName": "bq20z451",
                "CycleCount": 412,
                "AvgTimeToFull": 58,
                "AdapterDetails": {
                    "Name": "87W USB-C Power Adapter",
                    "Manufacturer": "Apple Inc.",
                    "Watts": 87,
                    "AdapterVoltage": 20000,
                    "Current": 4300,
                },
            },
            mac_model="MacBookPro15,1",
            chip_name="Intel(R) Core(TM) i9-8950HK CPU @ 2.90GHz",
        )
        self.assertEqual(snap_chg.status, PowerStatus.CHARGING)
        self.assertIsNone(snap_chg.telemetry)
        assert snap_chg.battery is not None
        self.assertAlmostEqual(snap_chg.battery.net_power_w or 0.0, 12.21 * 3.15, places=3)
        self.assertAlmostEqual(snap_chg.battery.health_percent or 0.0, 6800 * 100 / 7336, places=2)
        _render_and_assert_widths(self, snap_chg)

        # Same Intel MacBook Pro unplugged with unsigned 64-bit negative InstantAmperage
        snap_batt = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": False,
                "IsCharging": False,
                "FullyCharged": False,
                "CurrentCapacity": 9,
                "MaxCapacity": 100,
                "AppleRawCurrentCapacity": 612,
                "AppleRawMaxCapacity": 6800,
                "DesignCapacity": 7336,
                "Voltage": 10850,
                "InstantAmperage": 2**64 - 2200,
                "DeviceName": "bq20z451",
                "CycleCount": 412,
                "AvgTimeToEmpty": 19,
            },
            mac_model="MacBookPro15,1",
            chip_name="Intel(R) Core(TM) i9-8950HK CPU @ 2.90GHz",
        )
        self.assertEqual(snap_batt.status, PowerStatus.ON_BATTERY)
        assert snap_batt.battery is not None
        self.assertEqual(snap_batt.battery.current_ma, -2200)
        self.assertAlmostEqual(snap_batt.battery.net_power_w or 0.0, -23.87, places=2)
        self.assertAlmostEqual(snap_batt.effective_system_load_w or 0.0, 23.87, places=2)
        _render_and_assert_widths(self, snap_batt)

    def test_legacy_intel_magsafe2_raw_mah_capacity(self) -> None:
        """2015 Intel MacBook Pro (MacBookPro11,5): MagSafe 2 (no V/A/PD), MaxCapacity > 100 in mAh."""
        snap = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": True,
                "IsCharging": True,
                "FullyCharged": False,
                "CurrentCapacity": 3840,
                "MaxCapacity": 5120,
                "DesignCapacity": 6559,
                "Voltage": 11980,
                "Amperage": 2400,
                "DeviceName": "bq20z451",
                "CycleCount": 620,
                "AvgTimeToFull": 45,
                "AdapterDetails": {
                    "Description": "85W MagSafe 2 Power Adapter",
                    "Watts": 85,
                },
            },
            mac_model="MacBookPro11,5",
            chip_name="Intel(R) Core(TM) i7-4870HQ CPU @ 2.50GHz",
        )
        self.assertEqual(snap.status, PowerStatus.CHARGING)
        assert snap.battery is not None
        self.assertAlmostEqual(snap.battery.level_percent or 0.0, 75.0, places=2)
        self.assertEqual(snap.battery.raw_current_capacity_mah, 3840)
        self.assertEqual(snap.battery.raw_max_capacity_mah, 5120)
        self.assertAlmostEqual(snap.battery.health_percent or 0.0, 5120 * 100 / 6559, places=2)
        _render_and_assert_widths(self, snap)

    def test_desktop_macs_and_vms_empty_ioreg_output(self) -> None:
        """Mac Studio / Mac mini / iMac / macOS VM where `ioreg` returns empty stdout, [], or BatteryInstalled=False."""
        for raw in (b"", b"   \n", plistlib.dumps([]), plistlib.dumps([{"BatteryInstalled": False}])):
            snap = parse_ioreg_plist(raw, mac_model="Mac14,13", chip_name="Apple M2 Max")
            self.assertEqual(snap.status, PowerStatus.NO_BATTERY)
            self.assertIsNone(snap.battery)
            self.assertIn("Power source: AC (no internal battery)", render_plain_text_report(snap))
            _render_and_assert_widths(self, snap, history=[])

    @patch("pwtop.telemetry.read_desktop_usb_outputs", return_value=())
    def test_desktop_without_sensors_still_shows_live_energy_impact(self, _usb) -> None:
        with patch.object(SystemTelemetryProvider, "_read_sysctl", side_effect=["VirtualMac2,1", "Apple M1 (Virtual)"]):
            app = PwtopApp(SystemTelemetryProvider())
        top = "PID COMMAND %CPU POWER\n100 WindowServer 12.3 14.5\n"
        responses = [subprocess.CompletedProcess([], 0, stdout=out) for out in (b"", top)]
        with patch("pwtop.telemetry.subprocess.run", side_effect=responses), patch(
            "pwtop.telemetry.read_power_sensors", return_value={}
        ):
            app.poll_once(wait_for_consumers=True)

        self.assertIsNone(app.error_message)
        self.assertEqual(app.history, [])
        frame = app.render_frame(116, 34, truecolor=False, full_screen=False)
        for label in ("INPUT · AC", "SYSTEM", "No internal battery", "TOP CONSUMERS", "Energy impact",
                      "Display / GPU", "14.5"):
            self.assertIn(label, frame)
        self.assertNotIn("0.0W", frame)
        self.assertNotIn("Unplugged", frame)

    @patch("pwtop.telemetry.read_desktop_usb_outputs", return_value=())
    def test_mac_mini_power_without_battery_node(self, _usb) -> None:
        # The GitHub Intel runner reports these SMC keys but no AppleSmartBattery or ID0R.
        with patch.object(SystemTelemetryProvider, "_read_sysctl", side_effect=["Macmini6,2", "Intel Core i7"]):
            app = PwtopApp(SystemTelemetryProvider())
        samples = [
            {"PSTR": 78.095, "PD0R": 78.095, "VD0R": 12.094},
            {"PSTR": 67.250, "PD0R": 67.250, "VD0R": 12.107},
        ]
        with patch("pwtop.telemetry.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=b"")), patch(
            "pwtop.telemetry.read_power_sensors", side_effect=samples
        ):
            app.poll_once()
            app.poll_once()

        self.assertIsNone(app.error_message)
        self.assertEqual([p.input_power_w for p in app.history], [78.095, 67.25])
        self.assertEqual([p.system_load_w for p in app.history], [78.095, 67.25])
        frame = app.render_frame(116, 34, truecolor=False, full_screen=False)
        for label in ("INPUT · AC", "PD0R", "67.25W", "12.11V", "≈5.55A", "SYSTEM", "PSTR",
                      "BATTERY", "No internal battery", "POWER BALANCE (W)", "TOP CONSUMERS", "■ Input"):
            self.assertIn(label, frame)
        for label in ("USB PD", "Unplugged", "CHG", "Batt→Sys", "AC→Batt", "0.0W"):
            self.assertNotIn(label, frame)
        self.assertRegex(frame, "[⠁-⣿]")

    @patch("pwtop.telemetry.read_desktop_usb_outputs", return_value=())
    def test_desktop_retains_ioreg_readings_and_prefers_total_dc_input(self, _usb) -> None:
        with patch.object(SystemTelemetryProvider, "_read_sysctl", return_value="Mac16,10"):
            provider = SystemTelemetryProvider()
        raw = plistlib.dumps([{"BatteryInstalled": False, "PowerTelemetryData": {"SystemLoad": 14320}}])
        sensors = {"PSTR": 20.0, "PDTR": 15.5, "PD0R": 8.0, "VD0R": 12.0, "ID0R": 1.29}
        with patch("pwtop.telemetry.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=raw)), patch(
            "pwtop.telemetry.read_power_sensors", return_value=sensors
        ):
            snap = provider.read_snapshot()
        self.assertEqual(snap.effective_system_load_w, 14.32)
        self.assertEqual(snap.effective_input_w, 15.5)
        report = render_plain_text_report(snap)
        self.assertIn("DC input power: 15.50 W (PDTR)", report)
        self.assertIn("System load power: 14.32 W", report)
        self.assertIn("12.00 V / 1.29A", report)

    def test_app_skips_waiting_smc_zero_cliff_in_history(self) -> None:
        """PwtopApp.poll_once() must not append fake 0W history samples during post-unplug SMC reset window."""
        class _ResetProvider:
            def read_snapshot(self):
                return parse_battery_dict(
                    {
                        "BatteryInstalled": True,
                        "ExternalConnected": False,
                        "IsCharging": False,
                        "CurrentCapacity": 100,
                        "MaxCapacity": 100,
                        "Voltage": 12690,
                        "InstantAmperage": 0,
                        "PowerTelemetryData": {"SystemPowerIn": 0, "SystemLoad": 0, "BatteryPower": 0},
                    },
                    mac_model="Mac16,7",
                )

        app = PwtopApp(provider=_ResetProvider(), is_demo=True)  # type: ignore[arg-type]
        app.poll_once()
        self.assertIsNotNone(app.snapshot)
        assert app.snapshot is not None
        self.assertTrue(app.snapshot.is_waiting_smc)
        self.assertEqual(len(app.history), 0)
        _render_and_assert_widths(self, app.snapshot, history=[])

    @unittest.skipUnless(sys.platform == "darwin", "Live macOS ioreg/sysctl/top smoke test runs on macOS only")
    def test_live_macos_system_smoke(self) -> None:
        """Exercises real `/usr/sbin/ioreg`, `/usr/sbin/sysctl`, and `/usr/bin/top` on macOS runners (Intel & ARM64)."""
        provider = SystemTelemetryProvider()
        self.assertTrue(bool(provider.mac_model))
        try:
            snap = provider.read_snapshot()
        except Exception as exc:  # noqa: BLE001
            # Sandboxed local environments without IOKit access can skip, but CI runners must succeed
            if "Operation not permitted" in str(exc) or "can't open" in str(exc):
                self.skipTest(f"ioreg blocked by local sandbox: {exc}")
            raise
        self.assertIn(snap.status, set(PowerStatus))
        report = render_plain_text_report(snap)
        self.assertIn("Mac model:", report)
        if snap.status == PowerStatus.NO_BATTERY:
            self.assertIn("Power source: AC", report)
            self.assertIn("DC input power:", report)
            self.assertIn("System load power:", report)
            self.assertEqual(snap.effective_input_w is None, snap.effective_system_load_w is None)
        _render_and_assert_widths(self, snap, history=[], sizes=((80, 24), (116, 34)))

        # Verify `/usr/bin/top` energy parser runs cleanly without sudo
        consumers = TopConsumersMonitor().sample_once()
        self.assertIsInstance(consumers, list)


if __name__ == "__main__":
    unittest.main()
