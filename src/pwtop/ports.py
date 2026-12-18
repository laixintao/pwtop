"""Mac-side charging ports and USB accessory power from IORegistry and AppleSMC."""

from __future__ import annotations

import plistlib
import subprocess
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Optional
from uuid import UUID
from xml.parsers.expat import ExpatError

from .smc import read_usb_channels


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
    return _parse_ports(_ioreg("-c", "IOPort", "-l", "-d", "3"))


def _usb_product_names() -> dict[str, str]:
    """Match direct USB devices by their controller path, not the USB bus index."""
    names: dict[str, set[str]] = {}
    # The USB 2 and USB 3 buses may both refer to one Type-C connector.
    # Stop at the immediate child: a hub's watts do not belong to one of its devices.
    for bus in _ioreg("-k", "UsbIOPort", "-l", "-d", "2"):
        path = bus.get("UsbIOPort")
        if not isinstance(path, str):
            continue
        port = path.rsplit("/", 1)[-1]
        for device in _nodes(bus.get("IORegistryEntryChildren")):
            name = _device_name(device.get("USB Product Name"))
            if name and device.get("bDeviceClass") != 0x11:  # USB Billboard
                names.setdefault(port, set()).add(name)
    return {port: next(iter(products)) for port, products in names.items() if len(products) == 1}


def _parse_ports(
    nodes: list[dict[str, Any]], usb_names: Optional[dict[str, str]] = None,
) -> tuple[PowerPort, ...]:
    ports = []
    for node in nodes:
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
        description = node.get("PortDescription")
        if not device and usb_names and isinstance(description, str):
            device = usb_names.get(description, "")
        # Some controllers retain SOPMfgString after unplugging.
        if node.get("ConnectionActive") is not False:
            device = device or _device_name(node.get("SOPMfgString"))
        location = _locations().get(number, "") if kind == "USB-C" else ""
        ports.append(PowerPort(number, kind, location, device, node.get("ConnectionActive"), is_input))
    return tuple(ports)


def _controller_ports() -> dict[bytes, PowerPort]:
    # DnUI matches the controller UUID, not the UUID of a PD option below it.
    # Keep the ID local to this join. Never infer a port from the D number.
    controllers = _ioreg("-c", "AppleHPMDevice", "-l", "-d", "4")
    if not controllers:
        return {}
    names = _usb_product_names()
    pairs = []
    for node in controllers:
        raw = node.get("UUID")
        if not isinstance(raw, str):
            continue
        try:
            controller = UUID(raw).bytes
        except ValueError:
            continue
        ports = _parse_ports(_nodes(node.get("IORegistryEntryChildren")), names)
        if any(controller) and len(ports) == 1:
            pairs.append((controller, ports[0]))
    identities = Counter(key for key, _ in pairs)
    numbers = Counter((port.kind, port.number) for _, port in pairs)
    return {key: port for key, port in pairs
            if identities[key] == 1 and numbers[port.kind, port.number] == 1}


def read_desktop_usb_outputs(existing: tuple[USBOutput, ...] = ()) -> tuple[USBOutput, ...]:
    """Fill missing desktop readings without counting a port twice."""
    # A measurement with no port number could already include any of the channels.
    if any(output.port.number is None for output in existing):
        return existing
    channels = read_usb_channels()
    counts = Counter(c.controller for c in channels)
    active = {
        c.controller: c for c in channels
        if c.controller is not None and counts[c.controller] == 1 and (c.present or (c.volts and c.amps))
    }
    if not active:
        return existing
    ports = _controller_ports()
    outputs = {output.port.number: output for output in existing}
    for controller, channel in active.items():
        port = ports.get(controller)
        if not port or port.kind != "USB-C" or port.connected is not True or port.is_input:
            continue
        known = outputs.get(port.number)
        if known is not None and known.power_mw is not None:
            continue
        volts, amps = channel.volts, channel.amps
        if volts and amps is not None and volts * amps <= 240:
            outputs[port.number] = USBOutput(
                port, round(volts * amps * 1000), round(volts * 1000), round(amps * 1000),
            )
        elif channel.present and known is None:
            outputs[port.number] = USBOutput(port)
    return tuple(outputs.values())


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
