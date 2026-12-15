"""Interactive macOS TUI application loop & CLI entry point for pwtop."""

from __future__ import annotations

import argparse
import math
import os
import platform
import select
import shutil
import signal
import subprocess
import sys
import termios
import time
import tty
from typing import Optional

from . import __version__
from .i18n import Strings, detect_default_lang
from .telemetry import (
    DemoScenario,
    DemoTelemetryProvider,
    PowerConsumer,
    PowerSnapshot,
    PowerStatus,
    SystemTelemetryProvider,
    TelemetrySample,
    TopConsumersMonitor,
    render_plain_text_report,
)
from .themes import THEMES, Theme, theme_by_name
from .widgets import DashboardState, render_dashboard

_CHART_MODES = ("all", "input", "load", "battery")
_DEMO_SCENARIOS = tuple(DemoScenario)


def _positive_interval(value: str) -> float:
    sec = float(value)
    if not math.isfinite(sec) or sec < 0.5:
        raise argparse.ArgumentTypeError("Refresh interval must be a finite number >= 0.5 seconds")
    return sec


def _parse_size(value: str) -> tuple[int, int]:
    parts = value.lower().split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("Size must be formatted as WIDTHxHEIGHT, e.g. 110x34")
    w, h = int(parts[0]), int(parts[1])
    if w < 40 or h < 16:
        raise argparse.ArgumentTypeError("Minimum size is 40x16")
    return w, h


def _copy_to_clipboard(text: str) -> bool:
    try:
        subprocess.run(["/usr/bin/pbcopy"], input=text.encode("utf-8"), check=True, timeout=3)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


class PwtopApp:
    def __init__(
        self,
        provider: SystemTelemetryProvider | DemoTelemetryProvider,
        interval_sec: float = 2.0,
        theme: Theme = THEMES[0],
        lang: str = "en",
        is_demo: bool = False,
        preload_demo_history: bool = False,
    ) -> None:
        self.provider = provider
        self.interval_sec = interval_sec
        self.theme_index = THEMES.index(theme) if theme in THEMES else 0
        self.lang = lang
        self.is_demo = is_demo
        self.paused = False
        self.chart_mode_index = 0
        self.right_panel_mode = "top"  # "top" | "battery_wave"
        self.anim_frame = 0
        self.show_help = False
        self.error_message: Optional[str] = None
        self.toast_message: Optional[str] = None
        self.toast_until: float = 0.0
        self.snapshot: Optional[PowerSnapshot] = None
        self.history: list[TelemetrySample] = []
        self.top_consumers: list[PowerConsumer] = []
        self.max_history = 180
        self._resized = False
        self._running = True
        self._top_monitor: Optional[TopConsumersMonitor] = None if is_demo else TopConsumersMonitor(refresh_sec=3.0)

        if preload_demo_history and isinstance(provider, DemoTelemetryProvider):
            self.history = DemoTelemetryProvider.make_demo_history(
                provider.scenario, count=58, interval_sec=interval_sec
            )
            self.top_consumers = DemoTelemetryProvider.make_demo_consumers(step=0)

    @property
    def theme(self) -> Theme:
        return THEMES[self.theme_index]

    @property
    def strings(self) -> Strings:
        return Strings(self.lang)

    def set_toast(self, message: str, duration: float = 2.0) -> None:
        self.toast_message = message
        self.toast_until = time.monotonic() + duration

    @property
    def is_desktop(self) -> bool:
        return self.snapshot is not None and self.snapshot.status == PowerStatus.NO_BATTERY

    def poll_once(self, *, wait_for_consumers: bool = False) -> None:
        try:
            snap = self.provider.read_snapshot()
            if self.snapshot and self.is_desktop != (snap.status == PowerStatus.NO_BATTERY):
                if not self.is_demo:
                    self.history.clear()
                self.chart_mode_index = 0
                self.right_panel_mode = "top"
            self.snapshot = snap
            self.error_message = None
            if not snap.is_waiting_smc and (not self.is_desktop or snap.effective_system_load_w is not None):
                self.history.append(TelemetrySample.from_snapshot(snap))
                if len(self.history) > self.max_history:
                    del self.history[: len(self.history) - self.max_history]
            if self.is_demo and isinstance(self.provider, DemoTelemetryProvider):
                self.top_consumers = DemoTelemetryProvider.make_demo_consumers(step=self.provider.step)
            elif self._top_monitor is not None:
                # Snapshot output has no background thread to populate the desktop ranking.
                if wait_for_consumers and self.is_desktop:
                    self.top_consumers = self._top_monitor.sample_once()
                else:
                    self.top_consumers = self._top_monitor.latest()
        except Exception as exc:  # noqa: BLE001
            self.error_message = str(exc)

    def build_state(self) -> DashboardState:
        now = time.monotonic()
        toast = self.toast_message if now < self.toast_until else None
        consumers = self.top_consumers
        if not consumers and self._top_monitor is not None:
            consumers = self._top_monitor.latest()
        return DashboardState(
            snapshot=self.snapshot,
            history=self.history,
            consumers=consumers,
            theme=self.theme,
            strings=self.strings,
            interval_sec=self.interval_sec,
            paused=self.paused,
            is_demo=self.is_demo,
            chart_mode=_CHART_MODES[self.chart_mode_index],
            right_panel_mode=self.right_panel_mode,
            anim_frame=self.anim_frame,
            show_help=self.show_help,
            error_message=self.error_message,
            toast_message=toast,
        )

    def handle_key(self, ch: str) -> None:
        if self.show_help:
            self.show_help = False
            return

        if ch in ("q", "Q", "\x03"):  # q or Ctrl-C
            self._running = False
        elif ch in ("r", "R"):
            self.poll_once()
            self.set_toast(self.strings.refreshed_toast, 1.2)
        elif ch in (" ", "p", "P"):
            self.paused = not self.paused
        elif ch == "1":
            self.interval_sec = 1.0
            self.paused = False
        elif ch == "2":
            self.interval_sec = 2.0
            self.paused = False
        elif ch == "5":
            self.interval_sec = 5.0
            self.paused = False
        elif ch in ("+", "="):
            self.interval_sec = min(30.0, round(self.interval_sec + 1.0, 1))
        elif ch in ("-", "_"):
            self.interval_sec = max(1.0, round(self.interval_sec - 1.0, 1))
        elif ch in ("g", "G"):
            modes = _CHART_MODES[:-1] if self.is_desktop else _CHART_MODES
            self.chart_mode_index = (self.chart_mode_index + 1) % len(modes)
        elif ch in ("v", "V") and not self.is_desktop:
            self.right_panel_mode = "battery_wave" if self.right_panel_mode == "top" else "top"
        elif ch in ("t", "T"):
            self.theme_index = (self.theme_index + 1) % len(THEMES)
        elif ch in ("l", "L"):
            self.lang = "en" if self.lang == "zh" else "zh"
        elif ch in ("c", "C"):
            if self.snapshot is not None:
                report = render_plain_text_report(self.snapshot, self.build_state().consumers)
                if _copy_to_clipboard(report):
                    self.set_toast(self.strings.copied_toast, 2.2)
                else:
                    self.set_toast(self.strings.copy_failed_toast, 2.2)
        elif ch in ("d", "D") and self.is_demo and isinstance(self.provider, DemoTelemetryProvider):
            idx = (_DEMO_SCENARIOS.index(self.provider.scenario) + 1) % len(_DEMO_SCENARIOS)
            next_sc = _DEMO_SCENARIOS[idx]
            self.provider.set_scenario(next_sc, reset_step=58)
            self.history = DemoTelemetryProvider.make_demo_history(next_sc, count=58, interval_sec=self.interval_sec)
            self.poll_once()
        elif ch in ("?", "h", "H"):
            self.show_help = True

    def render_frame(self, width: int, height: int, truecolor: bool = True, full_screen: bool = True) -> str:
        canvas = render_dashboard(width, height, self.build_state())
        return canvas.render_ansi(truecolor=truecolor, full_screen=full_screen)

    def run_interactive(self, truecolor: bool = True) -> int:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            # Non-TTY fallback: render one frame
            self.poll_once(wait_for_consumers=True)
            cols, rows = shutil.get_terminal_size((108, 34))
            sys.stdout.write(self.render_frame(cols, rows, truecolor=truecolor, full_screen=False) + "\n")
            sys.stdout.flush()
            return 0

        stdin_fd = sys.stdin.fileno()
        old_termios = termios.tcgetattr(stdin_fd)

        def _on_winch(_signum, _frame) -> None:
            self._resized = True

        def _on_term(_signum, _frame) -> None:
            self._running = False

        prev_winch = signal.signal(signal.SIGWINCH, _on_winch)
        prev_term = signal.signal(signal.SIGTERM, _on_term)

        try:
            tty.setcbreak(stdin_fd)
            if self._top_monitor is not None:
                self._top_monitor.start()
            # Enter alternate screen, hide cursor, clear screen
            sys.stdout.write("\033[?1049h\033[?25l\033[2J")
            sys.stdout.flush()

            self.poll_once()
            last_poll = time.monotonic()
            last_anim = time.monotonic()
            dirty = True

            while self._running:
                now = time.monotonic()

                if not self.paused and (now - last_poll) >= self.interval_sec:
                    self.poll_once()
                    last_poll = now
                    dirty = True

                if (now - last_anim) >= 0.25:
                    if not self.paused:
                        self.anim_frame += 1
                    last_anim = now
                    dirty = True

                if self._resized:
                    self._resized = False
                    dirty = True

                if dirty:
                    cols, rows = shutil.get_terminal_size((108, 34))
                    frame = self.render_frame(cols, rows, truecolor=truecolor, full_screen=True)
                    sys.stdout.write(frame)
                    sys.stdout.flush()
                    dirty = False

                # Wait up to 80ms for instant keypress response
                ready, _, _ = select.select([stdin_fd], [], [], 0.08)
                if ready:
                    raw = os.read(stdin_fd, 16)
                    if not raw:
                        break
                    # Handle ESC sequences (ignore arrow keys cleanly, treat bare ESC as close help)
                    text = raw.decode("utf-8", errors="ignore")
                    if text == "\x1b":
                        if self.show_help:
                            self.show_help = False
                            dirty = True
                    elif text.startswith("\x1b"):
                        pass
                    else:
                        for ch in text:
                            self.handle_key(ch)
                        dirty = True

        except KeyboardInterrupt:
            pass
        finally:
            if self._top_monitor is not None:
                self._top_monitor.stop()
            termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_termios)
            signal.signal(signal.SIGWINCH, prev_winch)
            signal.signal(signal.SIGTERM, prev_term)
            sys.stdout.write("\033[0m\033[?25h\033[?1049l")
            sys.stdout.flush()

        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pwtop",
        description="Zero-dependency TrueColor macOS power, battery & USB PD charger TUI monitor.",
    )
    parser.add_argument(
        "-i",
        "--interval",
        type=_positive_interval,
        default=2.0,
        metavar="SECONDS",
        help="Telemetry refresh interval in seconds (default: 2.0, min: 0.5)",
    )
    parser.add_argument(
        "--theme",
        choices=("vivid", "light", "mono", "ansi"),
        default="vivid",
        help="Color theme (default: vivid, transparent terminal background)",
    )
    parser.add_argument(
        "--lang",
        choices=("en", "zh"),
        default="en",
        help="UI language (default: en, press 'l' in app to switch)",
    )
    parser.add_argument(
        "--demo",
        nargs="?",
        const=DemoScenario.FAST_CHARGING.value,
        choices=[scenario.value for scenario in _DEMO_SCENARIOS],
        help="Preview animated telemetry, e.g. --demo mac-mini (press 'd' to switch scenarios)",
    )
    parser.add_argument(
        "--scenario",
        choices=[scenario.value for scenario in _DEMO_SCENARIOS],
        help="Initial demo scenario when --demo is enabled (default: charging)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Render a single TUI frame to stdout and exit",
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        help="Print plain-text report and exit",
    )
    parser.add_argument(
        "--size",
        type=_parse_size,
        default=None,
        metavar="WxH",
        help="Override frame dimensions for --once (e.g. 112x34)",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color escapes",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.demo and platform.system() != "Darwin":
        parser.exit(1, "Error: Live telemetry only supports macOS (use --demo to preview on other OSes).\n")

    lang = args.lang or detect_default_lang()
    theme = theme_by_name(args.theme)
    truecolor = not args.no_color and ("NO_COLOR" not in os.environ) and (os.environ.get("TERM") != "dumb")

    if args.demo:
        scenario = DemoScenario(args.scenario or args.demo)
        provider: SystemTelemetryProvider | DemoTelemetryProvider = DemoTelemetryProvider(
            scenario=scenario, initial_step=58
        )
    else:
        provider = SystemTelemetryProvider()

    app = PwtopApp(
        provider=provider,
        interval_sec=args.interval,
        theme=theme,
        lang=lang,
        is_demo=bool(args.demo),
        preload_demo_history=bool(args.demo),
    )

    if args.plain:
        app.poll_once(wait_for_consumers=True)
        if app.error_message:
            print(f"Failed to read power information: {app.error_message}", file=sys.stderr)
            return 1
        assert app.snapshot is not None
        print(render_plain_text_report(app.snapshot, app.top_consumers))
        return 0

    if args.once:
        app.poll_once(wait_for_consumers=True)
        cols, rows = args.size or shutil.get_terminal_size((112, 34))
        sys.stdout.write(app.render_frame(cols, rows, truecolor=truecolor, full_screen=False) + "\n")
        sys.stdout.flush()
        return 0

    return app.run_interactive(truecolor=truecolor)


if __name__ == "__main__":
    sys.exit(main())
