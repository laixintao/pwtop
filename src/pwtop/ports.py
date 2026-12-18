"""Mac-side charging ports and USB accessory power from IORegistry."""

from __future__ import annotations

import plistlib
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Optional
from xml.parsers.expat import ExpatError


@dataclass(frozen=True)
class PowerPort:
    number: Optional[int]
    kind: str = "USB-C"
    location: str = ""
    device: str = ""
    connected: Optional[bool] = None
    is_input: bool = False

    @property
    def label(self) -> str:
        if self.kind == "USB-C" and self.number is not None:
            return f"USB-C {self.number}"
        return self.kind


@dataclass(frozen=True)
class USBOutput:
    port: PowerPort
    power_mw: Optional[int] = None
    voltage_mv: Optional[int] = None
    current_ma: Optional[int] = None

    @property
    def power_w(self) -> Optional[float]:
        return None if self.power_mw is None else self.power_mw / 1000


def _nodes(value: Any) -> list[dict[str, Any]]:
    return [n for n in value if isinstance(n, dict)] if isinstance(value, list) else []


def _ioreg(*args: str) -> list[dict[str, Any]]:
    # This supplemental query must not prevent the main battery poll.
    try:
        result = subprocess.run(
            ["/usr/sbin/ioreg", "-a", "-r", *args], check=True, capture_output=True, timeout=2,
        )
        return _nodes(plistlib.loads(result.stdout)) if result.stdout else []
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ExpatError, ValueError):
        return []


@lru_cache(maxsize=1)
def _locations() -> dict[int, str]:
    # Chassis positions are static, but the numbering varies between Macs.
    locations = {}
    for node in _ioreg("-k", "port-location", "-d", "1"):
        number, location = node.get("port-number"), node.get("port-location")
        if isinstance(number, bytes) and isinstance(location, bytes):
            position = location.rstrip(b"\0").decode("ascii", "ignore")
            if position.isprintable():
                locations[int.from_bytes(number, "little")] = position
    return locations


def _device_name(value: Any) -> str:
    # Product strings originate on an external device and go to the terminal.
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ch.isprintable()).strip()[:80]


def read_ports() -> tuple[PowerPort, ...]:
    ports = []
    for node in _ioreg("-c", "IOPort", "-l", "-d", "3"):
        kind, number = node.get("PortTypeDescription"), node.get("PortNumber")
        if kind not in ("USB-C", "MagSafe 3", "MagSafe") or type(number) is not int or number <= 0:
            continue
        children = _nodes(node.get("IORegistryEntryChildren"))
        # A monitor can be a USB data device AND the selected power source.
        # Even the winning port's "Power In" node can report Active = false.
        is_input = any(
            source.get("WinningPowerSourceOption")
            for child in children if child.get("FeatureTypeDescription") == "Power In"
            for source in _nodes(child.get("IORegistryEntryChildren"))
        )
        device = ""
        for child in children:
            if child.get("Active") is True:
                device = _device_name(child.get("ProductName")) or _device_name(child.get("Product"))
                if device:
                    break
        device = device or _device_name(node.get("SOPMfgString"))
        location = _locations().get(number, "") if kind == "USB-C" else ""
        ports.append(PowerPort(number, kind, location, device, node.get("ConnectionActive"), is_input))
    return tuple(ports)


def _reading(value: Any, maximum: int) -> Optional[int]:
    return value if type(value) is int and 0 <= value <= maximum else None


def usb_outputs(battery: dict[str, Any], ports: tuple[PowerPort, ...]) -> tuple[USBOutput, ...]:
    by_number = {p.number: p for p in ports if p.kind == "USB-C"}
    outputs = []
    for detail in _nodes(battery.get("PowerOutDetails")):
        number = _reading(detail.get("PortIndex", detail.get("PortNumber")), 255) or None
        port = by_number.get(number, PowerPort(number))
        # Battery telemetry can lag a disconnect or power-role swap.
        if port.connected is False or port.is_input:
            continue
        # Unlike AdapterDetails.Watts, PowerOutDetails.Watts is in mW.
        mw = _reading(detail.get("Watts"), 240_000)
        if mw is None:
            mw = _reading(detail.get("FilteredPower"), 240_000)
        if mw is not None:
            outputs.append(USBOutput(
                port, mw, _reading(detail.get("AdapterVoltage"), 50_000), _reading(detail.get("Current"), 5_000),
            ))

    # The power role can arrive before the first watt sample. Never attach
    # an unnumbered measurement to a device based on its array position.
    roles = battery.get("FedDetails")
    if isinstance(roles, list) and all(o.port.number is not None for o in outputs):
        for number, role in enumerate(roles, 1):
            connected_port = by_number.get(number)
            if (connected_port and connected_port.connected is True and not connected_port.is_input
                    and isinstance(role, dict) and role.get("FedPortPowerRole") == 1
                    and not any(o.port == connected_port for o in outputs)):
                outputs.append(USBOutput(connected_port))
    return tuple(outputs)
