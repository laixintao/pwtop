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
from .canvas import Canvas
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
from .widgets import DEFAULT_WINDOW_SEC, WINDOWS_SEC, DashboardState, render_dashboard

_CHART_MODES = ("all", "input", "load", "battery")
_DEMO_SCENARIOS = tuple(DemoScenario)
_ANIMATION_INTERVAL = 0.25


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
        show_top: bool = True,
    ) -> None:
        self.provider = provider
        self.interval_sec = interval_sec
        self.theme_index = THEMES.index(theme) if theme in THEMES else 0
        self.lang = lang
        self.is_demo = is_demo
        self.show_top = show_top
        self.paused = False
        self.chart_mode_index = 0
        self.window_sec: Optional[int] = None
        self._display_window_sec = DEFAULT_WINDOW_SEC
        self.replay_index: Optional[int] = None  # None follows the latest sample
        self._escape = ""
        self.right_panel_mode = "top"  # "top" | "battery_wave"
        self.anim_frame = 0
        self.show_help = False
        self.error_message: Optional[str] = None
        self.toast_message: Optional[str] = None
        self.toast_until: float = 0.0
        self.snapshot: Optional[PowerSnapshot] = None
        self.history: list[TelemetrySample] = []
        self.top_consumers: Optional[list[PowerConsumer]] = None
        # Keep the entire widest window even at the fastest polling rate (0.5s).
        self.max_history = 2 * WINDOWS_SEC[-1] + 1
        self._resized = False
        self._running = True
        self._top_monitor = TopConsumersMonitor() if show_top and not is_demo else None

        if preload_demo_history and isinstance(provider, DemoTelemetryProvider):
            self.history = DemoTelemetryProvider.make_demo_history(
                provider.scenario, count=58, interval_sec=interval_sec
            )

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

    def poll_once(self, *, wait_for_consumers: bool = False, frame_size: Optional[tuple[int, int]] = None) -> None:
        try:
            snap = self.provider.read_snapshot()
            if self.snapshot and self.is_desktop != (snap.status == PowerStatus.NO_BATTERY):
                if not self.is_demo:
                    self.history.clear()
                self.replay_index = None
                self.chart_mode_index = 0
                self.right_panel_mode = "top"
            self.snapshot = snap
            self.error_message = None
            if not snap.is_waiting_smc and (not self.is_desktop or snap.effective_system_load_w is not None):
                self.history.append(TelemetrySample.from_snapshot(snap))
                if len(self.history) > self.max_history:
                    dropped = len(self.history) - self.max_history
                    del self.history[:dropped]
                    if self.replay_index is not None:
                        self.replay_index = max(0, self.replay_index - dropped)
            if self.show_top and self.is_demo and isinstance(self.provider, DemoTelemetryProvider):
                self.top_consumers = DemoTelemetryProvider.make_demo_consumers(step=self.provider.step)
            elif self._top_monitor is not None:
                # Single shots have no background sampler. Only wait for top
                # when the report or dashboard will actually use its results.
                if wait_for_consumers and (frame_size is None or self.build_state().consumers_visible(*frame_size)):
                    self.top_consumers = self._top_monitor.sample_once()
                elif not self.paused:
                    self.top_consumers = self._top_monitor.latest()
        except Exception as exc:  # noqa: BLE001
            self.error_message = str(exc) or type(exc).__name__

    def build_state(self) -> DashboardState:
        now = time.monotonic()
        toast = self.toast_message if now < self.toast_until else None
        return DashboardState(
            snapshot=self.snapshot,
            history=self.history,
            consumers=self.top_consumers,
            show_top=self.show_top,
            theme=self.theme,
            strings=self.strings,
            interval_sec=self.interval_sec,
            paused=self.paused,
            is_demo=self.is_demo,
            chart_mode=_CHART_MODES[self.chart_mode_index],
            window_sec=self.window_sec,
            replay_index=self.replay_index,
            right_panel_mode=self.right_panel_mode,
            anim_frame=self.anim_frame,
            show_help=self.show_help,
            error_message=self.error_message,
            toast_message=toast,
        )

    def handle_input(self, text: str) -> None:
        """Decode terminal keys, including escape sequences split across reads."""
        for ch in text:
            if ch == "\x1b":
                self._escape = ch
                continue
            if self._escape == "\x1b" and ch not in "[O":
                self._escape = ""
            if self._escape:
                self._escape += ch
                # CSI and SS3 both end with a final byte after the prefix.
                if len(self._escape) == 2 or (ch < "@" and len(self._escape) < 16):
                    continue
                ch, self._escape = self._escape, ""
            self.handle_key(ch)

    def handle_key(self, ch: str) -> None:
        if self.show_help:
            self.show_help = False
            return

        if ch in ("q", "Q", "\x03"):  # q or Ctrl-C
            self._running = False
        elif ch in ("r", "R"):
            self.poll_once()
            if not self.error_message:
                self.set_toast(self.strings.refreshed_toast, 1.2)
        elif ch in (" ", "p", "P", "1", "2", "5"):
            if ch.isdigit():
                self.interval_sec = float(ch)
                self.paused = False
            else:
                self.paused = not self.paused
            if self._top_monitor is not None:
                self._top_monitor.set_paused(self.paused)
        elif ch in ("+", "=", "-", "_"):
            current = self.window_sec or self._display_window_sec
            index = WINDOWS_SEC.index(current) + (-1 if ch in ("+", "=") else 1)
            self.window_sec = WINDOWS_SEC[max(0, min(index, len(WINDOWS_SEC) - 1))]
        elif ch in ("\x1b[D", "\x1bOD", "\x1b[C", "\x1bOC") and self.history:
            latest = len(self.history) - 1
            index = latest if self.replay_index is None else self.replay_index
            index = max(0, index + (-1 if ch.endswith("D") else 1))
            self.replay_index = index if index < latest else None
        elif ch in ("0", "\x1b[F", "\x1bOF", "\x1b[4~"):
            self.replay_index = None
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
                report = render_plain_text_report(self.snapshot, self.top_consumers)
                if _copy_to_clipboard(report):
                    self.set_toast(self.strings.copied_toast, 2.2)
                else:
                    self.set_toast(self.strings.copy_failed_toast, 2.2)
        elif ch in ("d", "D") and self.is_demo and isinstance(self.provider, DemoTelemetryProvider):
            idx = (_DEMO_SCENARIOS.index(self.provider.scenario) + 1) % len(_DEMO_SCENARIOS)
            next_sc = _DEMO_SCENARIOS[idx]
            self.provider.set_scenario(next_sc, reset_step=0)
            self.replay_index = None
            self.history.clear()
            self.poll_once()
        elif ch in ("?", "h", "H"):
            self.show_help = True

    def _draw_dashboard(self, width: int, height: int) -> Canvas:
        state = self.build_state()
        self._display_window_sec = state.history_duration(width)
        return render_dashboard(width, height, state)

    def render_frame(self, width: int, height: int, truecolor: bool = True, full_screen: bool = True) -> str:
        return self._draw_dashboard(width, height).render_ansi(truecolor=truecolor, full_screen=full_screen)

    def run_once(self, *, size: Optional[tuple[int, int]] = None, truecolor: bool = True) -> int:
        """Print a dashboard at the requested size, or a plain report without a size."""
        self.poll_once(wait_for_consumers=True, frame_size=size)
        if self.error_message or self.snapshot is None:
            print(f"Failed to read power information: {self.error_message}", file=sys.stderr)
            return 1
        if size:
            print(self.render_frame(*size, truecolor=truecolor, full_screen=False))
        else:
            print(render_plain_text_report(self.snapshot, self.top_consumers))
        return 0

    def run_interactive(self, truecolor: bool = True) -> int:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            return self.run_once(size=shutil.get_terminal_size((108, 34)), truecolor=truecolor)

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
            last_poll = last_anim = time.monotonic()
            canvas = None

            while self._running:
                now = time.monotonic()

                if not self.paused and (now - last_poll) >= self.interval_sec:
                    self.poll_once()
                    last_poll = now
                    canvas = None

                animate = not self.paused and now - last_anim >= _ANIMATION_INTERVAL
                if animate:
                    self.anim_frame += 1
                    last_anim = now
                    # The process ranking has its own sampling interval.
                    if self._top_monitor is not None:
                        latest = self._top_monitor.latest()
                        if latest != self.top_consumers:
                            self.top_consumers = latest
                            canvas = None

                if self.toast_message and now >= self.toast_until:
                    self.toast_message = None
                    canvas = None

                if self._resized:
                    self._resized = False
                    canvas = None

                frame = ""
                if canvas is None:
                    canvas = self._draw_dashboard(*shutil.get_terminal_size((108, 34)))
                    frame = canvas.render_ansi(truecolor=truecolor)
                elif animate:
                    frame = canvas.render_pulses(self.anim_frame, truecolor=truecolor)
                if frame:
                    sys.stdout.write(frame)
                    sys.stdout.flush()

                # Input wakes select immediately. Bound the wait for resize and
                # termination signals even while polling and animation are paused.
                timeout = _ANIMATION_INTERVAL
                if not self.paused:
                    deadline = min(last_anim + _ANIMATION_INTERVAL, last_poll + self.interval_sec)
                    timeout = max(0.0, deadline - time.monotonic())
                ready, _, _ = select.select([stdin_fd], [], [], 0.08 if self._escape else timeout)
                if ready:
                    raw = os.read(stdin_fd, 16)
                    if not raw:
                        break
                    self.handle_input(raw.decode("utf-8", errors="ignore"))
                    canvas = None
                elif self._escape == "\x1b":
                    # A bare Escape closes help. Give arrow keys a read to complete.
                    self._escape = ""
                    self.show_help = False
                    canvas = None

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
        "--no-top",
        action="store_true",
        help="Skip the top command and omit the process ranking from the dashboard and reports",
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
            scenario=scenario, initial_step=58 if args.once else 0
        )
    else:
        provider = SystemTelemetryProvider()

    app = PwtopApp(
        provider=provider,
        interval_sec=args.interval,
        theme=theme,
        lang=lang,
        is_demo=bool(args.demo),
        preload_demo_history=bool(args.demo and args.once),
        show_top=not args.no_top,
    )

    if args.plain:
        return app.run_once()

    if args.once:
        return app.run_once(size=args.size or shutil.get_terminal_size((112, 34)), truecolor=truecolor)

    return app.run_interactive(truecolor=truecolor)


if __name__ == "__main__":
    sys.exit(main())
