from __future__ import annotations

import plistlib
import struct
import subprocess
import unittest
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import patch
from uuid import UUID

from pwtop.canvas import text_width
from pwtop.device_art import device_art
from pwtop.i18n import Strings
from pwtop.ports import PowerPort, USBOutput, _locations, read_desktop_usb_outputs, read_ports
from pwtop.smc import USBChannel, read_usb_channels
from pwtop.telemetry import (
    DemoScenario, DemoTelemetryProvider, PowerConsumer, SystemTelemetryProvider, parse_battery_dict,
    render_plain_text_report,
)
from pwtop.themes import THEMES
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


class TestDesktopUSB(unittest.TestCase):
    identity = UUID("abcdefff-0000-1111-2222-123456789012")
    channel = USBChannel(1, identity.bytes, True, 5.0, 2.0)
    port = {"PortNumber": 3, "PortTypeDescription": "USB-C", "ConnectionActive": True, "SOPMfgString": "iPhone"}

    def controller(self, **fields):
        return {"UUID": str(self.identity).upper(), "IORegistryEntryChildren": [{**self.port, **fields}]}

    def test_read_channels_with_missing_and_invalid_values(self):
        def sample(value):
            return b"flt ", struct.pack("<f", value)

        data = {"D1UI": (b"hex_", self.identity.bytes), "D1JV": sample(5), "D1JI": sample(2),
                "D1PR": (b"ui8 ", b"\x01"), "D2UI": (b"hex_", bytes(16)), "D2JV": sample(5),
                "D2JI": sample(0), "D3JI": sample(float("nan")), "D3JV": sample(60),
                "D4JI": sample(-1), "D4JV": (b"ui32", bytes(4)), "D4PR": (b"ui8 ", b"\xff")}
        with patch("pwtop.smc._connection", return_value=nullcontext((None, None))), patch(
            "pwtop.smc._read_key", side_effect=lambda io, conn, key, sizes: data.get(key)
        ):
            self.assertEqual(read_usb_channels(), (self.channel, USBChannel(2, None, None, 5.0, 0.0)))
        with patch("pwtop.smc._connection", return_value=nullcontext(None)):
            self.assertEqual(read_usb_channels(), ())

    @patch("pwtop.ports._locations", return_value={3: "right"})
    @patch("pwtop.ports.read_usb_channels", return_value=(channel,))
    @patch("pwtop.ports._ioreg")
    def test_empty_battery_node_shows_usb_and_counts_watts_once(self, registry, *_):
        registry.return_value = [self.controller()]
        with patch.object(SystemTelemetryProvider, "_read_sysctl", return_value="Mac16,10"), patch(
            "pwtop.telemetry.subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"")
        ), patch("pwtop.telemetry.read_fans", return_value=()), patch(
            "pwtop.telemetry.read_power_sensors", return_value={"PSTR": 14.2, "PDTR": 14.2}
        ):
            snapshot = SystemTelemetryProvider().read_snapshot()
        self.assertEqual(snapshot.telemetry.usb_outputs, (USBOutput(PHONE, 10000, 5000, 2000),))
        report = render_plain_text_report(snapshot)
        self.assertIn("USB output via USB-C 3 (right) · iPhone: 10.000 W", report)
        self.assertNotIn(str(self.identity), report.lower())
        text = frame(snapshot, 144, 34)
        for part in ("No internal battery", "USB OUT", "10.00W", "USB-C 3 Out", "~4.2W"):
            self.assertIn(part, text)
        self.assertEqual(snapshot.effective_system_load_w, 14.2)

    @patch("pwtop.ports._locations", return_value={})
    @patch("pwtop.ports.read_usb_channels", return_value=(channel,))
    @patch("pwtop.ports._ioreg")
    def test_unknown_ambiguous_disconnected_and_input_ports_are_ignored(self, registry, channels, _):
        power_in = {"FeatureTypeDescription": "Power In",
                    "IORegistryEntryChildren": [{"WinningPowerSourceOption": {"Watts": 90}}]}
        for nodes in ([], [self.controller(ConnectionActive=False)], [self.controller(PortTypeDescription="MagSafe")],
                      [self.controller(IORegistryEntryChildren=[power_in])], [self.controller(), self.controller()],
                      [{**self.controller(), "UUID": "bad"}], [{**self.controller(), "UUID": "ab" * 16}]):
            registry.return_value = nodes
            self.assertEqual(read_desktop_usb_outputs(), ())
        registry.return_value = [self.controller()]
        for candidates in ((self.channel, replace(self.channel, index=2)), (replace(self.channel, controller=None),),
                           (replace(self.channel, present=False, volts=0, amps=0),)):
            channels.return_value = candidates
            self.assertEqual(read_desktop_usb_outputs(), ())

    def test_missing_current_differs_from_explicit_zero(self):
        with patch("pwtop.ports._controller_ports", return_value={self.identity.bytes: PHONE}), patch(
            "pwtop.ports.read_usb_channels"
        ) as channels:
            channels.return_value = (replace(self.channel, amps=None),)
            self.assertEqual(read_desktop_usb_outputs(), (USBOutput(PHONE),))
            channels.return_value = (replace(self.channel, amps=0),)
            self.assertEqual(read_desktop_usb_outputs(), (USBOutput(PHONE, 0, 5000, 0),))

    def test_usb_device_name_follows_the_port_path_across_reconnects(self):
        # Both the SMC channel number (1) and the USB bus number (3) differ
        # from the physical port's IORegistry location (4).
        controller = self.controller(PortNumber=4, PortDescription="Port-USB-C@4", SOPMfgString="")
        bus = {"UsbIOPort": "IOService:/example/Port-USB-C@4", "usb-c-port-number": 3,
               "IORegistryEntryChildren": [{"USB Product Name": "iPhone\n"}]}
        other = {"UsbIOPort": "IOService:/example/Port-USB-C@3",
                 "IORegistryEntryChildren": [{"USB Product Name": "SSD"}]}
        registries = {"AppleHPMDevice": [controller], "UsbIOPort": [other, bus], "port-location": []}

        def ioreg(command, **kwargs):
            return subprocess.CompletedProcess(command, 0, plistlib.dumps(registries[command[4]]))

        _locations.cache_clear()
        self.addCleanup(_locations.cache_clear)
        with patch("pwtop.ports.read_usb_channels", return_value=(self.channel,)), patch(
            "pwtop.ports.subprocess.run", side_effect=ioreg
        ):
            self.assertEqual(read_desktop_usb_outputs()[0].port, PowerPort(4, device="iPhone", connected=True))
            registries["AppleHPMDevice"] = [self.controller(PortNumber=4, ConnectionActive=False)]
            self.assertEqual(read_desktop_usb_outputs(), ())
            registries["AppleHPMDevice"] = [controller]
            bus["IORegistryEntryChildren"] = [{"USB Product Name": "AirPods Pro"}]
            self.assertEqual(read_desktop_usb_outputs()[0].port.device, "AirPods Pro")
            # A bus-powered hub can have more than one USB product on the same connector.
            registries["UsbIOPort"].append({**other, "UsbIOPort": bus["UsbIOPort"]})
            output, = read_desktop_usb_outputs()
            self.assertEqual(output.port.device, "")
            self.assertEqual(output.power_w, 10)

    def test_missing_and_unnumbered_battery_readings(self):
        with patch("pwtop.ports._controller_ports", return_value={self.identity.bytes: PHONE}), patch(
            "pwtop.ports.read_usb_channels", return_value=(self.channel,)
        ):
            self.assertEqual(read_desktop_usb_outputs((USBOutput(PHONE),)), (USBOutput(PHONE, 10000, 5000, 2000),))
            for output in (USBOutput(PHONE, 0), USBOutput(PowerPort(None), 2000)):
                self.assertEqual(read_desktop_usb_outputs((output,)), (output,))

    def test_existing_battery_meter_has_priority_on_desktops(self):
        raw = plistlib.dumps([{**BATTERY, "BatteryInstalled": False}])
        ssd = PowerPort(1, device="SSD", connected=True)
        other = USBChannel(2, b"b" * 16, False, 5, 0.2)
        with patch.object(SystemTelemetryProvider, "_read_sysctl", return_value="Mac"), patch(
            "pwtop.telemetry.subprocess.run", return_value=subprocess.CompletedProcess([], 0, raw)
        ), patch("pwtop.telemetry.read_fans", return_value=()), patch(
            "pwtop.telemetry.read_power_sensors", return_value={}
        ), patch("pwtop.telemetry.read_ports", return_value=(PHONE,)), patch(
            "pwtop.ports.read_usb_channels", return_value=(self.channel, other)
        ), patch("pwtop.ports._controller_ports", return_value={self.identity.bytes: PHONE, other.controller: ssd}):
            snapshot = SystemTelemetryProvider().read_snapshot()
        self.assertEqual(snapshot.telemetry.usb_outputs, (
            USBOutput(PHONE, 15129, 5124, 2952), USBOutput(ssd, 1000, 5000, 200),
        ))
        self.assertEqual(snapshot.telemetry.usb_power_out_w, 16.129)


class TestUSBFlow(unittest.TestCase):
    def setUp(self):
        self.snap = DemoTelemetryProvider.make_snapshot(DemoScenario.USB)

    def test_load_centered_between_sources_and_output_on_right(self):
        def box(rows, title):
            top = next(i for i, row in enumerate(rows) if title in row)
            row = rows[top]
            start = row.index(title)
            left = text_width(row[:row.rindex("╭", 0, start)])
            right = text_width(row[:row.index("╮", start)])
            bottom = next(i for i in range(top + 1, len(rows)) if
                          any(text_width(rows[i][:j]) == left for j, c in enumerate(rows[i]) if c == "╰"))
            return left, top, right, bottom

        for width, height in ((80, 24), (95, 34), (112, 34), (116, 40), (154, 42), (268, 90)):
            for lang, titles in (("en", (" INPUT ", " BATTERY ·", " SYSTEM ", "USB OUT", "POWER BALANCE")),
                                 ("zh", ("电源输入", "电池 ·", "整机负载", "对外供电", "功率收支"))):
                for scenario in (DemoScenario.USB, DemoScenario.FAST_CHARGING, DemoScenario.FULLY_CHARGED):
                    with self.subTest(width=width, lang=lang, scenario=scenario):
                        snap = DemoTelemetryProvider.make_snapshot(scenario)
                        rows = frame(snap, width, height, lang).splitlines()
                        supply, battery, system, usb, chart = titles
                        source = box(rows, supply)
                        batt = box(rows, battery)
                        load = box(rows, system)
                        history = box(rows, chart)
                        self.assertEqual(source[::2], batt[::2])
                        self.assertEqual(history[0], source[0])
                        self.assertLess(source[3], batt[1])
                        self.assertLess(batt[3], history[1])
                        self.assertLess(source[2], load[0])
                        self.assertLessEqual(source[3] - source[1] + 1, 6)
                        self.assertLessEqual(batt[3] - batt[1] + 1, 7)
                        self.assertLessEqual(load[3] - load[1] + 1, 11)
                        self.assertEqual(source[0], 1)
                        self.assertEqual(history[3], height - 2)
                        if width >= 206 and len(snap.telemetry.usb_outputs) <= 1:
                            self.assertLessEqual(abs(load[0] + load[2] - (width - 1)), 1)
                        if width >= 112 or not snap.telemetry.usb_outputs:
                            self.assertLessEqual(abs(load[1] + load[3] - source[1] - batt[3]), 1)
                        if not snap.telemetry.usb_outputs:
                            self.assertNotIn(usb, "\n".join(rows))
                            continue
                        device = box(rows, usb)
                        self.assertLess(device[3], history[1])
                        if width >= 112:
                            self.assertLess(load[2], device[0])
                            self.assertEqual(load[1::2], device[1::2])
                        else:
                            self.assertEqual(load[::2], device[::2])
                            self.assertLess(load[3], device[1])
                        self.assertLess(device[2], width - 1)
                        if width >= 206:
                            self.assertLessEqual(device[2], history[2])

    def test_partial_usb_output_keeps_known_watts_and_an_unknown_share(self):
        case = PowerPort(1, location="left-back", device="MagSafe Charging Case (USB-C)")
        outputs = (USBOutput(PHONE, 6558, 5198, 1262), USBOutput(case))
        telemetry = replace(self.snap.telemetry, usb_outputs=outputs)
        self.assertIsNone(telemetry.usb_power_out_w)
        snap = replace(self.snap, telemetry=telemetry)
        for lang, title, name in (("en", "USB OUT", "MagSafe Case"), ("zh", "对外供电", "MagSafe 充电盒")):
            rows = frame(snap, 268, 90, lang).splitlines()
            header = next(i for i, row in enumerate(rows) if title in row)
            self.assertIn("≥6.55W", rows[header])
            split = next(i for i, row in enumerate(rows) if "Mac —" in row)
            self.assertIn("USB ≥6.55W", rows[split])
            self.assertNotIn("▀", rows[split + 1])
            phone = next(i for i, row in enumerate(rows) if "iPhone" in row)
            self.assertIn(name, rows[phone])
            self.assertRegex(rows[phone + 1], r"6.56W +—")
            self.assertRegex(rows[phone + 2], r"USB-C 3 .* USB-C 1 ")
            self.assertIn("5.20V × 1.26A", rows[phone + 3])
            self.assertNotIn("USB-C 1 Out", "\n".join(rows))

    def test_tall_narrow_history_starts_below_all_devices(self):
        rows = frame(self.snap, 80, 40).splitlines()
        chart = next(i for i, row in enumerate(rows) if "POWER BALANCE" in row)
        usb_x = next(row.rindex("╭") for row in rows if "USB OUT" in row)
        system = next(row for row in rows if " SYSTEM " in row)
        self.assertEqual(rows[chart].rindex("╮"), system.rindex("╮"))
        for device, watts, port in (("iPhone", "7.51W", 3), ("AirPods", "85mW", 1), ("SSD", "0.82W", 2)):
            i = next(i for i, row in enumerate(rows) if device in row)
            self.assertLess(i + 2, chart)
            self.assertIn(watts, rows[i + 1][usb_x:])
            self.assertIn(f"USB-C {port}", rows[i + 2][usb_x:])

    def test_fanless_system_stays_compact_next_to_a_phone(self):
        snap = parse_battery_dict(BATTERY, "Mac", ports=(DISPLAY, PHONE))
        rows = frame(snap, 154, 48).splitlines()
        system = next(i for i, row in enumerate(rows) if " SYSTEM " in row)
        usb = next(i for i, row in enumerate(rows) if "USB OUT" in row)
        left = rows[system].index("╭─ SYSTEM")
        right = rows[usb].rindex("╭")
        self.assertEqual(system, usb + 1)
        self.assertEqual(rows[system + 7][left], "╰")
        self.assertEqual(rows[usb + 9][right], "╰")
        self.assertEqual(rows[usb + 5][right - 1], "▶")
        self.assertIn("USB-C 3 (right)", rows[usb + 7][right:])

    def test_portraits_share_name_power_and_port_baselines(self):
        for width, height in ((130, 24), (154, 40)):
            rows = frame(self.snap, width, height).splitlines()
            header = next(i for i, row in enumerate(rows) if "USB OUT" in row)
            self.assertIn("8.42W", rows[header])
            first = rows[header].rindex("╭") + 1
            slot = (rows[header].rindex("╮") - first) // 3
            for i, (name, reading, port) in enumerate((("iPhone", "7.51W", 3), ("AirPods Pro", "85mW", 1),
                                                        ("SSD", "0.82W", 2))):
                x = first + i * slot
                art = device_art(name)
                for j, line in enumerate(art):
                    self.assertIn(line, rows[header + 1 + j][x:x + slot])
                row = header + 1 + len(art)
                self.assertIn(name, rows[row][x:x + slot])
                self.assertIn(reading, rows[row + 1][x:x + slot])
                self.assertIn(f"USB-C {port}", rows[row + 2][x:x + slot])

    def test_system_load_breakdown_matches_usb_card_and_bar(self):
        telemetry = replace(self.snap.telemetry, system_load_mw=23700, usb_outputs=(USBOutput(PHONE, 6570),))
        snap = replace(self.snap, telemetry=telemetry)
        for theme in THEMES:
            canvas = render_dashboard(112, 34, DashboardState(snap, [], theme, Strings("en")))
            rows = canvas.render_ansi(truecolor=False, full_screen=False).splitlines()
            i = next(i for i, row in enumerate(rows) if "Mac 17.1W" in row)
            self.assertIn("USB 6.57W (28%)", rows[i])
            self.assertIn("6.57W", next(row for row in rows if "USB OUT" in row))
            bar = [c.fg for c in canvas.grid[i + 1] if c.ch == "▀"]
            self.assertEqual(len(bar), 26)
            self.assertEqual(bar, [theme.load] * 19 + [theme.warn] * 7)

    def test_missing_and_stale_readings_do_not_imply_a_negative_mac_load(self):
        for power, text in ((None, "USB —"), (30000, "USB 30.00W")):
            telemetry = replace(self.snap.telemetry, system_load_mw=23700, usb_outputs=(USBOutput(PHONE, power),))
            rows = frame(replace(self.snap, telemetry=telemetry)).splitlines()
            i = next(i for i, row in enumerate(rows) if "Mac —" in row)
            self.assertIn(text, rows[i])
            self.assertNotIn("%", rows[i])
            self.assertNotIn("▀", rows[i + 1])

    def test_pulses_move_right_toward_phone_and_freeze_while_paused(self):
        snap = parse_battery_dict(BATTERY, "Mac", ports=(DISPLAY, PHONE))
        state = DashboardState(snap, [], THEMES[0], Strings("en"))

        def branch(phase):
            state.anim_frame = phase
            rows = render_dashboard(154, 34, state).render_ansi(truecolor=False, full_screen=False).splitlines()
            end = next(row.rindex("╭") for row in rows if "USB OUT" in row)
            return next(row[end - 6:end] for row in rows if row[end - 1] == "▶")

        self.assertEqual(branch(0), "├●━━━▶")
        self.assertEqual(branch(1), "├━●━━▶")
        state.paused = True
        self.assertEqual(branch(0), "├━━━━▶")
        self.assertEqual(branch(1), branch(0))

    def test_inactive_ports_have_no_flow_and_missing_power_is_distinct_from_zero(self):
        outputs = (USBOutput(PHONE, 0), USBOutput(PowerPort(1)))
        snap = replace(self.snap, telemetry=replace(self.snap.telemetry, usb_outputs=outputs))
        rows = frame(snap).splitlines()
        header = next(i for i, row in enumerate(rows) if "USB OUT" in row)
        x = rows[header].rindex("╭")
        diagram = "\n".join(row[x - 3:] for row in rows[header:header + 11])
        self.assertIn("┄", diagram)
        self.assertIn("0.00W", diagram)
        self.assertIn("—", next(row for row in diagram.splitlines() if "0.00W" in row))
        for glyph in ("▶", "●", "ϟ"):
            self.assertNotIn(glyph, diagram)

    def test_only_powered_icons_light_up(self):
        phone, buds, _ = self.snap.telemetry.usb_outputs
        for theme in THEMES:
            for active in (True, False):
                outputs = (phone, replace(buds, power_mw=None)) if active else (replace(phone, power_mw=0), buds)
                snap = replace(self.snap, telemetry=replace(self.snap.telemetry, usb_outputs=outputs))
                canvas = render_dashboard(116, 34, DashboardState(snap, [], theme, Strings("en")))
                led = next(c for row in canvas.grid for c in row if c.ch == "•")
                self.assertEqual(led.fg, theme.muted if active else theme.good)
                self.assertEqual(any(c.ch == "ϟ" for row in canvas.grid for c in row), active)

    def test_compact_ports_leave_room_for_history(self):
        for width in (52, 80, 116):
            for lang, chart in (("en", "POWER BALANCE"), ("zh", "功率收支")):
                rows = frame(self.snap, width, 24, lang).splitlines()
                self.assertTrue(all(text_width(row) == width for row in rows))
                self.assertTrue(any(chart in row for row in rows))
                for name, port, watts in (("iPhone", "3", "7.51W"), ("AirPods", "1", "85mW"), ("SSD", "2", "0.82W")):
                    i = next(i for i, row in enumerate(rows) if name in row)
                    self.assertIn(watts, rows[i])
                    if width == 116:
                        self.assertIn("USB-C " + port, rows[i + 1])
                    else:
                        self.assertIn("C" + port, rows[i])

    def test_magsafe_case_uses_usb_product_name_and_keeps_port_visible(self):
        name = "MagSafe Charging Case (USB-C)"
        port = replace(PHONE, device=name)
        output = USBOutput(port, 2018, 5197, 388)
        snap = replace(self.snap, telemetry=replace(self.snap.telemetry, usb_outputs=(output,)))
        self.assertIn(name, render_plain_text_report(snap))
        for lang, label in (("en", "MagSafe Case"), ("zh", "MagSafe 充电盒")):
            text = frame(snap, 112, 34, lang)
            for line in (*device_art(name), label, "USB-C 3", "2.02W", "5.20V × 388mA"):
                self.assertIn(line, text)
            self.assertIn("MagSafe", frame(snap, 80, 24, lang))
        for compact in (True, False):
            case = device_art(name, compact=compact)
            for alias in ("AirPods Pro MagSafe Charging Case", "MAGSAFE 充电盒", "MagSafe 充電盒"):
                self.assertEqual(device_art(alias, compact=compact), case)
            self.assertNotEqual(device_art("MagSafe Charger", compact=compact), case)

    def test_device_icons_are_distinct_and_fixed_width(self):
        names = ("iPhone", "AirPods Pro", "EarPods", "AirPods Max", "Apple Watch", "SSD", "USB-C Hub",
                 "Mouse", "Keyboard", "iPad", "Display", "MagSafe Charging Case (USB-C)", "")
        for compact, w, h in ((True, 7, 3), (False, 9, 5)):
            icons = {device_art(name, compact=compact) for name in names}
            self.assertEqual(len(icons), len(names))
            for art in icons:
                self.assertEqual([text_width(line) for line in art], [w] * h)
        self.assertEqual(device_art("iPhone"), device_art("IPHONE 15 Pro"))
        self.assertEqual(device_art("AirPods"), device_art("AirPods Pro 2 Charging Case"))
        self.assertEqual(device_art("EarPods"), device_art("有线耳机"))
        self.assertEqual(device_art("unrecognized"), device_art(""))
