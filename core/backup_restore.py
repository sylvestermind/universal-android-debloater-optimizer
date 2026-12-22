"""Backup and 1-Click Revert engine for settings, device_config, props, AppOps, netpolicy, and all packages."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
from pathlib import Path
import re
from typing import Callable, Dict, List, Optional

from .adb_client import AdbClient


LogCallback = Callable[[str], None]

# Ordered bucket code -> canonical name for `am set-standby-bucket`
_BUCKET_CODE_TO_NAME: Dict[str, str] = {
    "5": "exempted",
    "10": "active",
    "20": "working_set",
    "30": "frequent",
    "40": "rare",
    "45": "restricted",
    "50": "never",
}

_APPOPS_TO_TRACK: tuple[str, ...] = (
    "RUN_ANY_IN_BACKGROUND",
    "RUN_IN_BACKGROUND",
    "WAKE_LOCK",
    "POST_NOTIFICATION",
)

# Settings keys captured before any optimization runs
SETTINGS_KEYS_TO_BACKUP: Dict[str, List[str]] = {
    "global": [
        "window_animation_scale",
        "transition_animation_scale",
        "animator_duration_scale",
        "transition_animation_duration_ratio",
        "disable_window_blurs",
        "activity_starts_logging_enabled",
        "personalized_ad_enabled",
        "send_action_app_error",
        "upload_apk_enable",
        "cached_apps_freezer",
        "isExternalRamOn",
        "ram_expand_size",
        "DYNAMIC_PERFORMANCE_DEFAULT_STATUS",
        "enable_flick_optimization",
        "com.miui.home.setting_recommend_app",
        "pref_open_game_booster",
        "gamebooster_vision_enhance_default_switch",
        "sem_enhanced_cpu_responsiveness",
        "restricted_device_performance",
        "dbsc_consent_personal_ad_agree_value",
        "dbsc_consent_marketing_agree_value",
        "sem_wifi_switch_to_better_wifi_enabled",
        "wifi_watchdog_poor_network_test_enabled",
        "sem_wifi_network_rating_scorer_enabled_labs",
        "private_dns_mode",
        "private_dns_specifier",
        "wifi_scan_always_enabled",
        "ble_scan_always_enabled",
        "fast_connect_ble_scan_mode",
        "bluetooth_support_xiao_ai_scan",
        "wifi_scan_throttle_enabled",
        "auto_wifi",
        "wifi_networks_available_notification_on",
        "wifi_power_save",
        "wifi_suspend_optimizations_enabled",
        "wifi_sleep_policy",
        "adaptive_connectivity_enabled",
        "network_scoring_ui_enabled",
        "tcp_default_init_rwnd",
        "mobile_data_always_on",
        "fiveg_speed_white_list_pkg_name",
        "mobile_tc_white_list_pkg_name",
        "hw_ad_tracking_limit",
    ],
    "system": [
        "min_refresh_rate",
        "peak_refresh_rate",
        "user_refresh_rate",
        "miui_refresh_rate",
        "thermal_limit_refresh_rate",
        "is_smart_fps",
        "miui_home_animation_rate",
        "speed_mode",
        "POWER_PERFORMANCE_MODE_OPEN",
        "POWER_SAVE_MODE_OPEN",
        "rt_pkg_white_list",
        "turbo_sched_core_app_list",
        "cloud_turbo_sched_enable",
        "cloud_turbo_sched_enable_v2",
        "cloud_turbo_sched_enable_speed_touch",
        "cloud_turbo_sched_enable_core_app_optimizer",
        "cloud_turbo_sched_enable_viptask_balance",
        "cloud_turbo_sched_thermal_break_enable",
        "rt_enable_templimit",
        "rt_templimit_bottom",
        "rt_templimit_ceiling",
        "cloud_dexopt_downgrade_after_inactive_days",
        "msa_switch",
        "should_filter_toolbox",
        "link_turbo_mode",
        "linkturbo_is_enable",
        "transition_animation_duration_ratio",
        "samsung_errorlog_agree",
        "marketing_info_agree",
        "hw_screen_refresh_rate",
        "wifi_cloud_security_check",
        "smart_network_switching",
    ],
    "secure": [
        "min_refresh_rate",
        "user_refresh_rate",
        "miui_refresh_rate",
        "speed_mode_enable",
        "long_press_timeout",
        "multi_press_timeout",
        "limit_ad_tracking",
        "upload_debug_log_pref",
        "upload_log_pref",
        "user_experience_program",
        "pref_open_game_booster",
        "gamebooster_data_migration",
        "refresh_rate_mode",
        "disable_window_blurs",
        "smart_power_save",
        "doze_always_on",
        "doze_enabled",
        "aod_mode",
    ],
}

DEVICE_CONFIG_KEYS_TO_BACKUP: List[tuple[str, str]] = [
    ("activity_manager", "max_cached_processes"),
    ("activity_manager", "bg_current_drain_auto_restrict_abusive_apps_enabled"),
    ("activity_manager", "use_compaction"),
    ("activity_manager_native_boot", "use_freezer"),
    ("runtime_native_boot", "enable_uffd_gc_2"),
    ("runtime_native_boot", "iorap_readahead_enable"),
    ("runtime_native_boot", "disable_lock_profiling"),
    ("runtime_native_boot", "usap_pool_enabled"),
    ("profcollect_native_boot", "enabled"),
    ("latency_tracker", "enabled"),
    ("interaction_jank_monitor", "enabled"),
    ("adservices", "adservice_system_service_enabled"),
    ("adservices", "global_kill_switch"),
    ("adservices", "adid_kill_switch"),
    ("adservices", "topics_kill_switch"),
    ("adservices", "fledge_select_ads_kill_switch"),
    ("adservices", "measurement_kill_switch"),
    ("ondevicepersonalization", "global_kill_switch"),
]

PROPS_TO_BACKUP: List[str] = [
    "debug.hwui.renderer",
    "debug.hwui.render_dirty_regions",
    "debug.hwui.use_buffer_age",
    "debug.sf.latch_unsignaled",
    "debug.sf.auto_latch_unsignaled",
    "debug.sf.disable_backpressure",
    "debug.sf.predict_hwc_composition_strategy",
    "debug.sf.set_idle_timer_ms",
]


@dataclass
class RestorePoint:
    backup_id: str
    created_at: str
    label: str
    serial: str
    market_name: str
    model: str
    oem_family: str
    settings: Dict[str, Dict[str, str]] = field(default_factory=dict)
    device_config: Dict[str, str] = field(default_factory=dict)
    device_config_sync_mode: str = "none"
    props: Dict[str, str] = field(default_factory=dict)
    fixed_performance_mode: str = "false"
    standby_buckets: Dict[str, str] = field(default_factory=dict)
    appops_snapshot: Dict[str, Dict[str, str]] = field(default_factory=dict)
    netpolicy_whitelist: List[str] = field(default_factory=list)
    installed_bloat_snapshot: List[str] = field(default_factory=list)
    original_enabled_packages: List[str] = field(default_factory=list)
    original_disabled_packages: List[str] = field(default_factory=list)
    file_path: str = ""

    @property
    def display_title(self) -> str:
        return f"{self.created_at} | {self.market_name} ({self.model}) — {self.label}"


def _parse_appop_mode(raw: str) -> str:
    low = (raw or "").lower()
    if "no operations" in low or not low.strip():
        return "default"
    for mode in ("ignore", "allow", "deny", "foreground", "default"):
        if re.search(rf":\s*{mode}\b", low):
            return mode
    return "default"


def capture_restore_point(
    adb: AdbClient,
    serial: str,
    backup_dir: Path,
    market_name: str,
    model: str,
    oem_family: str,
    label: str,
    candidate_bloat: List[str],
    candidate_hogs: List[str],
    log: Optional[LogCallback] = None,
) -> RestorePoint:
    """Capture a complete baseline (settings, device_config, props, AppOps, netpolicy & all packages)."""
    backup_dir.mkdir(parents=True, exist_ok=True)

    lines: List[str] = [
        'sync_mode=$(device_config get_sync_disabled_for_tests 2>/dev/null); echo "SYNC|$sync_mode"',
        'fp=$(dumpsys power 2>/dev/null | grep -qi "mIsFixedPerformanceModeEnabled=true" && echo "true" || echo "false"); echo "FPERF|$fp"',
        'np=$(cmd netpolicy list restrict-background-whitelist 2>/dev/null | tr "\\n" " "); echo "NETPOL|$np"',
    ]
    for ns, keys in SETTINGS_KEYS_TO_BACKUP.items():
        for k in keys:
            lines.append(f'v=$(settings get {ns} "{k}" 2>/dev/null); echo "SET|{ns}|{k}|$v"')
    for ns, k in DEVICE_CONFIG_KEYS_TO_BACKUP:
        lines.append(f'v=$(device_config get {ns} "{k}" 2>/dev/null); echo "DC|{ns}/{k}|$v"')
    for p in PROPS_TO_BACKUP:
        lines.append(f'v=$(getprop "{p}" 2>/dev/null); echo "PROP|{p}|$v"')
    for pkg in candidate_hogs:
        lines.append(f'b=$(am get-standby-bucket "{pkg}" 2>/dev/null); echo "BKT|{pkg}|$b"')
        for op in _APPOPS_TO_TRACK:
            lines.append(f'ao=$(cmd appops get "{pkg}" {op} 2>/dev/null | head -n 1); echo "APPOP|{pkg}|{op}|$ao"')
    lines.append('pm list packages -e --user 0 2>/dev/null | sed "s/^package:/PKG_E|/"')
    lines.append('pm list packages -d --user 0 2>/dev/null | sed "s/^package:/PKG_D|/"')

    if log:
        log("Capturing mandatory Restore Point (settings, device_config, props, AppOps, netpolicy & all packages)...")
    raw = adb.shell_script(serial, "\n".join(lines), timeout=90)

    settings_map: Dict[str, Dict[str, str]] = {"global": {}, "system": {}, "secure": {}}
    dc_map: Dict[str, str] = {}
    sync_mode = "none"
    fixed_perf = "false"
    netpolicy_uids: List[str] = []
    props_map: Dict[str, str] = {}
    bkt_map: Dict[str, str] = {}
    appops_map: Dict[str, Dict[str, str]] = {}
    enabled_pkgs: List[str] = []
    disabled_pkgs: List[str] = []

    for raw_line in raw.splitlines():
        parts = raw_line.split("|", 3)
        tag = parts[0]
        if tag == "SET" and len(parts) >= 4:
            ns, k, val = parts[1], parts[2], parts[3].strip()
            settings_map.setdefault(ns, {})[k] = "__UNSET__" if (val == "null" or val == "") else val
        elif tag == "DC" and len(parts) >= 3:
            key, val = parts[1], parts[2].strip()
            dc_map[key] = "__UNSET__" if (val == "null" or val == "") else val
        elif tag == "SYNC" and len(parts) >= 2:
            val = parts[1].strip().lower()
            if val in ("none", "persistent", "until_reboot"):
                sync_mode = val
        elif tag == "FPERF" and len(parts) >= 2:
            fixed_perf = "true" if parts[1].strip().lower() == "true" else "false"
        elif tag == "NETPOL" and len(parts) >= 2:
            netpolicy_uids = re.findall(r"\b\d+\b", parts[1])
        elif tag == "PROP" and len(parts) >= 3:
            key, val = parts[1], parts[2].strip()
            props_map[key] = val
        elif tag == "BKT" and len(parts) >= 3:
            pkg, val = parts[1], parts[2].strip()
            if val.isdigit():
                bkt_map[pkg] = val
        elif tag == "APPOP" and len(parts) >= 4:
            pkg, op, val = parts[1], parts[2], parts[3].strip()
            appops_map.setdefault(pkg, {})[op] = _parse_appop_mode(val)
        elif tag == "PKG_E" and len(parts) >= 2:
            p = parts[1].strip()
            if p:
                enabled_pkgs.append(p)
        elif tag == "PKG_D" and len(parts) >= 2:
            p = parts[1].strip()
            if p:
                disabled_pkgs.append(p)

    bloat_set = set(candidate_bloat)
    if "com.miui.powerkeeper" in enabled_pkgs:
        bloat_set.add("com.miui.powerkeeper")

    now = datetime.now()
    safe_model = "".join(c if c.isalnum() or c in "-_" else "_" for c in (model or "android"))
    backup_id = f"backup_{safe_model}_{now.strftime('%Y%m%d_%H%M%S')}"
    out_file = backup_dir / f"{backup_id}.json"

    rp = RestorePoint(
        backup_id=backup_id,
        created_at=now.strftime("%Y-%m-%d %H:%M:%S"),
        label=label,
        serial=serial,
        market_name=market_name,
        model=model,
        oem_family=oem_family,
        settings=settings_map,
        device_config=dc_map,
        device_config_sync_mode=sync_mode,
        props=props_map,
        fixed_performance_mode=fixed_perf,
        standby_buckets=bkt_map,
        appops_snapshot=appops_map,
        netpolicy_whitelist=sorted(set(netpolicy_uids)),
        installed_bloat_snapshot=sorted(bloat_set),
        original_enabled_packages=sorted(set(enabled_pkgs)),
        original_disabled_packages=sorted(set(disabled_pkgs)),
        file_path=str(out_file),
    )
    out_file.write_text(json.dumps(asdict(rp), indent=2), encoding="utf-8")
    if log:
        log(
            f"  Restore Point saved -> {out_file} "
            f"({len(rp.original_enabled_packages)} enabled pkgs, {len(rp.original_disabled_packages)} disabled pkgs)"
        )
    return rp


def list_restore_points(backup_dir: Path) -> List[RestorePoint]:
    if not backup_dir.exists():
        return []
    items: List[RestorePoint] = []
    for f in sorted(backup_dir.glob("backup_*.json"), reverse=True):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            data["file_path"] = str(f)
            items.append(RestorePoint(**data))
        except Exception:
            continue
    return items


def restore_from_backup(adb: AdbClient, serial: str, rp: RestorePoint, log: LogCallback) -> None:
    """Revert settings, device_config, props, AppOps, netpolicy, and all removed/disabled packages to original."""
    # Query live package states & netpolicy first so we restore every package diff cleanly
    live_raw = adb.shell_script(
        serial,
        (
            'pm list packages -e --user 0 2>/dev/null | sed "s/^package:/LIVE_E|/"\n'
            'pm list packages -d --user 0 2>/dev/null | sed "s/^package:/LIVE_D|/"\n'
            'np=$(cmd netpolicy list restrict-background-whitelist 2>/dev/null | tr "\\n" " "); echo "LIVE_NP|$np"\n'
        ),
        timeout=45,
    )
    live_enabled: set[str] = set()
    live_disabled: set[str] = set()
    live_np: set[str] = set()
    for line in live_raw.splitlines():
        if line.startswith("LIVE_E|"):
            p = line[7:].strip()
            if p:
                live_enabled.add(p)
        elif line.startswith("LIVE_D|"):
            p = line[7:].strip()
            if p:
                live_disabled.add(p)
        elif line.startswith("LIVE_NP|"):
            live_np.update(re.findall(r"\b\d+\b", line[8:]))

    cmds: List[str] = [
        'echo "=== Restoring Original System Settings ==="',
        "device_config set_sync_disabled_for_tests none 2>/dev/null || true",
    ]
    for ns, kv in rp.settings.items():
        for k, v in kv.items():
            if v == "__UNSET__":
                cmds.append(f'settings delete {ns} "{k}" 2>/dev/null')
            else:
                safe_v = str(v).replace('"', '\\"')
                cmds.append(f'settings put {ns} "{k}" "{safe_v}"')

    # Sync Wi-Fi service flags and Fixed Performance Mode with original snapshot
    orig_wifi_always = rp.settings.get("global", {}).get("wifi_scan_always_enabled", "__UNSET__")
    cmds.append(
        f'cmd wifi set-scan-always-available {"disabled" if orig_wifi_always == "0" else "enabled"} 2>/dev/null || true'
    )
    cmds.append("cmd wifi set-ipreach-disconnect enabled 2>/dev/null || true")
    cmds.append(
        f'cmd power set-fixed-performance-mode-enabled {"true" if rp.fixed_performance_mode == "true" else "false"} 2>/dev/null || true'
    )

    cmds.append('echo "=== Restoring device_config & Privacy Sandbox Flags ==="')
    for nk, v in rp.device_config.items():
        if "/" not in nk:
            continue
        ns, k = nk.split("/", 1)
        if v == "__UNSET__":
            cmds.append(f'device_config delete {ns} "{k}" 2>/dev/null')
        else:
            cmds.append(f'device_config put {ns} "{k}" "{v}" 2>/dev/null')
    sync_target = rp.device_config_sync_mode if rp.device_config_sync_mode in ("none", "persistent", "until_reboot") else "none"
    if sync_target != "none":
        cmds.append(f"device_config set_sync_disabled_for_tests {sync_target} 2>/dev/null || true")

    cmds.append('echo "=== Restoring Runtime Properties ==="')
    for p, v in rp.props.items():
        cmds.append(f'setprop "{p}" "{v}" 2>/dev/null || true')

    if rp.appops_snapshot or rp.standby_buckets:
        cmds.append('echo "=== Restoring Original AppOps & Standby Buckets ==="')
        tracked_pkgs = sorted(set(rp.appops_snapshot.keys()) | set(rp.standby_buckets.keys()))
        for pkg in tracked_pkgs:
            orig_ops = rp.appops_snapshot.get(pkg, {})
            for op in _APPOPS_TO_TRACK:
                mode = orig_ops.get(op, "default")
                cmds.append(f'cmd appops set "{pkg}" {op} {mode} 2>/dev/null')
            bkt_code = rp.standby_buckets.get(pkg, "10")
            bkt_name = _BUCKET_CODE_TO_NAME.get(str(bkt_code), "active")
            cmds.append(f'am set-standby-bucket "{pkg}" {bkt_name} 2>/dev/null')

    if rp.netpolicy_whitelist:
        orig_np = set(rp.netpolicy_whitelist)
        to_remove = sorted(live_np - orig_np)
        to_add = sorted(orig_np - live_np)
        if to_remove or to_add:
            cmds.append('echo "=== Restoring Netpolicy Background Whitelist ==="')
            for uid in to_remove:
                cmds.append(f'cmd netpolicy remove restrict-background-whitelist "{uid}" 2>/dev/null')
            for uid in to_add:
                cmds.append(f'cmd netpolicy add restrict-background-whitelist "{uid}" 2>/dev/null')

    # Re-enable / re-install EVERY package (including bloatware, PowerKeeper & optional utilities) that was enabled originally
    if rp.original_enabled_packages:
        missing_or_disabled = [p for p in rp.original_enabled_packages if p not in live_enabled]
        if missing_or_disabled:
            cmds.append(f'echo "=== Re-Installing & Enabling {len(missing_or_disabled)} Original Package(s) / Bloatware ==="')
            for pkg in missing_or_disabled:
                cmds.append(f'cmd package install-existing "{pkg}" >/dev/null 2>&1')
                cmds.append(f'pm enable --user 0 "{pkg}" >/dev/null 2>&1 && echo "RESTORED_PKG:{pkg}"')
    elif rp.installed_bloat_snapshot:
        cmds.append('echo "=== Re-Enabling System Packages / Bloatware from Legacy Backup ==="')
        for pkg in rp.installed_bloat_snapshot:
            cmds.append(f'cmd package install-existing "{pkg}" >/dev/null 2>&1')
            cmds.append(f'pm enable --user 0 "{pkg}" >/dev/null 2>&1 && echo "RESTORED_PKG:{pkg}"')

    if rp.original_disabled_packages:
        re_disable = [p for p in rp.original_disabled_packages if p not in live_disabled and p in live_enabled]
        if re_disable:
            cmds.append(f'echo "=== Re-Disabling {len(re_disable)} Originally Disabled Package(s) ==="')
            for pkg in re_disable:
                cmds.append(f'pm disable-user --user 0 "{pkg}" >/dev/null 2>&1 && echo "REDISABLED_PKG:{pkg}"')

    cmds.append('echo "RESTORE_COMPLETE"')
    log(f"Reverting settings, flags, AppOps & original bloatware/packages from '{rp.backup_id}'...")
    out = adb.shell_script(serial, "\n".join(cmds), timeout=240)
    restored_pkgs = 0
    for line in out.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("RESTORED_PKG:"):
            restored_pkgs += 1
        log(f"  {s}")
    log(f"Revert complete ({restored_pkgs} removed/disabled package(s) restored to original user-0 state). Reboot recommended for runtime props.")
