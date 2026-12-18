"""Optional, read-only AppleSMC power, battery and fan sensors."""

from __future__ import annotations

import ctypes as ct
import math
import struct
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Iterator, Optional


_CELL_KEYS = ("BC1V", "BC2V", "BC3V", "BC4V")


@dataclass(frozen=True)
class FanSpeed:
    number: int
    rpm: int
    minimum: Optional[int] = None
    maximum: Optional[int] = None
    target: Optional[int] = None


class _SMCKeyData(ct.Structure):
    # AppleSMC user client ABI. Version and power-limit fields are unused for reads.
    _fields_ = [
        ("key", ct.c_uint32),
        ("version_and_limits", ct.c_uint8 * 24),
        ("size", ct.c_uint32),
        ("type", ct.c_uint32),
        ("attributes", ct.c_uint8),
        ("padding", ct.c_uint8 * 3),
        ("result", ct.c_uint8),
        ("status", ct.c_uint8),
        ("command", ct.c_uint8),
        ("data", ct.c_uint32),
        ("payload", ct.c_uint8 * 32),
    ]


def _decode_sensor(kind: bytes, data: bytes, *, allow_zero: bool = False) -> Optional[float]:
    if kind == b"flt " and len(data) == 4:
        value = struct.unpack("<f", data)[0]
    elif kind[:2] in (b"sp", b"fp") and len(data) == 2:
        # Fixed-point types encode integer/fraction bit counts as hex digits.
        try:
            integer_bits = int(kind[2:3], 16)
            fraction_bits = int(kind[3:4], 16)
        except ValueError:
            return None
        signed = kind.startswith(b"s")
        if integer_bits + fraction_bits + int(signed) != 16:
            return None
        value = int.from_bytes(data, "big", signed=signed) / (1 << fraction_bits)
    else:
        return None
    return value if math.isfinite(value) and (value > 0 or (allow_zero and value == 0)) else None


def _cell_mv(kind: bytes, raw: bytes) -> Optional[int]:
    if kind == b"ui16" and len(raw) == 2:
        # Apple Silicon reports little-endian ui16, older SMCs may use big-endian.
        for order in ("little", "big"):
            mv = int.from_bytes(raw, order)
            if 2000 <= mv <= 5000:
                return mv
    return None


def valid_cells(values: tuple[int, ...], pack_mv: Optional[int]) -> tuple[int, ...]:
    """Reject partial series strings, missing sensors and implausible voltages."""
    if len(values) < 2 or not all(2000 <= mv <= 5000 for mv in values):
        return ()
    if pack_mv and abs(sum(values) - pack_mv) > pack_mv * 0.05:
        return ()
    return values


def _read_key(
    io: ct.CDLL, connection: ct.c_uint32, key: str, sizes: tuple[int, ...],
) -> Optional[tuple[bytes, bytes]]:
    request = _SMCKeyData(key=int.from_bytes(key.encode("ascii"), "big"))

    def call(command: int) -> Optional[_SMCKeyData]:
        request.command = command
        reply = _SMCKeyData()
        length = ct.c_size_t(ct.sizeof(reply))
        result = io.IOConnectCallStructMethod(
            connection, 2, ct.byref(request), ct.sizeof(request), ct.byref(reply), ct.byref(length)
        )
        if result or reply.result or length.value != ct.sizeof(reply):
            return None
        return reply

    # Selector 2 accepts SMC commands. Read key info (9) before reading bytes (5).
    info = call(9)
    if info is None or info.size not in sizes or info.size > len(info.payload):
        return None
    request.size = info.size
    reply = call(5)
    if reply is None:
        return None
    return info.type.to_bytes(4, "big"), bytes(reply.payload[:info.size])


def _read_sensor(io: ct.CDLL, connection: ct.c_uint32, key: str) -> Optional[float]:
    data = _read_key(io, connection, key, (1,) if key == "FNum" else (2, 4))
    if data is None:
        return None
    kind, raw = data
    if key == "FNum":
        return raw[0] if kind == b"ui8 " else None
    if key in _CELL_KEYS:
        return _cell_mv(kind, raw)
    if key.startswith("F") and raw == b"\xff\xff":
        return None
    return _decode_sensor(kind, raw, allow_zero=key.startswith("F") and key.endswith(("Ac", "Mn", "Tg")))


@lru_cache(maxsize=1)
def _iokit() -> Optional[ct.CDLL]:
    """Resolve the native functions once, only on a live poll."""
    try:
        io = ct.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        io.IOServiceMatching.argtypes = [ct.c_char_p]
        io.IOServiceMatching.restype = ct.c_void_p
        io.IOServiceGetMatchingService.argtypes = [ct.c_uint32, ct.c_void_p]
        io.IOServiceGetMatchingService.restype = ct.c_uint32
        io.IOServiceOpen.argtypes = [ct.c_uint32, ct.c_uint32, ct.c_uint32, ct.POINTER(ct.c_uint32)]
        io.IOObjectRelease.argtypes = io.IOServiceClose.argtypes = [ct.c_uint32]
        io.IOConnectCallStructMethod.argtypes = [
            ct.c_uint32, ct.c_uint32, ct.c_void_p, ct.c_size_t, ct.c_void_p, ct.POINTER(ct.c_size_t)
        ]
        return io
    except (OSError, AttributeError):
        return None


def read_power_sensors() -> dict[str, float]:
    """Read system watts and DC input sensors when available. VMs often expose none."""
    return _read_sensors(("PSTR", "PDTR", "PD0R", "VD0R", "ID0R"))


@dataclass(frozen=True)
class USBChannel:
    index: int
    controller: Optional[bytes] = field(repr=False)
    present: Optional[bool]
    volts: Optional[float]
    amps: Optional[float]


def read_usb_channels() -> tuple[USBChannel, ...]:
    """Read the accessory output sensors. A channel index is not a port number."""
    channels = []
    with _connection() as smc:
        if smc is None:
            return ()

        def measurement(key: str, limit: float) -> Optional[float]:
            data = _read_key(*smc, key, (4,))
            if data is None or data[0] != b"flt ":
                return None
            value = _decode_sensor(*data, allow_zero=True)
            return value if value is not None and value <= limit else None

        for index in range(1, 9):
            prefix = f"D{index}"
            identity = _read_key(*smc, prefix + "UI", (16,))
            controller = identity[1] if identity and any(identity[1]) else None
            flag = _read_key(*smc, prefix + "PR", (1,))
            present = bool(flag[1][0]) if flag and flag[0] == b"ui8 " and flag[1][0] != 255 else None
            volts = measurement(prefix + "JV", 50)
            amps = measurement(prefix + "JI", 5)
            if controller or present is not None or volts is not None or amps is not None:
                channels.append(USBChannel(index, controller, present, volts, amps))
    return tuple(channels)


def read_battery_sensors(pack_mv: Optional[int]) -> tuple[Optional[float], tuple[int, ...]]:
    """Return pack temperature and series cell voltages when the SMC provides them."""
    values = _read_sensors(("TB0T", *_CELL_KEYS))
    temp = values.get("TB0T")
    cells = []
    for key in _CELL_KEYS:
        if key not in values:
            break
        cells.append(int(values[key]))
    return temp if temp is not None and temp < 100 else None, valid_cells(tuple(cells), pack_mv)


@contextmanager
def _connection() -> Iterator[Optional[tuple[ct.CDLL, ct.c_uint32]]]:
    io = _iokit()
    if io is None:
        yield None
        return
    try:
        task = ct.c_uint32.in_dll(ct.CDLL(None), "mach_task_self_")
    except (OSError, ValueError):
        yield None
        return

    service = io.IOServiceGetMatchingService(0, io.IOServiceMatching(b"AppleSMC"))
    if not service:
        yield None
        return
    connection = ct.c_uint32()
    try:
        result = io.IOServiceOpen(service, task, 0, ct.byref(connection))
    finally:
        io.IOObjectRelease(service)
    if result:
        yield None
        return
    try:
        yield io, connection
    finally:
        io.IOServiceClose(connection)


def _read_sensors(keys: tuple[str, ...]) -> dict[str, float]:
    with _connection() as smc:
        if smc is None:
            return {}
        sensors = {}
        for key in keys:
            value = _read_sensor(*smc, key)
            if value is not None:
                sensors[key] = value
        return sensors


def read_fans() -> tuple[FanSpeed, ...]:
    """Read actual RPM and optional limits, preserving the SMC fan indices."""
    with _connection() as smc:
        if smc is None:
            return ()
        count = _read_sensor(*smc, "FNum")
        # Older controllers can expose tachometers without a fan count.
        slots = int(count) if count is not None and 0 <= count <= 10 else 2
        def rpm(index: int, suffix: str) -> Optional[int]:
            value = _read_sensor(*smc, f"F{index}{suffix}")
            return round(value) if value is not None and 0 <= value < 65535 else None

        fans = []
        for index in range(slots):
            actual = rpm(index, "Ac")
            if actual is not None:
                fans.append(FanSpeed(index + 1, actual, rpm(index, "Mn"), rpm(index, "Mx"), rpm(index, "Tg")))
        return tuple(fans)
