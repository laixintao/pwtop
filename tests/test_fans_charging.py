from __future__ import annotations

import plistlib
import struct
import unittest
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import patch

from pwtop.canvas import text_width
from pwtop.components import ComponentPower
from pwtop.i18n import Strings
from pwtop.smc import FanSpeed, _decode_sensor, read_fans
from pwtop.telemetry import (
    ChargeReason,
    DemoScenario,
    DemoTelemetryProvider,
    SystemTelemetryProvider,
    parse_battery_dict,
    render_plain_text_report,
)
from pwtop.themes import THEMES
from pwtop.widgets import DashboardState, render_dashboard


def frame(snap, width=128, height=34, lang="en"):
    state = DashboardState(snap, [], THEMES[0], Strings(lang))
    return render_dashboard(width, height, state).render_ansi(truecolor=False, full_screen=False)


class TestFanSpeed(unittest.TestCase):
    def test_rpm_decoding_keeps_zero_without_changing_power_sensors(self):
        self.assertEqual(_decode_sensor(b"fpe2", (5401).to_bytes(2, "big")), 1350.25)
        self.assertEqual(_decode_sensor(b"flt ", struct.pack("<f", 1458.5)), 1458.5)
        for kind, data in ((b"fpe2", bytes(2)), (b"flt ", bytes(4))):
            self.assertIsNone(_decode_sensor(kind, data))
            self.assertEqual(_decode_sensor(kind, data, allow_zero=True), 0)
        for value in (-1, float("nan"), float("inf")):
            self.assertIsNone(_decode_sensor(b"flt ", struct.pack("<f", value), allow_zero=True))

    def read(self, values):
        with patch("pwtop.smc._connection", return_value=nullcontext((None, None))), patch(
            "pwtop.smc._read_sensor", side_effect=lambda io, conn, key: values.get(key)
        ):
            return read_fans()

    def test_count_missing_fans_and_stopped_fans(self):
        self.assertEqual(self.read({"FNum": 0, "F0Ac": 1200}), ())
        self.assertEqual(self.read({"FNum": 2, "F0Tg": 2000, "F1Ac": 0}), (FanSpeed(2, 0),))
        self.assertEqual(self.read({"F0Ac": 1400.8, "F1Ac": -1}), (FanSpeed(1, 1401),))
        self.assertEqual(self.read({}), ())
        with patch("pwtop.smc._iokit", return_value=None):
            self.assertEqual(read_fans(), ())

    def test_limits_and_actual_rpm_in_desktop_and_laptop_reports(self):
        fans = self.read({"FNum": 1, "F0Ac": 1323.6, "F0Mn": 1350, "F0Mx": 5777, "F0Tg": 1400})
        self.assertEqual(fans, (FanSpeed(1, 1324, 1350, 5777, 1400),))
        for scenario in (DemoScenario.MAC_MINI, DemoScenario.FULLY_CHARGED):
            snap = replace(DemoTelemetryProvider.make_snapshot(scenario), fans=fans)
            self.assertIn("Fan 1: 1324 RPM (min 1350, max 5777, target 1400)", render_plain_text_report(snap))
            self.assertIn("1324 RPM", frame(snap))
            self.assertNotIn("RPM", frame(replace(snap, fans=())))

    def test_responsive_fan_rows_keep_system_and_chart(self):
        snap = DemoTelemetryProvider.make_snapshot(DemoScenario.FULLY_CHARGED)
        snap = replace(snap, fans=(FanSpeed(1, 0), FanSpeed(2, 1486, maximum=5777)))
        for w, h in ((80, 24), (112, 34), (140, 40)):
            for lang, label in (("zh", "风扇"), ("en", "FAN")):
                lines = frame(snap, w, h, lang).splitlines()
                self.assertTrue(all(text_width(line) == w for line in lines))
                cpu = next(i for i, line in enumerate(lines) if "CPU" in line)
                self.assertIn("GPU", lines[cpu])
                for n, rpm in ((1, 0), (2, 1486)):
                    self.assertIn(f"{label} {n}", lines[cpu + n])
                    self.assertIn(f"{rpm} RPM", lines[cpu + n])
                    self.assertTrue(lines[cpu + n].rstrip().endswith("│"))
                self.assertIn("POWER BALANCE" if lang == "en" else "功率收支", "\n".join(lines))


class TestChargeReason(unittest.TestCase):
    def snapshot(self, **fields):
        return parse_battery_dict({"ExternalConnected": True, "IsCharging": False, **fields}, "Mac")

    def test_full_and_unplug_override_stale_charger_data(self):
        fields = dict(FullyCharged=True, ChargerData={"NotChargingReason": 4194305, "SlowChargingReason": 1})
        full = self.snapshot(**fields)
        self.assertEqual(full.charge_reason, ChargeReason.FULL)
        self.assertIn("BATTERY · FULL", frame(full))
        self.assertIn("电池 · 已充满", frame(full, lang="zh"))
        self.assertEqual(frame(full).count("FULL"), 1)
        self.assertIn("4194305 (0x400001)", render_plain_text_report(full))
        unplugged = self.snapshot(ExternalConnected=False, InstantAmperage=-1200, Voltage=12300, **fields)
        self.assertIsNone(unplugged.charge_reason)
        self.assertIn("BATTERY · OUT", frame(unplugged))
        self.assertNotIn("NotChargingReason", render_plain_text_report(unplugged))

    def test_paused_does_not_guess_a_limit_from_soc_or_private_bits(self):
        snap = self.snapshot(CurrentCapacity=80, MaxCapacity=100, ChargerData={"NotChargingReason": 128})
        self.assertEqual(snap.charge_reason, ChargeReason.PAUSED)
        self.assertIn("CHARGING PAUSED", frame(snap))
        self.assertIn("0x80", frame(snap))
        for data in (None, "bad", {"SlowChargingReason": -1}, {"SlowChargingReason": 2**32 - 1}):
            self.assertIsNone(self.snapshot(IsCharging=True, ChargerData=data).charge_reason)

    def test_slow_charging_and_noncharging_source(self):
        snap = self.snapshot(IsCharging=True, ChargerData={"SlowChargingReason": 3},
                             PowerTelemetryData={"BatteryPower": 2500})
        self.assertEqual(snap.charge_reason, ChargeReason.SLOW)
        self.assertIn("SLOW CHARGING", frame(snap))
        self.assertIn("BATTERY · SLOW", frame(snap, 80, 24))
        self.assertIn("慢速充电", frame(snap, 80, 24, "zh"))
        self.assertIn("SlowChargingReason (raw): 3", render_plain_text_report(snap))
        self.assertEqual(self.snapshot(ExternalChargeCapable=False).charge_reason, ChargeReason.INCAPABLE)
        self.assertIsNone(self.snapshot(IsCharging=True, PowerTelemetryData={"BatteryPower": 400}).charge_reason)

    def test_deficit_requires_both_discharge_and_measured_input_shortfall(self):
        data = {"SystemLoad": 64000, "SystemPowerIn": 29500, "BatteryPower": -35000}
        snap = self.snapshot(PowerTelemetryData=data)
        self.assertEqual(snap.charge_reason, ChargeReason.DEFICIT)
        self.assertIn("POWER DEFICIT", frame(snap))
        self.assertIn("供电不足", frame(snap, lang="zh"))
        for override in ({"SystemLoad": 0}, {"SystemLoad": 29500}, {"BatteryPower": 0}):
            snap = self.snapshot(PowerTelemetryData={**data, **override})
            self.assertNotEqual(snap.charge_reason, ChargeReason.DEFICIT)

    @patch("pwtop.telemetry.read_power_sensors", return_value={})
    @patch("pwtop.telemetry.read_fans", return_value=(FanSpeed(1, 1500),))
    @patch("pwtop.telemetry.read_battery_sensors", return_value=(None, ()))
    @patch("pwtop.telemetry.ComponentSampler")
    @patch.object(SystemTelemetryProvider, "_read_sysctl", return_value="Mac")
    @patch("pwtop.telemetry.subprocess.run")
    def test_thermal_counter_requires_increase_during_continuous_connection(self, run, sysctl, sampler, *_):
        sampler.return_value.read.return_value = ComponentPower()
        provider = SystemTelemetryProvider()
        for connected, value, active in (
            (True, 10, False), (True, 10, False), (True, 12, True), (True, 1, False),
            (False, 2, False), (True, 90, False), (True, 91, True),
        ):
            run.return_value.stdout = plistlib.dumps([{
                "ExternalConnected": connected, "IsCharging": connected,
                "ChargerData": {"TimeChargingThermallyLimited": value},
            }])
            snap = provider.read_snapshot()
            self.assertEqual(snap.fans, (FanSpeed(1, 1500),))
            self.assertEqual(snap.charge_reason == ChargeReason.THERMAL, active)
            self.assertEqual("THERMAL LIMIT" in frame(snap), active)
