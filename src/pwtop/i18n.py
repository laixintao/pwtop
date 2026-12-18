"""Bilingual localization (Simplified Chinese & English)."""

from __future__ import annotations

from dataclasses import dataclass

from .telemetry import ChargeReason, PowerStatus


def detect_default_lang() -> str:
    return "en"


@dataclass(frozen=True)
class Strings:
    lang: str = "en"

    def _t(self, zh: str, en: str) -> str:
        return zh if self.lang == "zh" else en

    @property
    def short_code(self) -> str:
        return "中文" if self.lang == "zh" else "EN"

    @property
    def app_title(self) -> str:
        return self._t("pwtop · MacBook 电源监控", "pwtop · MacBook Power Monitor")

    @property
    def demo_badge(self) -> str:
        return self._t("演示", "DEMO")

    @property
    def paused_badge(self) -> str:
        return self._t("已暂停", "PAUSED")

    @property
    def live_badge(self) -> str:
        return self._t("实时", "LIVE")

    @property
    def replay_badge(self) -> str:
        return self._t("回放", "REPLAY")

    @property
    def not_available(self) -> str:
        return self._t("不可用", "N/A")

    def status_text(self, status: PowerStatus) -> str:
        mapping = {
            PowerStatus.CHARGING: self._t("正在充电", "Charging"),
            PowerStatus.FULLY_CHARGED: self._t("已充满", "Fully Charged"),
            PowerStatus.EXTERNAL_NOT_CHARGING: self._t("已接电源·未充电", "External·Idle"),
            PowerStatus.ON_BATTERY: self._t("电池供电", "On Battery"),
            PowerStatus.NO_BATTERY: self._t("无内置电池", "No Battery"),
            PowerStatus.UNKNOWN: self._t("未知状态", "Unknown"),
        }
        return mapping[status]

    def charge_label(self, reason: ChargeReason, compact: bool = False) -> str:
        return {
            ChargeReason.FULL: self._t("已充满", "FULL"),
            ChargeReason.PAUSED: self._t("暂停充电", "PAUSED" if compact else "CHARGING PAUSED"),
            ChargeReason.THERMAL: self._t("温控限充", "THERMAL" if compact else "THERMAL LIMIT"),
            ChargeReason.SLOW: self._t("慢速充电", "SLOW" if compact else "SLOW CHARGING"),
            ChargeReason.DEFICIT: self._t("供电不足", "DEFICIT" if compact else "POWER DEFICIT"),
            ChargeReason.INCAPABLE: self._t("电源无法充电", "NO CHARGE" if compact else "AC CANNOT CHARGE"),
        }[reason]

    # Panels
    @property
    def panel_battery(self) -> str:
        return self._t("电池状态", "Battery Status")

    @property
    def panel_flow(self) -> str:
        return self._t("实时功率流向", "Live Power Flow")

    @property
    def panel_chart(self) -> str:
        return self._t("功率历史", "Power History")

    @property
    def panel_battery_details(self) -> str:
        return self._t("电池参数", "Battery")

    @property
    def panel_charger_details(self) -> str:
        return self._t("充电器与 USB PD 协议", "Charger & USB PD")

    # Nodes
    @property
    def node_adapter(self) -> str:
        return self._t("电源适配器", "Adapter")

    @property
    def node_system(self) -> str:
        return self._t("整机负载", "System")

    @property
    def usb_out(self) -> str:
        return self._t("对外供电", "USB OUT")

    def port_location(self, location: str) -> str:
        name = location.replace("-", " ")
        if self.lang == "en":
            return name
        return {
            "left-front": "左前", "left-back": "左后", "left": "左侧",
            "right-front": "右前", "right-back": "右后", "right": "右侧",
            "front": "前侧", "back": "后侧",
        }.get(location, name)

    @property
    def node_battery(self) -> str:
        return self._t("内置电池", "Battery")

    @property
    def unplugged(self) -> str:
        return self._t("未连接", "Unplugged")

    @property
    def tag_charging(self) -> str:
        return self._t("充电中", "Charging")

    @property
    def tag_discharging(self) -> str:
        return self._t("放电中", "Discharging")

    @property
    def tag_idle(self) -> str:
        return self._t("待机", "Idle")

    # Metrics
    @property
    def kpi_input(self) -> str:
        return self._t("实际输入", "Input")

    @property
    def kpi_load(self) -> str:
        return self._t("整机负载", "Sys Load")

    @property
    def kpi_battery(self) -> str:
        return self._t("电池净功率", "Net Batt")

    @property
    def adapter_efficiency(self) -> str:
        return self._t("适配器效率", "Adapter efficiency")

    @property
    def reported_limit(self) -> str:
        return self._t("标称上限", "Rated Limit")

    @property
    def not_live(self) -> str:
        return self._t("非实时", "not live")

    @property
    def battery_health(self) -> str:
        return self._t("健康度", "Health")

    @property
    def cycle_count(self) -> str:
        return self._t("循环次数", "Cycles")

    @property
    def voltage_current(self) -> str:
        return self._t("电压 / 电流", "Voltage / Current")

    @property
    def raw_capacity(self) -> str:
        return self._t("实际/满充/设计", "Cur/Max/Design")

    @property
    def battery_device(self) -> str:
        return self._t("电池芯片", "Battery IC")

    @property
    def time_to_full(self) -> str:
        return self._t("预计充满", "Time to Full")

    @property
    def time_remaining(self) -> str:
        return self._t("预计剩余", "Time Left")

    @property
    def short_to_full(self) -> str:
        return self._t("充满", "to full")

    @property
    def short_remaining(self) -> str:
        return self._t("剩余", "left")

    @property
    def hours_unit(self) -> str:
        return self._t("时", "h")

    @property
    def minutes_unit(self) -> str:
        return self._t("分", "m")

    # Charger details
    @property
    def charger_device(self) -> str:
        return self._t("充电器", "Charger")

    @property
    def charger_vendor(self) -> str:
        return self._t("厂商/型号", "Vendor / Model")

    @property
    def negotiated_limit(self) -> str:
        return self._t("协商上限", "Negotiated")

    @property
    def live_input_va(self) -> str:
        return self._t("实时输入 V/A", "Live Input V/A")

    @property
    def usb_pd_profiles(self) -> str:
        return self._t("USB PD 档位", "USB PD Profiles")

    @property
    def active_tag(self) -> str:
        return self._t("当前", "ACT")

    @property
    def generic_charger(self) -> str:
        return self._t("USB-C PD 充电器", "USB-C PD Charger")

    @property
    def no_charger_title(self) -> str:
        return self._t("未连接外接电源", "No External Charger Connected")

    @property
    def no_charger_desc(self) -> str:
        return self._t(
            "正由内置电池供电，接入电源后显示 PD 档位与实时输入功率",
            "Running on battery. Plug in USB-C / MagSafe to view PD profiles",
        )

    @property
    def no_battery_title(self) -> str:
        return self._t("无内置电池", "No internal battery")

    @property
    def energy_impact(self) -> str:
        return self._t("能耗影响", "Energy impact")

    @property
    def desktop_disclaimer(self) -> str:
        return self._t(
            "≈ 表示估算。输入为直流功率，插座功耗需另行测量。",
            "≈ marks estimates. Input is DC power inside the Mac.",
        )

    # Chart
    @property
    def chart_peak(self) -> str:
        return self._t("峰值", "Peak")

    @property
    def chart_avg(self) -> str:
        return self._t("均值", "Avg")

    @property
    def chart_waiting(self) -> str:
        return self._t("正在采集实时遥测数据...", "Collecting live telemetry samples...")

    def chart_mode_label(self, mode: str) -> str:
        return {
            "all": self._t("全部", "All"),
            "input": self._t("输入", "Input"),
            "load": self._t("负载", "Load"),
            "battery": self._t("电池", "Battery"),
        }.get(mode, mode)

    # Footer / Help / Toasts
    @property
    def disclaimer(self) -> str:
        return self._t(
            "注: 系统读数刷新节奏不同；实际输入功率包含整机功耗，非墙插实测值。",
            "Note: Readings refresh asynchronously; input power includes system load (not wall power).",
        )

    @property
    def copied_toast(self) -> str:
        return self._t("✓ 已复制纯文本报告到剪贴板", "✓ Plain-text report copied to clipboard")

    @property
    def copy_failed_toast(self) -> str:
        return self._t("! 复制失败 (pbcopy 不可用)", "! Copy failed (pbcopy unavailable)")

    @property
    def refreshed_toast(self) -> str:
        return self._t("✓ 已刷新", "✓ Refreshed")

    @property
    def help_title(self) -> str:
        return self._t("快捷键帮助", "Keyboard Shortcuts")

    @property
    def help_close(self) -> str:
        return self._t("按任意键关闭", "Press any key to close")

    def flow_toggle(self, show_top: bool, *, short: bool = False) -> str:
        if short:
            return self._t("排行/波形", "top/flow") if show_top else self._t("电池波形", "flow")
        if show_top:
            return self._t("切换耗电排行 / 电池净功率", "Toggle Top Consumers / Battery Flow")
        return self._t("显示 / 隐藏电池净功率图", "Show / hide Battery Flow")

    def help_rows(self, *, show_top: bool = True) -> list[tuple[str, str]]:
        return [
            ("q / Ctrl-C", self._t("退出程序", "Quit application")),
            ("r", self._t("立即刷新遥测数据", "Force immediate refresh")),
            ("Space / p", self._t("暂停 / 恢复自动刷新", "Pause / resume polling")),
            ("1 / 2 / 5", self._t("切换刷新间隔 (1s / 2s / 5s)", "Set refresh interval (1s / 2s / 5s)")),
            ("← / →", self._t("逐点回放，按 0 返回实时", "Step through samples, 0 returns to live")),
            ("+ / -", self._t("放大 / 缩小时间轴", "Zoom in / out on the time axis")),
            ("g", self._t("切换功率图 (全部/输入/负载/电池)", "Cycle charts (All / Input / Load / Battery)")),
            ("v", self.flow_toggle(show_top)),
            ("c", self._t("复制纯文本报告到剪贴板", "Copy plain-text report to clipboard")),
            ("t", self._t("切换配色主题", "Cycle color theme")),
            ("l", self._t("切换语言 (中文 / EN)", "Toggle language (中文 / EN)")),
            ("d", self._t("演示模式切换场景 (--demo)", "Cycle demo scenarios (--demo)")),
            ("? / h", self._t("打开 / 关闭此帮助窗口", "Toggle this help modal")),
        ]

    @property
    def footer_keys(self) -> list[tuple[str, str]]:
        return [
            ("q", self._t("退出", "Quit")),
            ("r", self._t("刷新", "Refresh")),
            ("Space", self._t("暂停", "Pause")),
            ("←/→", self._t("回放", "Replay")),
            ("+/-", self._t("缩放", "Zoom")),
            ("1/2/5", self._t("频率", "Rate")),
            ("g", self._t("曲线", "Graph")),
            ("c", self._t("复制", "Copy")),
            ("t", self._t("主题", "Theme")),
            ("l", self._t("中/EN", "Lang")),
            ("?", self._t("帮助", "Help")),
        ]
