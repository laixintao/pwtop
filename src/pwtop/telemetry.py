"""macOS power/charger telemetry collector and parser (Python 3 stdlib only)."""

from __future__ import annotations

import datetime
import math
import plistlib
import subprocess
import threading
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Optional

from .components import ComponentPower, ComponentSampler
from .ports import PowerPort, USBOutput, read_desktop_usb_outputs, read_ports, usb_outputs
from .smc import FanSpeed, read_battery_sensors, read_fans, read_power_sensors, valid_cells


class PowerStatus(str, Enum):
    CHARGING = "charging"
    FULLY_CHARGED = "fully_charged"
    EXTERNAL_NOT_CHARGING = "external_not_charging"
    ON_BATTERY = "on_battery"
    NO_BATTERY = "no_battery"
    UNKNOWN = "unknown"


class ChargeReason(str, Enum):
    FULL = "Fully charged"
    THERMAL = "Thermal limit observed during the last interval"
    SLOW = "Slow charging reported by macOS"
    DEFICIT = "System load exceeds external input, battery supplying the difference"
    INCAPABLE = "External source cannot charge the battery"
    PAUSED = "Charging paused"


class DemoScenario(str, Enum):
    FAST_CHARGING = "charging"
    ON_BATTERY = "battery"
    USB = "usb"
    FULLY_CHARGED = "full"
    NO_BATTERY = "no_battery"
    MAC_MINI = "mac-mini"


@dataclass(frozen=True)
class USBPDProfile:
    index: int
    max_voltage_mv: Optional[int]
    max_current_ma: Optional[int]
    is_active: bool = False

    @property
    def max_voltage_v(self) -> Optional[float]:
        return None if self.max_voltage_mv is None else self.max_voltage_mv / 1000.0

    @property
    def max_current_a(self) -> Optional[float]:
        return None if self.max_current_ma is None else self.max_current_ma / 1000.0

    @property
    def max_watts(self) -> Optional[float]:
        if self.max_voltage_v is None or self.max_current_a is None:
            return None
        return self.max_voltage_v * self.max_current_a


@dataclass(frozen=True)
class ChargerMetrics:
    name: Optional[str] = None
    description: Optional[str] = None
    manufacturer: Optional[str] = None
    model: Optional[str] = None
    reported_watts: Optional[float] = None
    negotiated_voltage_mv: Optional[int] = None
    negotiated_current_ma: Optional[int] = None
    active_profile_index: Optional[int] = None
    usb_pd_profiles: tuple[USBPDProfile, ...] = field(default_factory=tuple)
    charge_capable: Optional[bool] = None
    not_charging_reason: Optional[int] = None
    slow_charging_reason: Optional[int] = None
    thermal_limit_time: Optional[int] = None
    thermal_limit_observed: bool = False
    input_port: Optional[PowerPort] = None

    @property
    def display_name(self) -> Optional[str]:
        for candidate in (self.name, self.description):
            if candidate and candidate.strip():
                return candidate.strip()
        return None

    @property
    def negotiated_voltage_v(self) -> Optional[float]:
        return None if self.negotiated_voltage_mv is None else self.negotiated_voltage_mv / 1000.0

    @property
    def negotiated_current_a(self) -> Optional[float]:
        return None if self.negotiated_current_ma is None else self.negotiated_current_ma / 1000.0


@dataclass(frozen=True)
class PowerConsumer:
    name: str
    energy_impact: float
    cpu_percent: float = 0.0
    kind: str = "app"  # "display" | "hardware" | "app"
    exact_watts: Optional[float] = None


@dataclass(frozen=True)
class PowerTelemetry:
    system_power_in_mw: Optional[int] = None
    system_voltage_in_mv: Optional[int] = None
    system_current_in_ma: Optional[int] = None
    system_load_mw: Optional[int] = None
    battery_power_mw: Optional[int] = None
    adapter_efficiency: Optional[float] = None
    usb_outputs: tuple[USBOutput, ...] = ()
    input_sensor: Optional[str] = None
    load_sensor: Optional[str] = None

    def with_desktop_sensors(self, sensors: dict[str, float]) -> PowerTelemetry:
        """Prefer IORegistry readings, then SMC total DC input or its single rail."""
        def reading(existing: Optional[int], key: str) -> Optional[int]:
            if existing is not None and existing > 0:
                return existing
            return round(sensors[key] * 1000) if key in sensors else None

        input_key = "PDTR" if "PDTR" in sensors else "PD0R"
        power_in = reading(self.system_power_in_mw, input_key)
        load = reading(self.system_load_mw, "PSTR")
        voltage = reading(self.system_voltage_in_mv, "VD0R")
        current = reading(self.system_current_in_ma, "ID0R")
        if not power_in and voltage and current:
            power_in = round(voltage * current / 1000)
            input_key = "V × A"
        return replace(
            self,
            system_power_in_mw=power_in,
            system_load_mw=load,
            system_voltage_in_mv=voltage,
            system_current_in_ma=current,
            input_sensor=input_key if power_in and not self.system_power_in_mw else None,
            load_sensor="PSTR" if load and not self.system_load_mw else None,
        )

    @property
    def system_power_in_w(self) -> Optional[float]:
        return None if self.system_power_in_mw is None else self.system_power_in_mw / 1000.0

    @property
    def system_voltage_in_v(self) -> Optional[float]:
        return None if self.system_voltage_in_mv is None else self.system_voltage_in_mv / 1000.0

    @property
    def system_current_in_a(self) -> Optional[float]:
        return None if self.system_current_in_ma is None else self.system_current_in_ma / 1000.0

    @property
    def dc_current_text(self) -> str:
        if self.system_current_in_a:
            return f"{self.system_current_in_a:.2f}A"
        if self.system_power_in_w and self.system_voltage_in_v:
            return f"≈{self.system_power_in_w / self.system_voltage_in_v:.2f}A"
        return "—"

    @property
    def system_load_w(self) -> Optional[float]:
        return None if self.system_load_mw is None else self.system_load_mw / 1000.0

    @property
    def battery_power_w(self) -> Optional[float]:
        return None if self.battery_power_mw is None else self.battery_power_mw / 1000.0

    @property
    def usb_power_out_mw(self) -> Optional[int]:
        readings = [output.power_mw for output in self.usb_outputs if output.power_mw is not None]
        return sum(readings) if readings and len(readings) == len(self.usb_outputs) else None

    @property
    def usb_power_out_w(self) -> Optional[float]:
        mw = self.usb_power_out_mw
        return None if mw is None else mw / 1000.0


@dataclass(frozen=True)
class BatteryMetrics:
    is_installed: bool
    external_connected: Optional[bool]
    is_charging: bool
    fully_charged: bool
    level_percent: Optional[float]
    voltage_mv: Optional[int]
    current_ma: Optional[int]
    net_power_w: Optional[float]
    device_name: Optional[str]
    cycle_count: Optional[int]
    design_cycle_count: Optional[int]
    estimated_minutes: Optional[int]
    is_estimate_to_full: bool
    raw_current_capacity_mah: Optional[int] = None
    raw_max_capacity_mah: Optional[int] = None
    design_capacity_mah: Optional[int] = None
    temperature_c: Optional[float] = None
    cell_voltages_mv: tuple[int, ...] = ()

    @property
    def cell_spread_mv(self) -> Optional[int]:
        if len(self.cell_voltages_mv) < 2:
            return None
        return max(self.cell_voltages_mv) - min(self.cell_voltages_mv)

    @property
    def voltage_v(self) -> Optional[float]:
        return None if self.voltage_mv is None else self.voltage_mv / 1000.0

    @property
    def current_a(self) -> Optional[float]:
        return None if self.current_ma is None else self.current_ma / 1000.0

    @property
    def health_percent(self) -> Optional[float]:
        if self.raw_max_capacity_mah is None or not self.design_capacity_mah:
            return None
        return max(0.0, min(120.0, self.raw_max_capacity_mah * 100.0 / self.design_capacity_mah))


@dataclass(frozen=True)
class PowerSnapshot:
    sample_time: datetime.datetime
    mac_model: str
    chip_name: Optional[str]
    status: PowerStatus
    battery: Optional[BatteryMetrics]
    charger: Optional[ChargerMetrics]
    telemetry: Optional[PowerTelemetry]
    components: ComponentPower = ComponentPower()
    fans: tuple[FanSpeed, ...] = ()

    @property
    def charge_reason(self) -> Optional[ChargeReason]:
        b, c, t = self.battery, self.charger, self.telemetry
        if not b or not b.external_connected or not c:
            return None
        if self.status == PowerStatus.FULLY_CHARGED:
            return ChargeReason.FULL
        # Require a measured shortfall as well as discharge. A battery may also
        # discharge intentionally while plugged in, e.g. during charge management.
        net = b.net_power_w or 0
        if net < -0.1 and t and t.system_power_in_mw and t.system_load_mw:
            if 0 < t.system_power_in_mw < t.system_load_mw - 100:
                return ChargeReason.DEFICIT
        if not b.is_charging and c.charge_capable is False:
            return ChargeReason.INCAPABLE
        if c.thermal_limit_observed:
            return ChargeReason.THERMAL
        if b.is_charging or net > 0.1:
            return ChargeReason.SLOW if c.slow_charging_reason else None
        return ChargeReason.PAUSED if net >= -0.1 else None

    @property
    def is_external_connected(self) -> bool:
        return self.status == PowerStatus.NO_BATTERY or bool(self.battery and self.battery.external_connected is True)

    @property
    def effective_input_w(self) -> Optional[float]:
        if not self.telemetry or not self.is_external_connected:
            return None
        if self.status == PowerStatus.NO_BATTERY and not self.telemetry.system_power_in_w:
            # Without a battery, the PSU supplies the system directly. Label this approximation.
            return self.telemetry.system_load_w or None
        return self.telemetry.system_power_in_w

    @property
    def effective_system_load_w(self) -> Optional[float]:
        if self.telemetry and self.telemetry.system_load_w is not None and self.telemetry.system_load_w > 0:
            return self.telemetry.system_load_w
        if self.status == PowerStatus.NO_BATTERY:
            return (self.telemetry.system_power_in_w or None) if self.telemetry else None
        if not self.is_external_connected:
            if self.battery and self.battery.net_power_w is not None and self.battery.net_power_w < -0.05:
                return abs(self.battery.net_power_w)
            # On battery with all power sensors at 0/unavailable = macOS post-unplug reset window
            return None
        if self.telemetry and self.telemetry.system_power_in_w is not None and self.battery and self.battery.net_power_w is not None:
            return max(0.0, self.telemetry.system_power_in_w - self.battery.net_power_w)
        return self.telemetry.system_load_w if self.telemetry else None

    @property
    def is_waiting_smc(self) -> bool:
        return (
            self.status == PowerStatus.ON_BATTERY
            and self.effective_system_load_w is None
            and (self.battery is None or self.battery.net_power_w is None)
        )


@dataclass(frozen=True)
class TelemetrySample:
    timestamp: datetime.datetime
    input_power_w: float
    system_load_w: float
    net_battery_power_w: float
    battery_percent: Optional[float]
    components: ComponentPower = ComponentPower()

    @classmethod
    def from_snapshot(cls, snap: PowerSnapshot) -> TelemetrySample:
        return cls(
            timestamp=snap.sample_time,
            input_power_w=snap.effective_input_w or 0.0,
            system_load_w=snap.effective_system_load_w or 0.0,
            net_battery_power_w=(snap.battery.net_power_w or 0.0) if snap.battery else 0.0,
            battery_percent=snap.battery.level_percent if snap.battery else None,
            components=snap.components,
        )


def signed(value: Any) -> Optional[int]:
    """IORegistry may expose negative battery current as an unsigned integer."""
    if value is None or isinstance(value, bool):
        return None
    ival = int(value)
    if ival >= 2**63:
        return ival - 2**64
    if 2**31 <= ival < 2**32:
        return ival - 2**32
    return ival


def quantity(
    value: Optional[float],
    unit: str,
    divisor: float = 1.0,
    unavailable: str = "Not available",
    show_plus: bool = False,
    precision: int = 2,
) -> str:
    if value is None or not math.isfinite(value):
        return unavailable
    scaled = value / divisor
    sign = "+" if show_plus and scaled > 0 else ""
    return f"{sign}{scaled:.{precision}f} {unit}"


def format_duration(minutes: int, hours_unit: str = "h", minutes_unit: str = "min") -> str:
    h, m = divmod(minutes, 60)
    if h == 0:
        return f"{m} {minutes_unit}"
    return f"{h} {hours_unit} {m} {minutes_unit}"


def _clean_str(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    # Device and process names go straight to the terminal and clipboard.
    stripped = "".join(ch for ch in value if ch.isprintable()).strip()
    return stripped if stripped else None


def _opt_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def _opt_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _charger_counter(value: Any) -> Optional[int]:
    # Reason codes are opaque bit fields. Exclude missing/all-ones sentinels.
    if type(value) is int and 0 <= value < 2**64 - 1 and value != 2**32 - 1:
        return value
    return None


def _parse_telemetry(battery_dict: dict[str, Any], ports: tuple[PowerPort, ...]) -> Optional[PowerTelemetry]:
    outputs = usb_outputs(battery_dict, ports)
    raw_telemetry = battery_dict.get("PowerTelemetryData")
    telemetry: Optional[PowerTelemetry] = None
    if isinstance(raw_telemetry, dict) or outputs:
        raw_t = raw_telemetry if isinstance(raw_telemetry, dict) else {}
        input_mw = _opt_int(raw_t.get("SystemPowerIn"))
        # AdapterEfficiencyLoss is the difference between these energy estimates.
        # Their ratio avoids assuming a sample duration or treating energy as mW.
        dc = _opt_int(raw_t.get("SystemEnergyConsumed"))
        wall = _opt_int(raw_t.get("WallEnergyEstimate"))
        efficiency = None
        if (input_mw or 0) > 0 and dc is not None and wall is not None and 0 < dc < wall:
            efficiency = dc / wall
        telemetry = PowerTelemetry(
            system_power_in_mw=input_mw,
            system_voltage_in_mv=_opt_int(raw_t.get("SystemVoltageIn")),
            system_current_in_ma=_opt_int(raw_t.get("SystemCurrentIn")),
            system_load_mw=_opt_int(raw_t.get("SystemLoad")),
            battery_power_mw=signed(raw_t.get("BatteryPower")),
            adapter_efficiency=efficiency,
            usb_outputs=outputs,
        )
    return telemetry


def parse_battery_dict(
    battery_dict: Optional[dict[str, Any]],
    mac_model: str,
    chip_name: Optional[str] = None,
    sample_time: Optional[datetime.datetime] = None,
    *,
    ports: tuple[PowerPort, ...] = (),
) -> PowerSnapshot:
    now = sample_time or datetime.datetime.now().astimezone()
    telemetry = _parse_telemetry(battery_dict, ports) if battery_dict else None
    if not battery_dict or battery_dict.get("BatteryInstalled") is False:
        return PowerSnapshot(
            sample_time=now,
            mac_model=mac_model,
            chip_name=chip_name,
            status=PowerStatus.NO_BATTERY,
            battery=None,
            charger=None,
            telemetry=telemetry,
        )

    connected = battery_dict.get("ExternalConnected")
    charger_data = battery_dict.get("ChargerData")
    charger_data = charger_data if isinstance(charger_data, dict) else {}
    charging = battery_dict.get("IsCharging", charger_data.get("IsCharging")) == 1
    fully_charged = bool(battery_dict.get("FullyCharged"))

    # Check ExternalConnected == False BEFORE FullyCharged: macOS keeps FullyCharged=True
    # for ~30s after unplugging at 100%, even though the Mac is already running on battery.
    if connected is False:
        status = PowerStatus.ON_BATTERY
    elif charging:
        status = PowerStatus.CHARGING
    elif fully_charged:
        status = PowerStatus.FULLY_CHARGED
    elif connected is True:
        status = PowerStatus.EXTERNAL_NOT_CHARGING
    else:
        status = PowerStatus.UNKNOWN

    capacity = _opt_float(battery_dict.get("CurrentCapacity"))
    maximum = _opt_float(battery_dict.get("MaxCapacity"))
    percent = (capacity * 100.0 / maximum) if (capacity is not None and maximum) else None

    bdata = battery_dict.get("BatteryData")
    bdata = bdata if isinstance(bdata, dict) else {}
    bdata_power_mw = signed(bdata.get("BatteryPower"))
    bdata_power_w = (bdata_power_mw / 1000.0) if bdata_power_mw is not None else None

    voltage = _opt_int(battery_dict.get("Voltage"))
    current = signed(battery_dict.get("InstantAmperage", battery_dict.get("Amperage")))
    gauge_power_w = (voltage * current / 1_000_000.0) if (voltage is not None and current is not None) else None

    # Prefer synchronous SMC PowerTelemetryData.BatteryPower (sampled on the exact same tick as
    # SystemPowerIn & SystemLoad, eliminating 20-30s SBS gas-gauge lag and power-balance drift!).
    # Fall back to BatteryData.BatteryPower, then Voltage * InstantAmperage.
    used_smc_power = False
    if telemetry is not None and telemetry.battery_power_w is not None:
        net_power: Optional[float] = telemetry.battery_power_w
        used_smc_power = True
    elif bdata_power_w is not None:
        net_power = bdata_power_w
        used_smc_power = True
    else:
        net_power = gauge_power_w

    # Physical invariant: when ExternalConnected is False, the battery CANNOT be charging (> 0W)
    # and a running Mac cannot consume 0.0W. Right after unplugging, macOS resets PowerTelemetryData
    # to 0 (or leaves stale positive +W) until the next ~60s SMC UpdateTime tick.
    if connected is False and (net_power is None or net_power > -0.05):
        if telemetry and telemetry.system_load_w and telemetry.system_load_w > 0.1:
            net_power = -telemetry.system_load_w
            used_smc_power = True
        elif bdata_power_w is not None and bdata_power_w < -0.1:
            net_power = bdata_power_w
            used_smc_power = True
        elif gauge_power_w is not None and gauge_power_w < -0.1:
            net_power = gauge_power_w
            used_smc_power = False
        else:
            # All sensors are 0 or stale positive: mark as waiting for SMC instead of showing fake 0.0W
            net_power = None
            current = None
            used_smc_power = False

    # Keep battery current consistent with synchronous SMC BatteryPower so Volt * Curr matches live W
    # (bq40z651 InstantAmperage only refreshes every ~15-30s over I2C).
    if used_smc_power and net_power is not None and voltage and voltage > 0:
        current = int(round(net_power * 1_000_000.0 / voltage))

    raw_minutes = _opt_int(battery_dict.get("AvgTimeToFull" if charging else "AvgTimeToEmpty"))
    if (charging or connected is False) and raw_minutes is not None and 0 < raw_minutes < 65535:
        estimated_minutes = raw_minutes
    else:
        estimated_minutes = None

    def capacity_mah(key: str, *, remaining: bool = False) -> Optional[int]:
        # A MacBook's full/design capacity exceeds the 0–100 percentage range.
        # Remaining charge, however, can legitimately reach zero.
        for source in (battery_dict, bdata):
            value = _opt_int(source.get(key))
            if value is not None and (0 if remaining else 101) <= value < 65535:
                return value
        return None

    raw_cur_cap = capacity_mah("AppleRawCurrentCapacity", remaining=True)
    raw_max_cap = capacity_mah("AppleRawMaxCapacity")
    design_cap = capacity_mah("DesignCapacity")
    # Legacy Intel MacBooks expose raw mAh directly in MaxCapacity/CurrentCapacity.
    if raw_max_cap is None and maximum is not None and 100 < maximum < 65535:
        raw_max_cap = int(maximum)
        if raw_cur_cap is None and capacity is not None:
            raw_cur_cap = int(capacity)
    # The gauge can also report mAh without the AppleRaw fields.
    if raw_cur_cap is None:
        raw_cur_cap = capacity_mah("RemainingCapacity", remaining=True)
    if raw_max_cap is None:
        raw_max_cap = capacity_mah("FullChargeCapacity")

    # Some Macs expose these in AppleSmartBattery. Prefer those values when available.
    temp = _opt_float(battery_dict.get("Temperature"))
    raw_cells = bdata.get("CellVoltage", battery_dict.get("CellVoltage"))
    cells: tuple[int, ...] = ()
    if isinstance(raw_cells, list) and all(type(v) is int for v in raw_cells):
        while raw_cells and raw_cells[-1] == 0:
            raw_cells = raw_cells[:-1]
        cells = valid_cells(tuple(raw_cells), voltage)

    battery = BatteryMetrics(
        is_installed=True,
        external_connected=connected if isinstance(connected, bool) else None,
        is_charging=charging,
        fully_charged=fully_charged,
        level_percent=percent,
        voltage_mv=voltage,
        current_ma=current,
        net_power_w=net_power,
        device_name=_clean_str(battery_dict.get("DeviceName")),
        cycle_count=_opt_int(battery_dict.get("CycleCount")),
        design_cycle_count=_opt_int(battery_dict.get("DesignCycleCount9C")),
        estimated_minutes=estimated_minutes,
        is_estimate_to_full=charging,
        raw_current_capacity_mah=raw_cur_cap,
        raw_max_capacity_mah=raw_max_cap,
        design_capacity_mah=design_cap,
        temperature_c=temp / 100 if temp and -3000 < temp < 10000 else None,
        cell_voltages_mv=cells,
    )

    charger: Optional[ChargerMetrics] = None
    if connected is True:
        adapter = battery_dict.get("AdapterDetails")
        if not isinstance(adapter, dict) or not adapter:
            raw_adapters = battery_dict.get("AppleRawAdapterDetails")
            index = battery_dict.get("BestAdapterIndex", 0)
            if isinstance(raw_adapters, list) and isinstance(index, int) and 0 <= index < len(raw_adapters):
                candidate = raw_adapters[index]
                adapter = candidate if isinstance(candidate, dict) else {}
            else:
                adapter = {}

        active_idx = _opt_int(adapter.get("UsbHvcHvcIndex"))
        neg_v_mv = _opt_int(adapter.get("AdapterVoltage"))
        neg_c_ma = _opt_int(adapter.get("Current"))
        raw_profiles = adapter.get("UsbHvcMenu")
        profiles: list[USBPDProfile] = []
        if isinstance(raw_profiles, list):
            for offset, item in enumerate(raw_profiles):
                if not isinstance(item, dict):
                    continue
                idx = _opt_int(item.get("Index"))
                if idx is None:
                    idx = offset
                profiles.append(
                    USBPDProfile(
                        index=idx,
                        max_voltage_mv=_opt_int(item.get("MaxVoltage")),
                        max_current_ma=_opt_int(item.get("MaxCurrent")),
                        is_active=(active_idx is not None and active_idx == idx),
                    )
                )

        # USB PD 3.1 EPR (e.g. 28V x 5A = 140W, UsbHvcHvcIndex >= 7): macOS UsbHvcMenu only lists
        # legacy SPR profiles (5V/9V/15V/20V) and omits the active EPR PDO! Reconcile with the
        # negotiated AdapterVoltage/Current so the live EPR profile is displayed and highlighted.
        if neg_v_mv and neg_v_mv > 0 and neg_c_ma and neg_c_ma > 0 and not any(p.is_active for p in profiles):
            matched = False
            for i, prof in enumerate(profiles):
                if prof.max_voltage_mv is not None and abs(prof.max_voltage_mv - neg_v_mv) <= 500:
                    profiles[i] = USBPDProfile(
                        index=prof.index,
                        max_voltage_mv=prof.max_voltage_mv,
                        max_current_ma=prof.max_current_ma,
                        is_active=True,
                    )
                    matched = True
                    break
            if not matched:
                profiles.append(
                    USBPDProfile(
                        index=active_idx if active_idx is not None else len(profiles),
                        max_voltage_mv=neg_v_mv,
                        max_current_ma=neg_c_ma,
                        is_active=True,
                    )
                )
                profiles.sort(key=lambda p: (p.max_voltage_mv or 0, p.max_current_ma or 0))

        capable = battery_dict.get("ExternalChargeCapable")
        inputs = [p for p in ports if p.is_input and p.connected is not False]
        charger = ChargerMetrics(
            input_port=inputs[0] if len(inputs) == 1 else None,
            name=_clean_str(adapter.get("Name")),
            description=_clean_str(adapter.get("Description")),
            manufacturer=_clean_str(adapter.get("Manufacturer")),
            model=_clean_str(adapter.get("Model")),
            reported_watts=_opt_float(adapter.get("Watts")),
            negotiated_voltage_mv=neg_v_mv,
            negotiated_current_ma=neg_c_ma,
            active_profile_index=active_idx,
            usb_pd_profiles=tuple(profiles),
            charge_capable=bool(capable) if capable in (0, 1) else None,
            not_charging_reason=_charger_counter(charger_data.get("NotChargingReason")),
            slow_charging_reason=_charger_counter(charger_data.get("SlowChargingReason")),
            thermal_limit_time=_charger_counter(charger_data.get("TimeChargingThermallyLimited")),
        )

    return PowerSnapshot(
        sample_time=now,
        mac_model=mac_model,
        chip_name=chip_name,
        status=status,
        battery=battery,
        charger=charger,
        telemetry=telemetry,
    )


def parse_ioreg_plist(
    raw_bytes: bytes,
    mac_model: str,
    chip_name: Optional[str] = None,
    sample_time: Optional[datetime.datetime] = None,
    *,
    ports: tuple[PowerPort, ...] = (),
) -> PowerSnapshot:
    # Desktop Macs (Mac mini / Studio / iMac / Mac Pro) and macOS VMs have no AppleSmartBattery
    # node, so `ioreg -a -r -c AppleSmartBattery` exits 0 with empty stdout.
    if not raw_bytes or not raw_bytes.strip():
        return parse_battery_dict(None, mac_model=mac_model, chip_name=chip_name, sample_time=sample_time)
    batteries = plistlib.loads(raw_bytes)
    first = batteries[0] if isinstance(batteries, list) and batteries else (batteries if isinstance(batteries, dict) else None)
    return parse_battery_dict(first, mac_model=mac_model, chip_name=chip_name, sample_time=sample_time, ports=ports)


def render_plain_text_report(snapshot: PowerSnapshot, consumers: Optional[list[PowerConsumer]] = None) -> str:
    """Renders a detailed plain-text macOS power & charger report."""
    def port_text(port: PowerPort) -> str:
        position = f" ({port.location.replace('-', ' ')})" if port.location else ""
        device = f" · {port.device}" if port.device else ""
        return port.label + position + device

    def append_consumers() -> None:
        if consumers:
            lines.append("\nTop consumers (relative energy impact, CPU):")
            for item in consumers:
                lines.append(f"  {item.name}: {item.energy_impact:.1f}, {item.cpu_percent:.1f}%")

    lines: list[str] = []
    lines.append(f"Sample time: {snapshot.sample_time.astimezone().isoformat(timespec='seconds')}")
    lines.append(f"Mac model: {snapshot.mac_model}")
    if snapshot.chip_name:
        lines.append(f"Processor: {snapshot.chip_name}")
    for fan in snapshot.fans:
        speeds = [f"{label} {value}" for label, value in (
            ("min", fan.minimum), ("max", fan.maximum), ("target", fan.target)
        ) if value is not None]
        suffix = f" ({', '.join(speeds)})" if speeds else ""
        lines.append(f"Fan {fan.number}: {fan.rpm} RPM{suffix}")

    t = snapshot.telemetry or PowerTelemetry()
    if snapshot.charger and snapshot.charger.input_port and snapshot.is_external_connected:
        lines.append(f"Power input port: {port_text(snapshot.charger.input_port)}")
    for output in t.usb_outputs:
        watts = quantity(output.power_w, "W", precision=3)
        details = ""
        if output.voltage_mv is not None and output.current_ma is not None:
            details = f" ({output.voltage_mv / 1000:.3f} V × {output.current_ma / 1000:.3f} A)"
        lines.append(f"USB output via {port_text(output.port)}: {watts}{details}")
    if len(t.usb_outputs) > 1 and t.usb_power_out_w is not None:
        lines.append(f"Total USB output: {quantity(t.usb_power_out_w, 'W', precision=3)}")

    if not snapshot.battery or not snapshot.battery.is_installed:
        lines.append("Power source: AC (no internal battery)")
        src_in = t.input_sensor or ("estimated from load" if not t.system_power_in_w and t.system_load_w else None)
        src_load = t.load_sensor or ("estimated from input" if not t.system_load_w and t.system_power_in_w else None)
        for label, value, source in (
            ("DC input power", snapshot.effective_input_w, src_in),
            ("System load power", snapshot.effective_system_load_w, src_load),
        ):
            suffix = f" ({source})" if source else ""
            lines.append(f"{label}: {quantity(value, 'W')}{suffix}")
        if t.system_voltage_in_v or t.system_current_in_a:
            lines.append(f"DC voltage / current: {quantity(t.system_voltage_in_v, 'V')} / {t.dc_current_text}")
        append_consumers()
        return "\n".join(lines)

    status_map = {
        PowerStatus.CHARGING: "Charging",
        PowerStatus.FULLY_CHARGED: "Fully charged",
        PowerStatus.EXTERNAL_NOT_CHARGING: "External power connected, not charging",
        PowerStatus.ON_BATTERY: "Running on battery",
        PowerStatus.NO_BATTERY: "No internal battery",
        PowerStatus.UNKNOWN: "Unknown",
    }
    b = snapshot.battery
    lines.append(f"Status: {status_map[snapshot.status]}")
    lines.append(f"Battery level: {quantity(b.level_percent, '%')}")
    for label, capacity in (
        ("Remaining", b.raw_current_capacity_mah),
        ("Full charge", b.raw_max_capacity_mah),
        ("Design", b.design_capacity_mah),
    ):
        if capacity is not None:
            lines.append(f"{label} capacity: {capacity} mAh")
    if b.health_percent is not None:
        lines.append(f"Battery health: {b.health_percent:.1f} %")
    lines.append(f"Net battery power (+ charging, - discharging): {quantity(b.net_power_w, 'W', precision=3)}")
    load = snapshot.effective_system_load_w
    source = t.load_sensor or "telemetry"
    if load is not None and load != t.system_load_w:
        source = "estimated from input and battery" if snapshot.is_external_connected else "estimated from battery"
    lines.append(f"System load power ({source}): {quantity(load, 'W', precision=3)}")
    lines.append(f"Battery voltage / current: {quantity(b.voltage_mv, 'V', 1000)} / {quantity(b.current_ma, 'A', 1000)}")
    if b.temperature_c is not None:
        lines.append(f"Battery temperature: {b.temperature_c:.1f} °C")
    if b.cell_spread_mv is not None:
        cells = " / ".join(f"{v / 1000:.3f} V" for v in b.cell_voltages_mv)
        lines.append(f"Cell voltages: {cells} (spread {b.cell_spread_mv} mV)")
    power = snapshot.components
    if power.cpu_w is not None:
        source = "visible processes, estimate" if power.cpu_from_processes else "IOReport"
        lines.append(f"CPU power ({source}): {power.cpu_w:.2f} W")
    if power.gpu_w is not None:
        lines.append(f"GPU power (IOReport): {power.gpu_w:.2f} W")
    lines.append(f"Battery device: {b.device_name or 'Not available'}")
    lines.append(f"Cycle count: {b.cycle_count if b.cycle_count is not None else 'Not available'}")

    if b.estimated_minutes is not None:
        label = "Estimated time to full" if b.is_estimate_to_full else "Estimated time remaining"
        h, m = divmod(b.estimated_minutes, 60)
        lines.append(f"{label}: {h} h {m} min")

    if snapshot.is_external_connected:
        c = snapshot.charger or ChargerMetrics()
        lines.append("")
        lines.append(f"Charger device: {c.display_name or 'Not available'}")
        lines.append(f"Charger manufacturer: {c.manufacturer or 'Not available'}")
        lines.append(f"Charger model: {c.model or 'Not available'}")
        reason = snapshot.charge_reason
        if reason and reason != ChargeReason.FULL:
            lines.append(f"Charging detail: {reason.value}")
        if c.charge_capable is not None:
            lines.append(f"External source can charge: {'Yes' if c.charge_capable else 'No'}")
        for key, code in (("NotChargingReason", c.not_charging_reason), ("SlowChargingReason", c.slow_charging_reason)):
            if code:
                lines.append(f"{key} (raw): {code} (0x{code:X})")
        if c.thermal_limit_time is not None:
            lines.append(f"TimeChargingThermallyLimited (counter): {c.thermal_limit_time}")
        lines.append(f"Reported charger power limit (not live): {quantity(c.reported_watts, 'W')}")
        lines.append(
            f"Negotiated voltage / current limit: "
            f"{quantity(c.negotiated_voltage_mv, 'V', 1000)} / {quantity(c.negotiated_current_ma, 'A', 1000)}"
        )
        if t.adapter_efficiency is not None:
            lines.append(f"Estimated adapter efficiency: {t.adapter_efficiency:.1%}")
        source = t.input_sensor or "telemetry"
        lines.append(f"DC input power ({source}): {quantity(t.system_power_in_w, 'W', precision=3)}")
        lines.append(
            f"Input voltage / current (telemetry): "
            f"{quantity(t.system_voltage_in_mv, 'V', 1000)} / {quantity(t.system_current_in_ma, 'A', 1000)}"
        )
        if c.usb_pd_profiles:
            prof_text = "; ".join(
                f"{quantity(p.max_voltage_mv, 'V', 1000)} × {quantity(p.max_current_ma, 'A', 1000)}"
                for p in c.usb_pd_profiles
            )
            lines.append(f"USB PD profiles: {prof_text}")

    append_consumers()
    note = "\nNote: System readings may refresh at different times."
    if snapshot.is_external_connected:
        note += " DC input at the Mac supplies system load and battery charging. Adapter loss occurs upstream."
    lines.append(note)
    return "\n".join(lines)


def _macbook_ac_power(telemetry: Optional[PowerTelemetry]) -> Optional[PowerTelemetry]:
    """Supplement missing AC readings without replacing explicit zeros or battery data."""
    t = telemetry or PowerTelemetry()
    if t.system_power_in_mw is not None and t.system_load_mw is not None:
        return telemetry

    sensors = read_power_sensors()
    if t.system_power_in_mw is None:
        for key in ("PDTR", "PD0R"):
            if key in sensors:
                t = replace(t, system_power_in_mw=round(sensors[key] * 1000), input_sensor=key)
                break
    # The battery can supply part of the load. Never use PSTR as an input reading.
    if t.system_load_mw is None and "PSTR" in sensors:
        t = replace(t, system_load_mw=round(sensors["PSTR"] * 1000), load_sensor="PSTR")
    return t if t.input_sensor or t.load_sensor else telemetry


class SystemTelemetryProvider:
    """Reads live telemetry via /usr/sbin/ioreg and /usr/sbin/sysctl."""

    def __init__(self) -> None:
        self.mac_model = self._read_sysctl("hw.model") or "Mac"
        self.chip_name = self._read_sysctl("machdep.cpu.brand_string")
        self._components: Optional[ComponentSampler] = None
        self._thermal_time: Optional[int] = None

    @staticmethod
    def _read_sysctl(key: str) -> Optional[str]:
        try:
            res = subprocess.run(
                ["/usr/sbin/sysctl", "-n", key],
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            )
            val = res.stdout.strip()
            return val if val else None
        except (OSError, subprocess.SubprocessError):
            return None

    def read_snapshot(self) -> PowerSnapshot:
        res = subprocess.run(
            ["/usr/sbin/ioreg", "-a", "-r", "-c", "AppleSmartBattery"],
            check=True,
            capture_output=True,
            timeout=10,
        )
        snap = parse_ioreg_plist(res.stdout, mac_model=self.mac_model, chip_name=self.chip_name,
                                 ports=read_ports() if res.stdout.strip() else ())
        # A nonzero cumulative counter alone does not indicate a current limit.
        previous = self._thermal_time
        self._thermal_time = snap.charger.thermal_limit_time if snap.charger else None
        if snap.charger and previous is not None and self._thermal_time is not None and self._thermal_time > previous:
            snap = replace(snap, charger=replace(snap.charger, thermal_limit_observed=True))
        snap = replace(snap, fans=read_fans())
        if snap.status == PowerStatus.NO_BATTERY:
            telemetry = (snap.telemetry or PowerTelemetry()).with_desktop_sensors(read_power_sensors())
            outputs = read_desktop_usb_outputs(telemetry.usb_outputs)
            return replace(snap, telemetry=replace(telemetry, usb_outputs=outputs))

        battery = snap.battery
        if battery is None:
            return snap
        if snap.is_external_connected:
            snap = replace(snap, telemetry=_macbook_ac_power(snap.telemetry))
        if battery.temperature_c is None or not battery.cell_voltages_mv:
            temp, cells = read_battery_sensors(battery.voltage_mv)
            battery = replace(
                battery,
                temperature_c=battery.temperature_c if battery.temperature_c is not None else temp,
                cell_voltages_mv=battery.cell_voltages_mv or cells,
            )
        if self._components is None:
            self._components = ComponentSampler()
        return replace(snap, battery=battery, components=self._components.read())


class DemoTelemetryProvider:
    """Animated realistic telemetry provider for --demo mode & visual testing."""

    def __init__(self, scenario: DemoScenario = DemoScenario.FAST_CHARGING, initial_step: int = 0) -> None:
        self.scenario = scenario
        self.step = initial_step

    def set_scenario(self, scenario: DemoScenario, reset_step: int = 0) -> None:
        self.scenario = scenario
        self.step = reset_step

    def read_snapshot(self) -> PowerSnapshot:
        snap = self.make_snapshot(self.scenario, step=self.step)
        self.step += 1
        return snap

    @staticmethod
    def make_snapshot(
        scenario: DemoScenario,
        step: int = 0,
        timestamp: Optional[datetime.datetime] = None,
    ) -> PowerSnapshot:
        now = timestamp or datetime.datetime.now().astimezone()
        w1 = math.sin(step * 0.28)
        w2 = math.cos(step * 0.19)
        fans = (
            FanSpeed(1, round(1810 + 370 * w2), 1350, 5777, 1800),
            FanSpeed(2, round(1970 + 390 * w1), 1350, 5777, 1950),
        )

        def demo_cells(voltage_mv: int) -> tuple[int, int, int]:
            mid = voltage_mv // 3
            return mid + 2, mid, voltage_mv - 2 * mid - 2

        if scenario == DemoScenario.FAST_CHARGING:
            input_mw = round(74200 + w1 * 7400)
            load_mw = round(27600 + w2 * 4800)
            net_mw = input_mw - load_mw
            voltage_mv = int(12620 + w1 * 40)
            current_ma = round(net_mw * 1000 / voltage_mv)
            in_v_mv = int(19840 + w1 * 35)
            in_a_ma = round(input_mw * 1000 / in_v_mv)
            return PowerSnapshot(
                sample_time=now,
                mac_model="Mac16,7",
                chip_name="Apple M4 Pro",
                status=PowerStatus.CHARGING,
                fans=fans,
                components=ComponentPower(9.8 + w2 * 3.4, 3.6 + w1),
                battery=BatteryMetrics(
                    is_installed=True,
                    external_connected=True,
                    is_charging=True,
                    fully_charged=False,
                    level_percent=min(99.0, 76.0 + step * 0.08),
                    voltage_mv=voltage_mv,
                    current_ma=current_ma,
                    net_power_w=net_mw / 1000,
                    device_name="bq40z651",
                    cycle_count=168,
                    design_cycle_count=1000,
                    estimated_minutes=38,
                    is_estimate_to_full=True,
                    raw_current_capacity_mah=5622,
                    temperature_c=34.1 + w1,
                    cell_voltages_mv=demo_cells(voltage_mv),
                    raw_max_capacity_mah=7397,
                    design_capacity_mah=8579,
                ),
                charger=ChargerMetrics(
                    input_port=PowerPort(2, location="left-front", is_input=True),
                    name="96W USB-C Power Adapter",
                    description="pd charger",
                    manufacturer="Apple Inc.",
                    model="A2166",
                    reported_watts=96.0,
                    negotiated_voltage_mv=20000,
                    negotiated_current_ma=4800,
                    active_profile_index=3,
                    usb_pd_profiles=(
                        USBPDProfile(0, 5000, 3000, False),
                        USBPDProfile(1, 9000, 3000, False),
                        USBPDProfile(2, 15000, 3000, False),
                        USBPDProfile(3, 20000, 4800, True),
                    ),
                ),
                telemetry=PowerTelemetry(
                    system_power_in_mw=input_mw,
                    system_voltage_in_mv=in_v_mv,
                    system_current_in_ma=in_a_ma,
                    system_load_mw=load_mw,
                    battery_power_mw=net_mw,
                    adapter_efficiency=0.90,
                    usb_outputs=(USBOutput(PowerPort(3, location="right", device="SSD"), 820, 5000, 164),),
                ),
            )

        if scenario in (DemoScenario.ON_BATTERY, DemoScenario.USB):
            load_mw = round(16500 + w1 * 3800 + w2 * 1400)
            voltage_mv = int(11840 - w1 * 30)
            current_ma = -round(load_mw * 1000 / voltage_mv)
            outputs: tuple[USBOutput, ...] = (
                USBOutput(PowerPort(3, location="right", device="iPhone"), 7515, 5010, 1500),
            )
            if scenario == DemoScenario.USB:
                outputs += (
                    USBOutput(PowerPort(1, location="left-back", device="AirPods Pro"), 85, 5000, 17),
                    USBOutput(PowerPort(2, location="left-front", device="Portable SSD"), 820, 5000, 164),
                )
            return PowerSnapshot(
                sample_time=now,
                mac_model="Mac16,7",
                chip_name="Apple M4 Pro",
                status=PowerStatus.ON_BATTERY,
                fans=fans,
                components=ComponentPower(4.7 + w1 * 2.1, 1.3 + w2),
                battery=BatteryMetrics(
                    is_installed=True,
                    external_connected=False,
                    is_charging=False,
                    fully_charged=False,
                    level_percent=64.0,
                    voltage_mv=voltage_mv,
                    current_ma=current_ma,
                    net_power_w=-load_mw / 1000,
                    device_name="bq40z651",
                    cycle_count=168,
                    design_cycle_count=1000,
                    estimated_minutes=312,
                    is_estimate_to_full=False,
                    raw_current_capacity_mah=4734,
                    temperature_c=29.5 + w2,
                    cell_voltages_mv=demo_cells(voltage_mv),
                    raw_max_capacity_mah=7397,
                    design_capacity_mah=8579,
                ),
                charger=None,
                telemetry=PowerTelemetry(
                    system_power_in_mw=0,
                    system_voltage_in_mv=0,
                    system_current_in_ma=0,
                    system_load_mw=load_mw,
                    battery_power_mw=-load_mw,
                    usb_outputs=outputs,
                ),
            )

        if scenario == DemoScenario.FULLY_CHARGED:
            load_mw = round(22400 + w1 * 2200)
            return PowerSnapshot(
                sample_time=now,
                mac_model="Mac16,7",
                chip_name="Apple M4 Pro",
                status=PowerStatus.FULLY_CHARGED,
                fans=fans,
                components=ComponentPower(6.2 + w1 * 1.4, 2.1 + w2, cpu_from_processes=True),
                battery=BatteryMetrics(
                    is_installed=True,
                    external_connected=True,
                    is_charging=False,
                    fully_charged=True,
                    level_percent=100.0,
                    voltage_mv=12960,
                    current_ma=0,
                    net_power_w=0.0,
                    device_name="bq40z651",
                    cycle_count=168,
                    design_cycle_count=1000,
                    estimated_minutes=None,
                    is_estimate_to_full=False,
                    raw_current_capacity_mah=7397,
                    temperature_c=32.1 + w1,
                    cell_voltages_mv=demo_cells(12960),
                    raw_max_capacity_mah=7397,
                    design_capacity_mah=8579,
                ),
                charger=ChargerMetrics(
                    reported_watts=90.0,
                    negotiated_voltage_mv=20000,
                    negotiated_current_ma=4500,
                    active_profile_index=3,
                    usb_pd_profiles=(
                        USBPDProfile(0, 5000, 3000, False),
                        USBPDProfile(1, 9000, 3000, False),
                        USBPDProfile(2, 15000, 3000, False),
                        USBPDProfile(3, 20000, 4500, True),
                    ),
                ),
                telemetry=PowerTelemetry(
                    system_power_in_mw=load_mw,
                    system_voltage_in_mv=19910,
                    system_current_in_ma=round(load_mw / 19.91),
                    system_load_mw=load_mw,
                    battery_power_mw=0,
                    adapter_efficiency=0.90,
                ),
            )

        mini = scenario == DemoScenario.MAC_MINI
        watts = 12.5 + 4.7 * w1 + 2.8 * w2 + 8.0 * max(0.0, math.sin(step * 0.42)) ** 4
        if not mini:
            watts = 72.0 + 6.4 * w1 + 2.9 * w2
        sensors = {"PSTR": watts, "PD0R": watts, "VD0R": 12.1 + 0.02 * w1}
        return PowerSnapshot(
            sample_time=now,
            mac_model="Mac16,10" if mini else "Macmini6,2",
            chip_name="Apple M4" if mini else "Intel Core i7-8700B",
            status=PowerStatus.NO_BATTERY,
            battery=None,
            charger=None,
            telemetry=PowerTelemetry().with_desktop_sensors(sensors),
            fans=(FanSpeed(1, round(1650 + 180 * w1), 1000, 5000, 1650),),
        )

    @classmethod
    def make_demo_history(
        cls,
        scenario: DemoScenario,
        count: int = 60,
        interval_sec: float = 2.0,
    ) -> list[TelemetrySample]:
        now = datetime.datetime.now().astimezone()
        samples: list[TelemetrySample] = []
        for idx in range(count):
            ts = now - datetime.timedelta(seconds=(count - idx) * interval_sec)
            snap = cls.make_snapshot(scenario, step=idx, timestamp=ts)
            samples.append(TelemetrySample.from_snapshot(snap))
        return samples

    @staticmethod
    def make_demo_consumers(step: int = 0) -> list[PowerConsumer]:
        w = math.sin(step * 0.25)
        return [
            PowerConsumer("Display / GPU", 34.2 + w * 4.5, 31.8, kind="display"),
            PowerConsumer("Google Chrome", 28.6 - w * 3.8, 27.4, kind="app"),
            PowerConsumer("VS Code", 14.8 + w * 2.2, 14.1, kind="app"),
            PowerConsumer("Zoom", 8.4 + w * 1.1, 8.1, kind="app"),
            PowerConsumer("Ghostty", 5.2, 5.0, kind="app"),
            PowerConsumer("WhatsApp", 3.9, 3.8, kind="app"),
            PowerConsumer("Finder", 2.4, 2.3, kind="app"),
        ]


# Friendly grouping rules for common macOS multi-process apps & system subsystems
_APP_ALIAS_PREFIXES: tuple[tuple[str, str, str], ...] = (
    ("WindowServer", "Display / GPU", "display"),
    ("Google Chrome", "Google Chrome", "app"),
    ("com.apple.WebKit", "Safari", "app"),
    ("Safari", "Safari", "app"),
    ("Code Helper", "VS Code", "app"),
    ("Cursor Helper", "Cursor", "app"),
    ("ZoomCefHelper", "Zoom", "app"),
    ("zoom.us", "Zoom", "app"),
    ("Slack Helper", "Slack", "app"),
    ("Discord Helper", "Discord", "app"),
    ("Arc Helper", "Arc", "app"),
    ("Brave Browser", "Brave", "app"),
    ("Microsoft Edge", "Edge", "app"),
    ("Firefox", "Firefox", "app"),
    ("plugin-container", "Firefox", "app"),
    ("Notion Helper", "Notion", "app"),
    ("Figma Helper", "Figma", "app"),
    ("Spotify Helper", "Spotify", "app"),
    ("WeChat", "WeChat", "app"),
    ("coreaudiod", "Audio (coreaudiod)", "hardware"),
    ("bluetoothd", "Bluetooth", "hardware"),
    ("airportd", "Wi-Fi", "hardware"),
)


def normalize_consumer_name(raw_cmd: str) -> tuple[str, str]:
    cmd = raw_cmd.strip()
    for prefix, display_name, kind in _APP_ALIAS_PREFIXES:
        if cmd.startswith(prefix):
            return display_name, kind
    # Strip Electron/Chromium helper suffixes (including truncated ` Helper (` from 16-char `top`)
    for marker in (" Helper", " CefHelper", " He"):
        pos = cmd.find(marker)
        if pos > 1:
            cmd = cmd[:pos].strip()
            break
    if cmd.endswith("("):
        cmd = cmd[:-1].strip()
    return cmd, "app"


def parse_macos_top_power(stdout: str, limit: int = 12) -> list[PowerConsumer]:
    """Parses the final sample block from `top -l 2 -s 1 -n 35 -o power -stats pid,command,cpu,power`."""
    lines = stdout.splitlines()
    last_header_idx = -1
    for idx, line in enumerate(lines):
        if line.lstrip().startswith("PID") and "COMMAND" in line and "POWER" in line:
            last_header_idx = idx
    if last_header_idx == -1:
        return []

    aggregated: dict[str, list[Any]] = {}
    for line in lines[last_header_idx + 1 :]:
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.rsplit(None, 2)
        if len(parts) != 3:
            continue
        left, cpu_str, power_str = parts
        pid_cmd = left.split(None, 1)
        if len(pid_cmd) != 2:
            continue
        raw_cmd = _clean_str(pid_cmd[1])
        if not raw_cmd or raw_cmd == "top":
            continue
        try:
            cpu_val = float(cpu_str)
            power_val = float(power_str)
        except ValueError:
            continue
        if not (math.isfinite(cpu_val) and math.isfinite(power_val)) or cpu_val < 0 or power_val < 0:
            continue
        if power_val <= 0.05 and cpu_val <= 0.2:
            continue

        name, kind = normalize_consumer_name(raw_cmd)
        if name in aggregated:
            aggregated[name][0] += power_val
            aggregated[name][1] += cpu_val
        else:
            aggregated[name] = [power_val, cpu_val, kind]

    result = [
        PowerConsumer(name=name, energy_impact=vals[0], cpu_percent=vals[1], kind=vals[2])
        for name, vals in aggregated.items()
    ]
    result.sort(key=lambda item: (item.energy_impact, item.cpu_percent), reverse=True)
    return result[:limit]


class TopConsumersMonitor:
    """Non-blocking background sampler for macOS top power consumers (zero sudo required)."""

    def __init__(self, refresh_sec: float = 3.0) -> None:
        self.refresh_sec = max(2.0, refresh_sec)
        self._condition = threading.Condition()
        self._consumers: Optional[list[PowerConsumer]] = None
        self._paused = False
        self._stopped = False
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run_loop, name="top-consumers", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._condition:
            self._stopped = True
            self._condition.notify_all()

    def set_paused(self, paused: bool) -> None:
        with self._condition:
            self._paused = paused
            self._condition.notify_all()

    def latest(self) -> Optional[list[PowerConsumer]]:
        """None until the first attempt finishes, then a possibly empty sample."""
        with self._condition:
            return None if self._consumers is None else list(self._consumers)

    def sample_once(self) -> list[PowerConsumer]:
        limit = 35
        try:
            res = subprocess.run(
                ["/usr/bin/top", "-l", "2", "-s", "1", "-n", str(limit), "-o", "power", "-stats", "pid,command,cpu,power"],
                check=True,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=6,
            )
            # Keep the whole top sample. The ranking can show more rows in
            # tall terminals without changing estimates when it is resized.
            parsed = parse_macos_top_power(res.stdout, limit=limit)
        except (OSError, subprocess.SubprocessError):
            parsed = []
        with self._condition:
            self._consumers = parsed
        return parsed

    def _run_loop(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._stopped or not self._paused)
                if self._stopped:
                    return
            self.sample_once()
            with self._condition:
                self._condition.wait_for(lambda: self._stopped or self._paused, timeout=self.refresh_sec)
