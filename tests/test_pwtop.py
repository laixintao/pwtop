"""Comprehensive unit tests for pwtop."""

from __future__ import annotations

import plistlib
import struct
import unittest
from dataclasses import replace

from pwtop.app import PwtopApp
from pwtop.canvas import BrailleCanvas, Canvas, big_value_width, text_width, truncate_text
from pwtop.i18n import Strings
from pwtop.smc import _decode_sensor
from pwtop.telemetry import (
    DemoScenario,
    DemoTelemetryProvider,
    PowerStatus,
    PowerTelemetry,
    TelemetrySample,
    normalize_consumer_name,
    parse_battery_dict,
    parse_ioreg_plist,
    parse_macos_top_power,
    render_plain_text_report,
    signed,
)
from pwtop.themes import THEMES
from pwtop.widgets import DashboardState, render_dashboard


class TestTelemetryParsing(unittest.TestCase):
    def test_adapter_efficiency_uses_matching_energy_readings(self) -> None:
        # Synchronous M4 Pro sample. The energy gap is separate from the DC split.
        data = {
            "SystemPowerIn": 75724, "SystemLoad": 25588, "BatteryPower": 50136,
            "SystemEnergyConsumed": 21034, "WallEnergyEstimate": 23314, "AdapterEfficiencyLoss": 2280,
        }
        snap = parse_battery_dict({"ExternalConnected": True, "PowerTelemetryData": data}, "Mac")
        self.assertAlmostEqual(snap.telemetry.adapter_efficiency, 21034 / 23314)
        report = render_plain_text_report(snap)
        self.assertIn("Estimated adapter efficiency: 90.2%", report)
        self.assertIn("DC input power (telemetry): 75.724 W", report)
        self.assertIn("System load power (telemetry): 25.588 W", report)
        self.assertIn("Net battery power (+ charging, - discharging): 50.136 W", report)
        for override in ({"SystemEnergyConsumed": None}, {"WallEnergyEstimate": 0},
                         {"WallEnergyEstimate": 20000}, {"SystemPowerIn": 0}):
            with self.subTest(override=override):
                snap = parse_battery_dict({"ExternalConnected": True, "PowerTelemetryData": {**data, **override}}, "Mac")
                self.assertIsNone(snap.telemetry.adapter_efficiency)
                self.assertNotIn("adapter efficiency", render_plain_text_report(snap))

    def test_demo_power_balances_in_milliwatts(self) -> None:
        for scenario in (DemoScenario.FAST_CHARGING, DemoScenario.FULLY_CHARGED, DemoScenario.ON_BATTERY):
            for step in range(60):
                snap = DemoTelemetryProvider.make_snapshot(scenario, step)
                t = snap.telemetry
                self.assertEqual(t.system_power_in_mw, t.system_load_mw + t.battery_power_mw)
                self.assertEqual(snap.battery.net_power_w, t.battery_power_w)

    def test_signed_normalization(self) -> None:
        self.assertIsNone(signed(None))
        self.assertIsNone(signed(True))
        self.assertEqual(signed(0), 0)
        self.assertEqual(signed(612), 612)
        self.assertEqual(signed(-1500), -1500)
        # Unsigned 64-bit negative current
        self.assertEqual(signed(2**64 - 1500), -1500)
        # Unsigned 32-bit negative current
        self.assertEqual(signed(2**32 - 1500), -1500)
        # Exact 2**31 boundary
        self.assertEqual(signed(2**31), -(2**31))

    def test_parse_real_charging_plist(self) -> None:
        payload = [
            {
                "BatteryInstalled": True,
                "ExternalConnected": True,
                "IsCharging": True,
                "FullyCharged": False,
                "CurrentCapacity": 78,
                "MaxCapacity": 100,
                "Voltage": 12804,
                "InstantAmperage": 612,
                "DeviceName": "bq40z651",
                "CycleCount": 168,
                "DesignCycleCount9C": 1000,
                "AvgTimeToFull": 75,
                "AvgTimeToEmpty": 65535,
                "BatteryData": {
                    "AppleRawCurrentCapacity": 5800,
                    "AppleRawMaxCapacity": 7397,
                    "DesignCapacity": 8579,
                },
                "AdapterDetails": {
                    "Name": "96W USB-C Power Adapter",
                    "Manufacturer": "Apple Inc.",
                    "Model": "A2166",
                    "Watts": 96,
                    "AdapterVoltage": 20000,
                    "Current": 4800,
                    "UsbHvcHvcIndex": 1,
                    "UsbHvcMenu": [
                        {"Index": 0, "MaxVoltage": 5000, "MaxCurrent": 3000},
                        {"Index": 1, "MaxVoltage": 20000, "MaxCurrent": 4800},
                    ],
                },
                "PowerTelemetryData": {
                    "SystemPowerIn": 33654,
                    "SystemVoltageIn": 19677,
                    "SystemCurrentIn": 1710,
                    "SystemLoad": 25818,
                    "AdapterEfficiencyLoss": 873,
                },
            }
        ]
        raw = plistlib.dumps(payload)
        snap = parse_ioreg_plist(raw, mac_model="Mac16,7", chip_name="Apple M4 Pro")

        self.assertEqual(snap.status, PowerStatus.CHARGING)
        self.assertIsNotNone(snap.battery)
        assert snap.battery is not None
        self.assertAlmostEqual(snap.battery.level_percent or 0.0, 78.0, places=3)
        self.assertAlmostEqual(snap.battery.net_power_w or 0.0, 12.804 * 0.612, places=4)
        self.assertEqual(snap.battery.estimated_minutes, 75)
        self.assertTrue(snap.battery.is_estimate_to_full)
        self.assertAlmostEqual(snap.battery.health_percent or 0.0, 7397 * 100 / 8579, places=2)

        assert snap.charger is not None
        self.assertEqual(snap.charger.display_name, "96W USB-C Power Adapter")
        self.assertEqual(len(snap.charger.usb_pd_profiles), 2)
        self.assertFalse(snap.charger.usb_pd_profiles[0].is_active)
        self.assertTrue(snap.charger.usb_pd_profiles[1].is_active)

        assert snap.telemetry is not None
        self.assertAlmostEqual(snap.telemetry.system_power_in_w or 0.0, 33.654, places=3)
        self.assertAlmostEqual(snap.telemetry.system_load_w or 0.0, 25.818, places=3)

    def test_discharging_unsigned_64bit_current(self) -> None:
        snap = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": False,
                "IsCharging": False,
                "FullyCharged": False,
                "CurrentCapacity": 55,
                "MaxCapacity": 100,
                "Voltage": 11500,
                "InstantAmperage": 2**64 - 1500,
                "AvgTimeToEmpty": 210,
                "AvgTimeToFull": 65535,
            },
            mac_model="Mac16,7",
        )
        self.assertEqual(snap.status, PowerStatus.ON_BATTERY)
        assert snap.battery is not None
        self.assertEqual(snap.battery.current_ma, -1500)
        self.assertAlmostEqual(snap.battery.net_power_w or 0.0, -17.25, places=3)
        self.assertEqual(snap.battery.estimated_minutes, 210)
        self.assertFalse(snap.battery.is_estimate_to_full)
        self.assertIsNone(snap.charger)
        self.assertAlmostEqual(snap.effective_system_load_w or 0.0, 17.25, places=3)

    def test_adapter_fallback(self) -> None:
        snap = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": True,
                "IsCharging": False,
                "FullyCharged": False,
                "CurrentCapacity": 80,
                "MaxCapacity": 100,
                "BestAdapterIndex": 1,
                "AppleRawAdapterDetails": [
                    {"Description": "Idle Port", "Watts": 15},
                    {"Description": "USB-C Dock PD", "Watts": 100, "AdapterVoltage": 20000, "Current": 5000},
                ],
            },
            mac_model="Mac16,7",
        )
        self.assertEqual(snap.status, PowerStatus.EXTERNAL_NOT_CHARGING)
        assert snap.charger is not None
        self.assertEqual(snap.charger.display_name, "USB-C Dock PD")
        self.assertEqual(snap.charger.reported_watts, 100.0)

    def test_usb_pd_31_epr_active_profile_synthesis(self) -> None:
        # Real macOS Apple 140W EPR behavior: UsbHvcHvcIndex=7 (28V x 5A), while UsbHvcMenu only has indices 0..3 (5V..20V).
        snap = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": True,
                "IsCharging": True,
                "FullyCharged": False,
                "CurrentCapacity": 85,
                "MaxCapacity": 100,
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
            },
            mac_model="Mac16,7",
        )
        assert snap.charger is not None
        self.assertEqual(len(snap.charger.usb_pd_profiles), 5)
        active = [p for p in snap.charger.usb_pd_profiles if p.is_active]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0].max_voltage_mv, 28000)
        self.assertAlmostEqual(active[0].max_watts or 0.0, 139.72, places=2)

    def test_no_battery_and_plain_report_parity(self) -> None:
        snap = parse_battery_dict(None, mac_model="Mac14,13")
        self.assertEqual(snap.status, PowerStatus.NO_BATTERY)
        report = render_plain_text_report(snap)
        self.assertIn("Mac model: Mac14,13", report)
        self.assertIn("Power source: AC (no internal battery)", report)
        self.assertIn("DC input power: Not available", report)
        self.assertIn("System load power: Not available", report)

        charging = DemoTelemetryProvider.make_snapshot(DemoScenario.FAST_CHARGING, step=0)
        full_report = render_plain_text_report(charging)
        self.assertIn("Status: Charging", full_report)
        self.assertIn("Reported charger power limit (not live): 96.00 W", full_report)
        self.assertIn("USB PD profiles: 5.00 V × 3.00 A", full_report)
        self.assertIn("Note: System readings may refresh at different times.", full_report)

    def test_smc_formats_and_invalid_readings(self) -> None:
        self.assertEqual(_decode_sensor(b"flt ", struct.pack("<f", 78.125)), 78.125)
        self.assertEqual(_decode_sensor(b"sp96", (67 * 64 + 16).to_bytes(2, "big")), 67.25)
        self.assertEqual(_decode_sensor(b"fp88", bytes([12, 128])), 12.5)
        for value in (0, -1, float("inf"), float("nan")):
            self.assertIsNone(_decode_sensor(b"flt ", struct.pack("<f", value)))
        self.assertIsNone(_decode_sensor(b"sp96", b"\xff\xff"))
        self.assertIsNone(_decode_sensor(b"flt ", b"\x00"))
        self.assertIsNone(_decode_sensor(b"ui16", b"\x00\x01"))

    def test_desktop_estimates_are_identified(self) -> None:
        for field, label in (("SystemLoad", "estimated from load"), ("SystemPowerIn", "estimated from input")):
            snap = parse_battery_dict(
                {"BatteryInstalled": False, "PowerTelemetryData": {field: 12500}}, mac_model="Mac16,10"
            )
            self.assertEqual(snap.effective_input_w, 12.5)
            self.assertEqual(snap.effective_system_load_w, 12.5)
            self.assertIn(label, render_plain_text_report(snap))
        dc = PowerTelemetry().with_desktop_sensors({"VD0R": 12.0, "ID0R": 1.25})
        self.assertEqual(dc.system_power_in_w, 15.0)
        self.assertEqual(dc.input_sensor, "V × A")

    def test_parse_macos_top_power_and_helper_aggregation(self) -> None:
        sample = """
PID    COMMAND          %CPU POWER
100    Google Chrome He 0.0  0.0
200    WindowServer     0.0  0.0

PID    COMMAND          %CPU POWER
599    WindowServer     32.8 33.6
8475   top              8.7  8.7
1001   Google Chrome He 15.0 15.2
1002   Google Chrome He 10.5 10.8
62745  ZoomCefHelper (R 6.3  6.3
"""
        consumers = parse_macos_top_power(sample)
        names = [c.name for c in consumers]
        self.assertNotIn("top", names)
        self.assertEqual(consumers[0].name, "Display / GPU")
        self.assertEqual(consumers[0].kind, "display")
        self.assertEqual(consumers[1].name, "Google Chrome")
        self.assertAlmostEqual(consumers[1].energy_impact, 26.0, places=1)
        self.assertEqual(consumers[2].name, "Zoom")

    def test_unplug_at_100_percent_and_synchronous_telemetry_power(self) -> None:
        snap_stale = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": False,
                "IsCharging": False,
                "FullyCharged": True,
                "CurrentCapacity": 100,
                "MaxCapacity": 100,
                "Voltage": 12720,
                "InstantAmperage": 0,
                "PowerTelemetryData": {
                    "SystemPowerIn": 0,
                    "SystemLoad": 28000,
                    "BatteryPower": 0,
                },
            },
            mac_model="Mac16,7",
        )
        self.assertEqual(snap_stale.status, PowerStatus.ON_BATTERY)
        assert snap_stale.battery is not None
        self.assertAlmostEqual(snap_stale.battery.net_power_w or 0.0, -28.0, places=2)
        self.assertLess(snap_stale.battery.current_ma or 0, 0)

        snap_sync = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": False,
                "IsCharging": False,
                "FullyCharged": True,
                "CurrentCapacity": 100,
                "MaxCapacity": 100,
                "Voltage": 12533,
                "InstantAmperage": -1367,
                "PowerTelemetryData": {
                    "SystemPowerIn": 0,
                    "SystemLoad": 17732,
                    "BatteryPower": -17732,
                },
            },
            mac_model="Mac16,7",
        )
        self.assertEqual(snap_sync.status, PowerStatus.ON_BATTERY)
        assert snap_sync.battery is not None
        self.assertAlmostEqual(snap_sync.battery.net_power_w or 0.0, -17.732, places=3)
        self.assertAlmostEqual(snap_sync.effective_system_load_w or 0.0, 17.732, places=3)

        snap_unplug_mid_chg = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": False,
                "IsCharging": False,
                "FullyCharged": False,
                "CurrentCapacity": 96,
                "MaxCapacity": 100,
                "Voltage": 12580,
                "InstantAmperage": 1800,
                "PowerTelemetryData": {
                    "SystemPowerIn": 0,
                    "SystemLoad": 18500,
                    "BatteryPower": 22700,
                },
            },
            mac_model="Mac16,7",
        )
        self.assertEqual(snap_unplug_mid_chg.status, PowerStatus.ON_BATTERY)
        assert snap_unplug_mid_chg.battery is not None
        self.assertAlmostEqual(snap_unplug_mid_chg.battery.net_power_w or 0.0, -18.5, places=2)
        self.assertLess(snap_unplug_mid_chg.battery.current_ma or 0, 0)

        snap_bdata_fb = parse_battery_dict(
            {
                "BatteryInstalled": True,
                "ExternalConnected": False,
                "IsCharging": False,
                "CurrentCapacity": 100,
                "MaxCapacity": 100,
                "Voltage": 12422,
                "InstantAmperage": 0,
                "BatteryData": {"BatteryPower": -24500},
                "PowerTelemetryData": {"SystemPowerIn": 0, "SystemLoad": 0, "BatteryPower": 0},
            },
            mac_model="Mac16,7",
        )
        self.assertFalse(snap_bdata_fb.is_waiting_smc)
        assert snap_bdata_fb.battery is not None
        self.assertAlmostEqual(snap_bdata_fb.battery.net_power_w or 0.0, -24.5, places=2)
        self.assertAlmostEqual(snap_bdata_fb.effective_system_load_w or 0.0, 24.5, places=2)

        snap_all_zero = parse_battery_dict(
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
        self.assertTrue(snap_all_zero.is_waiting_smc)
        self.assertIsNone(snap_all_zero.effective_system_load_w)
        assert snap_all_zero.battery is not None
        self.assertIsNone(snap_all_zero.battery.net_power_w)
        self.assertIsNone(snap_all_zero.battery.current_ma)

        self.assertEqual(normalize_consumer_name("SeaTalk Helper (")[0], "SeaTalk")


class TestCanvasAndDashboard(unittest.TestCase):
    def test_big_digits_do_not_change_with_meter_width(self) -> None:
        for digit in "0123456789":
            self.assertEqual(big_value_width(digit), 4)
        for value in ("10.1", "21.4", "62.7", "89.5"):
            width = big_value_width(value)
            reference = Canvas(width, 3)
            reference.draw_big_value(0, 0, width, value)
            expected = reference.render_ansi(truecolor=False, full_screen=False).splitlines()
            snap = DemoTelemetryProvider.make_snapshot(DemoScenario.ON_BATTERY)
            snap = replace(
                snap, battery=replace(snap.battery, net_power_w=-float(value)),
                telemetry=replace(snap.telemetry, system_load_mw=round(float(value) * 1000)),
            )
            state = DashboardState(snap, [], THEMES[0], Strings("en"))
            for w in (52, 67, 68, 80, 84, 95, 112, 128, 254):
                with self.subTest(value=value, width=w):
                    rows = render_dashboard(w, 34, state).render_ansi(truecolor=False, full_screen=False).splitlines()
                    for title in (" SYSTEM ", " BATTERY · "):
                        header = next(i for i, row in enumerate(rows) if title in row)
                        start = rows[header].index(title)
                        # Align on the decimal to compare all three rows, excluding sign and unit.
                        bottom = next(i for i in (header + 3, header + 4) if "·" in rows[i][start:])
                        x = rows[bottom].index("·", start) - big_value_width(value[:2])
                        self.assertEqual([row[x:x + width] for row in rows[bottom - 2:bottom + 1]], expected)

    def test_meter_glyphs_and_decimal_fit_the_measured_width(self) -> None:
        for value, unit in (("0123456789", "%"), ("100", "%"), ("-18.9", "W"), ("+62.7", "W")):
            for tight in (False, True):
                with self.subTest(value=value, tight=tight):
                    width = big_value_width(value, unit, tight)
                    canvas = Canvas(width + 2, 3)
                    canvas.fill_rect(0, 0, width + 2, 3, ch="#")
                    canvas.draw_big_value(1, 0, width, value, unit)
                    rows = canvas.render_ansi(truecolor=False, full_screen=False).splitlines()
                    for row in rows:
                        self.assertEqual(row[0] + row[-1], "##")
                        self.assertNotIn("#", row[1:1 + big_value_width(value, tight=tight)])
                    self.assertEqual(rows[2][-2], unit)
                    self.assertEqual(rows[2].count("·"), value.count("."))
                    self.assertNotIn("●", "".join(rows))
                    self.assertNotIn("·", rows[0] + rows[1])

    def test_power_icons_fit_beside_the_readings(self) -> None:
        small = ("▁▁", "╡╞", "▔▔")
        compact = ("┳┻┻┻┳", "┫▐█▌┣", "┻┳┳┳┻")
        full = ("╺┳┻┻┻┳╸", "╺┫▐█▌┣╸", "╺┻┳┳┳┻╸")
        for scenario, width, pins, chip in (
            (DemoScenario.FAST_CHARGING, 80, "▖ ▗", small),
            (DemoScenario.MAC_MINI, 80, "▖ ▗", compact),
            (DemoScenario.ON_BATTERY, 95, "▖ ▗", compact),
            (DemoScenario.FAST_CHARGING, 154, "▖ ▗", full),
        ):
            snap = DemoTelemetryProvider.make_snapshot(scenario)
            for theme in THEMES:
                with self.subTest(scenario=scenario, width=width, theme=theme.name):
                    canvas = render_dashboard(width, 24, DashboardState(snap, [], theme, Strings("en")))
                    rows = canvas.render_ansi(truecolor=False, full_screen=False).splitlines()
                    source = next(i for i, row in enumerate(rows) if " INPUT " in row)
                    plug = rows[source + 1].index(pins)
                    expected = theme.muted if scenario == DemoScenario.ON_BATTERY else theme.text
                    self.assertEqual(canvas.grid[source + 1][plug].fg, expected)
                    system = next(i for i, row in enumerate(rows) if " SYSTEM " in row)
                    title = rows[system].index(" SYSTEM ")
                    left = rows[system].rindex("╭", 0, title) + 1
                    right = rows[system].index("╮", title)
                    first = system + 1
                    icon = rows[first + 1].index(chip[1])
                    end = icon + len(chip[1])
                    for row, line in enumerate(chip, first):
                        self.assertEqual(rows[row][icon:end + 1], line + " ")
                    self.assertIn("W", rows[source + 3].split("│")[1])
                    self.assertIn("W", rows[first + 2][end:right])
                    if scenario == DemoScenario.MAC_MINI:
                        self.assertRegex(rows[system + 4][left:right], "[█░]")
                    else:
                        self.assertIn("USB ", rows[first + 3][left:right])

    def test_plug_shrinks_or_hides_to_preserve_three_digit_wattage(self) -> None:
        snap = DemoTelemetryProvider.make_snapshot(DemoScenario.FAST_CHARGING)
        snap = replace(snap, telemetry=replace(snap.telemetry, system_power_in_mw=123400))
        state = DashboardState(snap, [], THEMES[0], Strings("en"))
        for width, show_plug in ((80, False), (154, True)):
            with self.subTest(width=width):
                rows = render_dashboard(width, 34, state).render_ansi(truecolor=False, full_screen=False).splitlines()
                source = next(i for i, row in enumerate(rows) if " INPUT " in row)
                self.assertEqual("▗ ▖" in rows[source + 1], show_plug)
                self.assertNotIn("▖ ▗", rows[source + 1])
                self.assertRegex(rows[source + 3].split("│")[1], r"·   ╵ ?W *$")

    def test_battery_readings_stay_with_their_meters(self) -> None:
        for scenario in (DemoScenario.ON_BATTERY, DemoScenario.FAST_CHARGING, DemoScenario.FULLY_CHARGED):
            snap = DemoTelemetryProvider.make_snapshot(scenario)
            b = snap.battery
            assert b is not None
            for w, h in ((80, 24), (95, 34), (112, 34), (128, 34), (254, 34)):
                with self.subTest(scenario=scenario, width=w):
                    state = DashboardState(snap, [], THEMES[0], Strings("en"))
                    rows = render_dashboard(w, h, state).render_ansi(truecolor=False, full_screen=False).splitlines()
                    top = next(i for i, row in enumerate(rows) if " BATTERY · " in row)
                    # The fill reaches both edges. No inset spaces or extra frame.
                    start = rows[top + 1].index("▄")
                    end = rows[top + 2].index("▌")
                    body = end - start
                    self.assertGreaterEqual(body, 4)
                    self.assertEqual(rows[top + 1][start:end], "▄" * body)
                    self.assertEqual(rows[top + 3][start:end], "▀" * body)
                    filled = round(body * b.level_percent / 100)
                    self.assertEqual(rows[top + 2][start:end], "█" * filled + "░" * (body - filled))
                    level, watts = rows[top + 4].split("│")[1:3]
                    self.assertIn(f"{b.raw_current_capacity_mah}/{b.raw_max_capacity_mah} mAh", level)
                    self.assertIn(f"{b.voltage_v:.2f}V", watts)
                    self.assertIn(f"{b.current_a:+.2f}A", watts)
                    level, watts = rows[top + 5].split("│")[1:3]
                    self.assertIn("168 cyc", level)
                    self.assertIn(f"HP {b.health_percent:.1f}%", level)
                    self.assertNotIn("mA", watts)
                    self.assertLessEqual(body, 7)
                    self.assertIn("%", rows[top + 3].split("│")[1])
                    self.assertIn("W", rows[top + 3].split("│")[2])

    def test_zero_capacity_and_independent_health_color(self) -> None:
        theme = THEMES[0]
        for maximum, color in ((8000, theme.good), (6000, theme.warn), (5999, theme.danger)):
            snap = parse_battery_dict({
                "CurrentCapacity": 0, "MaxCapacity": 100, "CycleCount": 0,
                "AppleRawCurrentCapacity": 0,
                "BatteryData": {"AppleRawMaxCapacity": maximum, "DesignCapacity": 10000},
            }, "Mac")
            canvas = render_dashboard(95, 34, DashboardState(snap, [], theme, Strings("en")))
            rows = canvas.render_ansi(truecolor=False, full_screen=False).splitlines()
            y = next(i for i, row in enumerate(rows) if "HP " in row)
            self.assertIn(f"0/{maximum} mAh", rows[y - 1])
            self.assertIn("0 cyc", rows[y])
            self.assertEqual(canvas.grid[y][rows[y].index("HP ") + 3].fg, color)
            self.assertIn(theme.danger, [cell.fg for cell in canvas.grid[y - 4]])

    def test_desktop_demo_cycle_and_controls(self) -> None:
        provider = DemoTelemetryProvider(DemoScenario.FULLY_CHARGED, initial_step=58)
        app = PwtopApp(provider=provider, is_demo=True, preload_demo_history=True)
        app.poll_once()
        app.handle_key("v")
        app.handle_key("d")
        for scenario in (DemoScenario.NO_BATTERY, DemoScenario.MAC_MINI):
            self.assertEqual(provider.scenario, scenario)
            self.assertTrue(app.history)
            self.assertTrue(all(p.system_load_w > 0 and p.battery_percent is None for p in app.history))
            app.handle_key("v")
            self.assertEqual(app.build_state().right_panel_mode, "top")
            for mode in ("input", "load", "all"):
                app.handle_key("g")
                self.assertEqual(app.build_state().chart_mode, mode)
            app.handle_key("l")
            frame = app.render_frame(80, 24, truecolor=False, full_screen=False)
            for label in ("电源输入", "整机负载", "无内置电池", "功率收支 (W)", "耗电排行"):
                self.assertIn(label, frame)
            app.handle_key("l")
            app.handle_key("d")
        self.assertEqual(provider.scenario, DemoScenario.FAST_CHARGING)
        self.assertIn("USB PD", app.render_frame(116, 34, truecolor=False, full_screen=False))

    def test_cjk_width_and_truncation(self) -> None:
        self.assertEqual(text_width("ABC"), 3)
        self.assertEqual(text_width("充电监控"), 8)
        self.assertEqual(text_width("MacBook 充电"), 12)
        self.assertLessEqual(text_width(truncate_text("MacBook 充电监控实时显示", 10)), 10)

    def test_braille_canvas_pixels(self) -> None:
        b = BrailleCanvas(4, 2)
        b.draw_line(0, 0, 7, 7, 2)
        c = Canvas(4, 2)
        b.blit_to(c, 0, 0)
        self.assertTrue(ord(c.grid[0][0].ch) >= 0x2801)

    def test_dashboard_exact_row_widths_across_sizes_languages_and_themes(self) -> None:
        for width, height in ((80, 24), (112, 34), (140, 40), (254, 34), (48, 16)):
            for lang in ("zh", "en"):
                for scenario in DemoScenario:
                    for theme in (THEMES[0], THEMES[-1]):
                        snap = DemoTelemetryProvider.make_snapshot(scenario, step=12)
                        hist = DemoTelemetryProvider.make_demo_history(scenario, count=40)
                        state = DashboardState(
                            snapshot=snap,
                            history=hist,
                            consumers=DemoTelemetryProvider.make_demo_consumers(step=2),
                            theme=theme,
                            strings=Strings(lang),
                            is_demo=True,
                            show_help=(width == 112 and scenario == DemoScenario.FAST_CHARGING),
                        )
                        canvas = render_dashboard(width, height, state)
                        self.assertEqual(len(canvas.grid), height)
                        plain_lines = canvas.render_ansi(truecolor=False, full_screen=False).split("\n")
                        self.assertEqual(len(plain_lines), height)
                        for row_idx, line in enumerate(plain_lines):
                            clean = line.replace("\033[0m", "")
                            self.assertEqual(
                                text_width(clean),
                                width,
                                f"Width mismatch at row {row_idx} for {width}x{height} {lang} {scenario}",
                            )

    def test_wide_terminals_expand_the_lower_panels_only(self) -> None:
        for scenario in (DemoScenario.FULLY_CHARGED, DemoScenario.FAST_CHARGING, DemoScenario.USB):
            snap = DemoTelemetryProvider.make_snapshot(scenario)
            state = DashboardState(snap, DemoTelemetryProvider.make_demo_history(scenario),
                                   THEMES[0], Strings("en"), DemoTelemetryProvider.make_demo_consumers())
            for mode, title in (("top", "TOP CONSUMERS"), ("battery_wave", "BATTERY FLOW")):
                state.right_panel_mode = mode
                previous = (0, 0)
                for width, height in ((170, 40), (268, 90), (320, 100)):
                    with self.subTest(size=(width, height), scenario=scenario, mode=mode):
                        canvas = render_dashboard(width, height, state)
                        rows = canvas.render_ansi(truecolor=False, full_screen=False).splitlines()
                        self.assertIn(snap.mac_model, rows[0])
                        self.assertEqual(rows[0].index("●"), width - 4)
                        self.assertTrue(rows[-1].startswith("  q quit"))
                        self.assertEqual(rows[1].index("╭─ INPUT"), 1)
                        self.assertEqual(rows[1].index("╮"), 70)
                        system = next(row for row in rows if " SYSTEM " in row)
                        start = system.index("╭─ SYSTEM")
                        self.assertEqual(system.index("╮", start) - start + 1, 32)
                        chart = next(row for row in rows if "POWER BALANCE" in row)
                        self.assertIn(title, chart)
                        self.assertEqual((chart.index("╭"), chart.rindex("╮")), (1, width - 2))
                        ends = [i for i, ch in enumerate(chart) if ch in "╭╮"]
                        self.assertEqual(ends, [i for i, ch in enumerate(rows[-2]) if ch in "╰╯"])
                        sizes = (ends[1] - ends[0] + 1, ends[3] - ends[2] + 1)
                        self.assertGreater(sizes[0], previous[0])
                        self.assertGreater(sizes[1], previous[1])
                        self.assertLessEqual(ends[2] - ends[1] - 1, 2)
                        previous = sizes
                        if scenario == DemoScenario.FULLY_CHARGED:
                            self.assertIn("DIRECT  22.4W", "\n".join(rows))
                            self.assertEqual(sum(row.count("▶") for row in rows), 1)

    def test_more_space_for_ranking_bars_preserves_all_consumers(self) -> None:
        snap = DemoTelemetryProvider.make_snapshot(DemoScenario.FULLY_CHARGED)
        consumers = DemoTelemetryProvider.make_demo_consumers()
        state = DashboardState(snap, [], THEMES[0], Strings("en"), consumers)
        for height, below in ((26, False), (42, True)):
            rows = render_dashboard(150, height, state).render_ansi(truecolor=False, full_screen=False).splitlines()
            header = next(row for row in rows if "TOP CONSUMERS" in row)
            column = header.rindex("╭")
            ranking = [row[column:] for row in rows]
            self.assertEqual(sum("■ " in row for row in ranking), len(consumers))
            first = next(i for i, row in enumerate(ranking) if "WindowServer" in row)
            self.assertIn("~", ranking[first])
            self.assertIn("█", ranking[first + int(below)])
            self.assertEqual(ranking[-2][0], "╰")

    def test_wide_ranking_and_stats_share_column_edges_across_device_changes(self) -> None:
        consumers = DemoTelemetryProvider.make_demo_consumers()
        for width in (198, 232, 268, 320):
            edge = None
            for scenario in (DemoScenario.FULLY_CHARGED, DemoScenario.USB):
                state = DashboardState(DemoTelemetryProvider.make_snapshot(scenario),
                                       DemoTelemetryProvider.make_demo_history(scenario),
                                       THEMES[0], Strings("en"), consumers)
                rows = render_dashboard(width, 64, state).render_ansi(truecolor=False, full_screen=False).splitlines()
                top = next(i for i, row in enumerate(rows) if "TOP CONSUMERS" in row)
                column = rows[top].rindex("╭")
                self.assertEqual(column, rows[1].rindex("╭"))
                if edge is not None:
                    self.assertEqual(column, edge)
                edge = column
                for before, after in (("Min", "CPU %"), ("Avg", "Impact"), ("Peak", "Power")):
                    self.assertEqual(rows[2].rindex(before) + len(before), rows[top + 1].rindex(after) + len(after))
                self.assertRegex(next(row for row in rows if "WindowServer" in row), r"31\.8 +34\.2 +~[0-9.]+W")
                if scenario == DemoScenario.USB:
                    self.assertRegex(next(row for row in rows if "USB-C 3 Out" in row), r"— +— +7\.51W")

    def test_charging_path_retains_arrow_and_chart_across_heights(self) -> None:
        snap = DemoTelemetryProvider.make_snapshot(DemoScenario.FAST_CHARGING)
        state = DashboardState(snap, [], THEMES[0], Strings("en"))
        for width, height, gap in ((80, 18, 1), (80, 24, 1), (254, 34, 3)):
            for phase in range(gap + 1):
                state.anim_frame = phase
                frame = render_dashboard(width, height, state).render_ansi(truecolor=False, full_screen=False)
                rows = frame.splitlines()
                top = next(i for i, row in enumerate(rows) if "┬" in row)
                col = rows[top].index("┬")
                self.assertEqual(rows[top + gap + 1][col], "▼")
                for offset in range(gap):
                    self.assertEqual(rows[top + offset + 1][col], "●" if phase == offset else "┃")
                self.assertIn("CHG +41.8W", rows[top + 1 + gap // 2])
                self.assertIn("POWER BALANCE", frame)

    def test_adapter_efficiency_label_fits_both_languages(self) -> None:
        snap = DemoTelemetryProvider.make_snapshot(DemoScenario.FAST_CHARGING)
        for width, lang, label in ((154, "en", "AC→DC ≈90%"), (112, "en", "AC→DC ≈90%"),
                                   (154, "zh", "适配器效率 ≈90%"), (112, "zh", "AC→DC ≈90%")):
            state = DashboardState(snap, [], THEMES[0], Strings(lang))
            frame = render_dashboard(width, 34, state).render_ansi(truecolor=False, full_screen=False)
            self.assertIn(label, frame)
        no_estimate = replace(snap, telemetry=replace(snap.telemetry, adapter_efficiency=None))
        state = DashboardState(no_estimate, [], THEMES[0], Strings("en"))
        frame = render_dashboard(154, 34, state).render_ansi(truecolor=False, full_screen=False)
        self.assertIn("PD 20V×4.8A", frame)
        self.assertNotIn("efficiency", frame)

    def test_power_paths_and_chart_share_rounding_only_for_balanced_samples(self) -> None:
        for supply, load, net, system_text, charge_text in (
            (84760, 73120, 11640, "73.1", "11.7"),
            (84760, 73140, 11620, "73.2", "11.6"),
            (84740, 73160, 11580, "73.1", "11.6"),
            (84761, 73120, 11640, "73.1", "11.6"),  # Keep even a 1 mW sensor discrepancy.
        ):
            with self.subTest(supply=supply, load=load, net=net):
                snap = parse_battery_dict({
                    "ExternalConnected": True, "IsCharging": True,
                    "PowerTelemetryData": {"SystemPowerIn": supply, "SystemLoad": load, "BatteryPower": net},
                }, "Mac")
                sample = TelemetrySample.from_snapshot(snap)
                state = DashboardState(snap, [sample], THEMES[0], Strings("en"))
                frame = render_dashboard(154, 34, state).render_ansi(truecolor=False, full_screen=False)
                self.assertIn(f"DIRECT  {system_text}W", frame)
                self.assertIn(f"CHG +{charge_text}W", frame)
                self.assertIn(f"Input {supply / 1000:.1f}W → Load {system_text}W", frame)
                self.assertIn(f"Battery +{charge_text}W", frame)
                self.assertEqual(sample.system_load_w, load / 1000)
                self.assertEqual(sample.net_battery_power_w, net / 1000)

    def test_wide_flow_labels_distinguish_simultaneous_sources(self) -> None:
        snap = parse_battery_dict({
            "ExternalConnected": True,
            "PowerTelemetryData": {"SystemLoad": 64000, "SystemPowerIn": 29500, "BatteryPower": -34500},
        }, mac_model="Mac")
        for lang, direct, battery in (("en", "DIRECT", "BATTERY"), ("zh", "直供", "供电")):
            state = DashboardState(snap, [], THEMES[0], Strings(lang))
            frame = render_dashboard(254, 34, state).render_ansi(truecolor=False, full_screen=False)
            self.assertIn(f"{direct}  29.5W", frame)
            self.assertIn(f"{battery}  34.5W", frame)
            self.assertEqual(frame.count("▶"), 2)
            self.assertNotIn("▼", frame)

    def test_hybrid_discharge_keeps_the_measured_input_and_battery_direction(self) -> None:
        snap = parse_battery_dict({
            "ExternalConnected": True,
            "PowerTelemetryData": {"SystemPowerIn": 29560, "SystemLoad": 64120, "BatteryPower": -34560},
        }, "Mac")
        state = DashboardState(snap, [TelemetrySample.from_snapshot(snap)], THEMES[0], Strings("en"))
        frame = render_dashboard(254, 34, state).render_ansi(truecolor=False, full_screen=False)
        self.assertIn("DIRECT  29.6W", frame)
        self.assertIn("BATTERY  34.5W", frame)
        self.assertIn("Input 29.6W (46%) · Battery -34.5W (54%) → Load 64.1W", frame)
        self.assertNotIn("CHG +", frame)

    def test_wide_desktop_omits_charging_and_unmeasured_watts(self) -> None:
        snap = parse_battery_dict({
            "BatteryInstalled": False, "PowerTelemetryData": {"SystemLoad": 12500},
        }, mac_model="Mac16,10")
        state = DashboardState(snap, [], THEMES[0], Strings("en"))
        frame = render_dashboard(254, 34, state).render_ansi(truecolor=False, full_screen=False)
        self.assertIn("DIRECT", frame)
        self.assertNotIn("DIRECT  12.5W", frame)
        self.assertIn("No internal battery", frame)
        self.assertNotIn("▼", frame)

    def test_keyboard_interactions(self) -> None:
        provider = DemoTelemetryProvider(DemoScenario.FAST_CHARGING, initial_step=58)
        app = PwtopApp(provider=provider, is_demo=True, preload_demo_history=True)
        app.poll_once()

        self.assertEqual(app.lang, "en")
        app.handle_key("l")
        self.assertEqual(app.lang, "zh")

        app.handle_key(" ")
        self.assertTrue(app.paused)
        app.handle_key("1")
        self.assertFalse(app.paused)
        self.assertEqual(app.interval_sec, 1.0)

        prev_theme = app.theme.name
        app.handle_key("t")
        self.assertNotEqual(app.theme.name, prev_theme)

        app.handle_key("g")
        self.assertEqual(app.build_state().chart_mode, "input")

        self.assertEqual(app.build_state().right_panel_mode, "top")
        app.handle_key("v")
        self.assertEqual(app.build_state().right_panel_mode, "battery_wave")

        app.handle_key("?")
        self.assertTrue(app.show_help)
        app.handle_key("x")
        self.assertFalse(app.show_help)

        app.handle_key("d")
        self.assertEqual(provider.scenario, DemoScenario.ON_BATTERY)

        app.handle_key("q")
        self.assertFalse(app._running)


if __name__ == "__main__":
    unittest.main()
