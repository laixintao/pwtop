from __future__ import annotations

import plistlib
import subprocess
import unittest
from dataclasses import replace
from unittest.mock import patch

from pwtop.canvas import text_width
from pwtop.i18n import Strings
from pwtop.ports import PowerPort, USBOutput, _locations, read_ports
from pwtop.telemetry import (
    DemoScenario, DemoTelemetryProvider, PowerConsumer, parse_battery_dict, render_plain_text_report,
)
from pwtop.themes import THEMES
from pwtop.usb_flow import device_art
from pwtop.widgets import DashboardState, render_dashboard


# USB-C display supplying the Mac and a phone drawing power at the same time.
BATTERY = {
    "ExternalConnected": True,
    "IsCharging": True,
    "BestAdapterIndex": 0,
    "AdapterDetails": {"Description": "pd charger", "Watts": 90, "AdapterVoltage": 20000, "Current": 4500},
    "PowerTelemetryData": {"SystemPowerIn": 66084, "SystemLoad": 38255, "BatteryPower": 27829},
    "PowerOutDetails": [{
        "PortIndex": 3, "Watts": 15129, "FilteredPower": 15003, "AdapterVoltage": 5124, "Current": 2952,
        "PDPowermW": 15000, "ConfiguredVoltage": 5000, "ConfiguredCurrent": 3000, "VConnPower": 73,
    }],
}
DISPLAY = PowerPort(2, location="left-front", device="Display", connected=True, is_input=True)
PHONE = PowerPort(3, location="right", device="iPhone", connected=True)


def frame(snap, width=116, height=34, lang="en", mode="top"):
    state = DashboardState(snap, [], THEMES[0], Strings(lang), [PowerConsumer("App", 10)], right_panel_mode=mode)
    return render_dashboard(width, height, state).render_ansi(truecolor=False, full_screen=False)


class TestPowerPorts(unittest.TestCase):
    @patch("pwtop.ports.subprocess.run")
    def test_selected_power_source_and_physical_locations(self, run):
        _locations.cache_clear()
        self.addCleanup(_locations.cache_clear)
        locations = [
            {"port-number": b"\x02\0\0\0", "port-location": b"left-front\0"},
            {"port-number": b"\x03\0\0\0", "port-location": b"right\0"},
        ]
        nodes = [
            {"PortTypeDescription": "HDMI", "PortNumber": 1, "ConnectionActive": True},
            {"PortTypeDescription": "USB-C", "PortNumber": 3, "ConnectionActive": True,
             "SOPMfgString": "iPhone\n", "IORegistryEntryChildren": [
                 {"FeatureTypeDescription": "Power In", "Active": False},
             ]},
            {"PortTypeDescription": "USB-C", "PortNumber": 2, "ConnectionActive": True,
             "IORegistryEntryChildren": [
                 {"FeatureTypeDescription": "Power In", "Active": False, "IORegistryEntryChildren": [
                     {"PowerSourceOptions": [{"Max Power (mW)": 15000}]},
                     {"WinningPowerSourceOption": {"Max Power (mW)": 90000}},
                 ]},
                 {"Active": True, "RoleDescription": "Source", "ProductName": "Display"},
             ]},
        ]
        run.side_effect = [subprocess.CompletedProcess([], 0, plistlib.dumps(data)) for data in (nodes, locations, [])]
        ports = read_ports()
        self.assertEqual(ports, (PHONE, DISPLAY))
        self.assertEqual(read_ports(), ())  # Connections are never cached.
        snap = parse_battery_dict(BATTERY, "Mac", ports=ports)
        self.assertEqual(snap.charger.input_port, DISPLAY)
        self.assertEqual(snap.telemetry.usb_outputs, (USBOutput(PHONE, 15129, 5124, 2952),))
        self.assertEqual(snap.telemetry.usb_power_out_w, 15.129)
        report = render_plain_text_report(snap)
        self.assertIn("Power input port: USB-C 2 (left front) · Display", report)
        self.assertIn("USB output via USB-C 3 (right) · iPhone: 15.129 W (5.124 V × 2.952 A)", report)

    def test_no_stale_output_after_disconnect_or_role_swap(self):
        for port in (replace(PHONE, connected=False), replace(PHONE, is_input=True)):
            snap = parse_battery_dict(BATTERY, "Mac", ports=(port,))
            self.assertIsNone(snap.telemetry.usb_power_out_w)
            self.assertNotIn("USB OUT", frame(snap))
            self.assertNotIn("USB output", render_plain_text_report(snap))

    def test_no_input_guess_when_ambiguous_or_unplugged(self):
        magsafe = PowerPort(1, "MagSafe 3", connected=True, is_input=True)
        snap = parse_battery_dict(BATTERY, "Mac", ports=(DISPLAY, magsafe))
        self.assertIsNone(snap.charger.input_port)
        snap = parse_battery_dict(BATTERY, "Mac", ports=(magsafe, PHONE))
        self.assertIn("Power input port: MagSafe 3", render_plain_text_report(snap))
        self.assertIn("MagSafe 3", frame(snap))
        snap = parse_battery_dict({**BATTERY, "ExternalConnected": False}, "Mac", ports=(DISPLAY, PHONE))
        self.assertNotIn("Power input port", render_plain_text_report(snap))
        self.assertIn("15.129 W", render_plain_text_report(snap))

    def test_power_role_before_meter_and_explicit_zero(self):
        fields = {
            "ExternalConnected": False,
            "FedDetails": [{}, {}, {"FedPortPowerRole": 1}],
            "PowerOutDetails": [{"PortIndex": 3, "ConfiguredCurrent": 3000, "PDPowermW": 15000}],
        }
        snap = parse_battery_dict(fields, "Mac", ports=(PHONE,))
        self.assertEqual(snap.telemetry.usb_outputs, (USBOutput(PHONE),))
        self.assertIsNone(snap.telemetry.usb_power_out_w)
        self.assertIn("iPhone: Not available", render_plain_text_report(snap))
        self.assertNotIn("USB-C 3 Out", frame(snap))
        fields["PowerOutDetails"] = [{"PortIndex": 3, "Watts": 0, "FilteredPower": 13000}]
        snap = parse_battery_dict(fields, "Mac", ports=(PHONE,))
        self.assertEqual(snap.telemetry.usb_power_out_w, 0.0)
        self.assertIn("iPhone: 0.000 W", render_plain_text_report(snap))

    @patch("pwtop.ports.subprocess.run")
    def test_optional_lookup_failure_preserves_battery_measurements(self, run):
        run.side_effect = [OSError(), subprocess.TimeoutExpired("ioreg", 2),
                           subprocess.CompletedProcess([], 0, b"not a plist")]
        for _ in range(3):
            snap = parse_battery_dict(BATTERY, "Mac", ports=read_ports())
            self.assertIsNone(snap.charger.input_port)
            self.assertEqual(snap.effective_input_w, 66.084)
            self.assertIn("USB output via USB-C 3: 15.129 W", render_plain_text_report(snap))

    def test_unnumbered_output_and_malformed_fields(self):
        snap = parse_battery_dict({"PowerOutDetails": [
            None, {}, {"Watts": True}, {"Watts": -1}, {"Watts": 2**64 - 1}, {"FilteredPower": 820},
        ]}, "Mac", ports=(PHONE,))
        self.assertEqual(snap.telemetry.usb_outputs, (USBOutput(PowerPort(None), 820),))
        self.assertIn("USB output via USB-C: 0.820 W", render_plain_text_report(snap))
        self.assertNotIn("iPhone", frame(snap))

    def test_multiple_outputs_count_once_against_system_load(self):
        snap = parse_battery_dict({
            "ExternalConnected": False,
            "PowerTelemetryData": {"SystemLoad": 20000, "BatteryPower": -20000},
            "PowerOutDetails": [{"PortIndex": 3, "Watts": 7000}, {"PortIndex": 1, "FilteredPower": 2500}],
        }, "Mac", ports=(PHONE,))
        self.assertIn("Total USB output: 9.500 W", render_plain_text_report(snap))
        text = frame(snap)
        self.assertIn("USB-C 3 Out", text)
        self.assertIn("USB-C 1 Out", text)
        self.assertIn("~10.5W", next(row for row in text.splitlines() if " App " in row))
        self.assertEqual(snap.effective_system_load_w, 20.0)
        self.assertEqual(snap.battery.net_power_w, -20.0)

    def test_port_details_visible_without_top_consumers(self):
        snap = parse_battery_dict(BATTERY, "Mac", ports=(PHONE, DISPLAY))
        for lang, title, left, right in (("en", "USB OUT", "left front", "right"), ("zh", "对外供电", "左前", "右侧")):
            for w, h in ((80, 24), (116, 34), (154, 40)):
                text = frame(snap, w, h, lang, "battery_wave")
                self.assertTrue(all(text_width(line) == w for line in text.splitlines()))
                for label in (title, "USB-C 2", left, "USB-C 3", right, "iPhone", "15.13W"):
                    self.assertIn(label, text)
                if w >= 116:
                    self.assertIn("5.12V × 2.95A", text)


class TestUSBFlow(unittest.TestCase):
    def setUp(self):
        self.snap = DemoTelemetryProvider.make_snapshot(DemoScenario.USB)

    def test_branches_start_at_system_and_end_at_devices_above_history(self):
        rows = frame(self.snap, 116, 40).splitlines()
        start = next(i for i, row in enumerate(rows) if "┬" in row)
        source = rows[start].index("┬")
        self.assertGreater(source, next(row for row in rows if " SYSTEM " in row).rindex("╭"))
        heading = next(i for i, row in enumerate(rows) if "USB OUT" in row)
        chart = next(i for i, row in enumerate(rows) if "POWER BALANCE" in row)
        self.assertIn("8.42W", rows[heading])
        targets = [i for i, row in enumerate(rows) if "◀" in row]
        self.assertEqual(len(targets), 3)
        self.assertEqual([rows[i][source] for i in targets], ["┫", "┫", "╯"])
        for i, name, reading in zip(targets, ("iPhone", "EarPods", "Portable SSD"), ("7.51W", "85mW", "0.82W")):
            self.assertTrue(start < heading < i < chart)
            self.assertIn(name, rows[i - 1])
            self.assertIn(reading, rows[i - 1])
            self.assertIn("USB-C", rows[i])
            self.assertIn("V × ", rows[i + 1])
            for j, line in enumerate(device_art(name), -1):
                self.assertIn(line, rows[i + j])

    def test_pulses_move_toward_phone_and_freeze_while_paused(self):
        snap = parse_battery_dict(BATTERY, "Mac", ports=(DISPLAY, PHONE))
        state = DashboardState(snap, [], THEMES[0], Strings("en"))

        def branch(phase):
            state.anim_frame = phase
            rows = render_dashboard(116, 34, state).render_ansi(truecolor=False, full_screen=False).splitlines()
            return next(row for row in rows if "◀" in row)

        pulse = branch(0).rindex("●")
        self.assertEqual(branch(1)[pulse - 1], "●")
        state.paused = True
        self.assertEqual(branch(2), branch(9))
        self.assertIn("◀━━", branch(2))

    def test_inactive_ports_have_no_flow_and_missing_power_is_distinct_from_zero(self):
        outputs = (USBOutput(PHONE, 0), USBOutput(PowerPort(1)))
        snap = replace(self.snap, telemetry=replace(self.snap.telemetry, usb_outputs=outputs))
        diagram = frame(snap).split("USB OUT", 1)[1].split("POWER BALANCE", 1)[0]
        self.assertEqual(sum("┄┄" in row for row in diagram.splitlines()), 2)
        self.assertIn("0.00W", diagram)
        self.assertIn("—", diagram)
        self.assertNotIn("◀", diagram)
        self.assertNotIn("●", diagram)

    def test_compact_branches_leave_room_for_history(self):
        for width in (52, 80, 116):
            for lang, chart in (("en", "POWER BALANCE"), ("zh", "功率收支")):
                rows = frame(self.snap, width, 24, lang).splitlines()
                self.assertTrue(all(text_width(row) == width for row in rows))
                self.assertTrue(any(chart in row for row in rows))
                branches = [row for row in rows if "◀" in row]
                self.assertEqual(len(branches), 3)
                self.assertEqual(len({text_width(row.split("◀")[0]) for row in branches}), 1)
                if width == 52:
                    self.assertTrue(any(row.endswith("├╮") for row in rows))

    def test_device_icons_are_distinct_and_fixed_width(self):
        names = ("iPhone", "EarPods", "AirPods Max", "SSD", "Mouse", "Keyboard", "iPad", "Display", "")
        self.assertEqual(len({device_art(name) for name in names}), len(names))
        self.assertEqual(device_art("iPhone"), device_art("IPHONE 15 Pro"))
        self.assertEqual(device_art("EarPods"), device_art("有线耳机"))
        self.assertEqual(device_art("unrecognized"), device_art(""))
        for name in names:
            self.assertEqual([text_width(line) for line in device_art(name)], [7, 7, 7])
