"""Optional per-component energy counters. All samples use the current user's access."""

from __future__ import annotations

import ctypes as ct
import time
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class ComponentPower:
    cpu_w: Optional[float] = None
    gpu_w: Optional[float] = None
    cpu_from_processes: bool = False


_NJ_PER_UNIT = {b"nJ": 1, b"uJ": 1000, "µJ".encode(): 1000, b"mJ": 1_000_000, b"J": 1_000_000_000}
_CHANNELS = (b"CPU Energy", b"GPU Energy", b"GPU")


class _EnergyModel:
    """Keep one IOReport subscription, copying only the cumulative counters we use."""

    def __init__(self) -> None:
        self.cf = cf = ct.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self.io = io = ct.CDLL("/usr/lib/libIOReport.dylib")
        ptr, size, u64 = ct.c_void_p, ct.c_long, ct.c_uint64
        cf.CFRelease.argtypes = [ptr]
        cf.CFRelease.restype = None
        cf.CFStringCreateWithCString.argtypes = [ptr, ct.c_char_p, ct.c_uint32]
        cf.CFStringCreateWithCString.restype = ptr
        cf.CFStringGetCString.argtypes = [ptr, ct.c_char_p, size, ct.c_uint32]
        cf.CFStringGetCString.restype = ct.c_bool
        cf.CFDictionaryGetValue.argtypes = [ptr, ptr]
        cf.CFDictionaryGetValue.restype = ptr
        cf.CFArrayGetCount.argtypes = [ptr]
        cf.CFArrayGetCount.restype = size
        cf.CFArrayGetValueAtIndex.argtypes = [ptr, size]
        cf.CFArrayGetValueAtIndex.restype = ptr
        io.IOReportCopyChannelsInGroup.argtypes = [ptr, ptr, u64, u64, u64]
        io.IOReportCopyChannelsInGroup.restype = ptr
        io.IOReportCreateSubscription.argtypes = [ptr, ptr, ct.POINTER(ptr), u64, ptr]
        io.IOReportCreateSubscription.restype = ptr
        io.IOReportCreateSamples.argtypes = [ptr, ptr, ptr]
        io.IOReportCreateSamples.restype = ptr
        for func in (io.IOReportChannelGetChannelName, io.IOReportChannelGetUnitLabel):
            func.argtypes = [ptr]
            func.restype = ptr
        io.IOReportSimpleGetIntegerValue.argtypes = [ptr, ct.c_int]
        io.IOReportSimpleGetIntegerValue.restype = ct.c_int64

        self.key = cf.CFStringCreateWithCString(None, b"IOReportChannels", 0x08000100)
        group = cf.CFStringCreateWithCString(None, b"Energy Model", 0x08000100)
        try:
            self.channels = io.IOReportCopyChannelsInGroup(group, None, 0, 0, 0)
        finally:
            cf.CFRelease(group)
        if not self.channels or not self.key:
            raise OSError("Energy Model unavailable")
        self.subscribed = ptr()
        self.subscription = io.IOReportCreateSubscription(None, self.channels, ct.byref(self.subscribed), 0, None)
        if not self.subscription:
            raise OSError("IOReport subscription unavailable")

    def __del__(self) -> None:
        for name in ("subscription", "subscribed", "channels", "key"):
            ref = getattr(self, name, None)
            if ref:
                self.cf.CFRelease(ref)

    def read(self) -> dict[bytes, int]:
        cf, io = self.cf, self.io
        frame = io.IOReportCreateSamples(self.subscription, self.channels, None)
        if not frame:
            return {}
        counters: dict[bytes, int] = {}
        buf = ct.create_string_buffer(64)
        try:
            channels = cf.CFDictionaryGetValue(frame, self.key)
            if not channels:
                return {}
            for index in range(cf.CFArrayGetCount(channels)):
                channel = cf.CFArrayGetValueAtIndex(channels, index)
                name = io.IOReportChannelGetChannelName(channel)
                if not name or not cf.CFStringGetCString(name, buf, len(buf), 0x08000100):
                    continue
                key = buf.value
                if key not in _CHANNELS:
                    continue
                unit = io.IOReportChannelGetUnitLabel(channel)
                if not unit or not cf.CFStringGetCString(unit, buf, len(buf), 0x08000100):
                    continue
                scale = _NJ_PER_UNIT.get(buf.value)
                value = io.IOReportSimpleGetIntegerValue(channel, 0)
                if scale and value >= 0:
                    counters[key] = value * scale
        finally:
            cf.CFRelease(frame)
        return counters


def _process_energy() -> dict[tuple[int, int], int]:
    """Read ri_energy_nj for visible processes, matching PID and start time across samples."""
    try:
        lib = ct.CDLL("/usr/lib/libproc.dylib")
        lib.proc_listallpids.argtypes = [ct.c_void_p, ct.c_int]
        lib.proc_pid_rusage.argtypes = [ct.c_int, ct.c_int, ct.c_void_p]
    except (OSError, AttributeError):
        return {}
    count = lib.proc_listallpids(None, 0)
    if count <= 0:
        return {}
    pids = (ct.c_int * (count + 32))()
    count = lib.proc_listallpids(pids, ct.sizeof(pids))
    # sys/resource.h rusage_info_v6 starts with a 16-byte UUID, followed by uint64_t
    # counters. Slots 10 and 42 are ri_proc_start_abstime and ri_energy_nj.
    usage = (ct.c_uint64 * 64)()
    result = {}
    for pid in pids[:max(0, count)]:
        if lib.proc_pid_rusage(pid, 6, ct.byref(usage)) == 0 and usage[42]:
            result[pid, usage[10]] = usage[42]
    return result


@dataclass
class _Sample:
    time_ns: int
    channels: dict[bytes, int]
    processes: dict[tuple[int, int], int]


def _power_between(before: _Sample, after: _Sample) -> ComponentPower:
    elapsed = after.time_ns - before.time_ns
    if elapsed <= 0:
        return ComponentPower()

    def watts(key: bytes) -> Optional[float]:
        if key not in before.channels or key not in after.channels:
            return None
        delta = after.channels[key] - before.channels[key]
        # A channel may be present but frozen. Never interpret a reset as usage.
        return delta / elapsed if delta > 0 else None

    cpu = watts(b"CPU Energy")
    gpu = watts(b"GPU Energy") or watts(b"GPU")
    if cpu is None:
        delta = sum(
            value - before.processes[key] for key, value in after.processes.items()
            if key in before.processes and value > before.processes[key]
        )
        if delta:
            return ComponentPower(delta / elapsed, gpu, cpu_from_processes=True)
    return ComponentPower(cpu, gpu)


class ComponentSampler:
    """Use the dashboard's polling interval after a short initial sample for one-shot reports."""

    def __init__(self) -> None:
        try:
            self.model: Optional[_EnergyModel] = _EnergyModel()
        except (AttributeError, OSError):
            self.model = None
        self.previous: Optional[_Sample] = None
        self.use_processes = True

    def _sample(self) -> _Sample:
        channels = self.model.read() if self.model else {}
        timestamp = time.monotonic_ns()
        return _Sample(timestamp, channels, _process_energy() if self.use_processes else {})

    def read(self) -> ComponentPower:
        if self.previous is None:
            self.previous = self._sample()
            if not self.previous.channels and not self.previous.processes:
                return ComponentPower()
            time.sleep(0.2)
        current = self._sample()
        power = _power_between(self.previous, current)
        self.use_processes = power.cpu_w is None or power.cpu_from_processes
        self.previous = current
        return power
