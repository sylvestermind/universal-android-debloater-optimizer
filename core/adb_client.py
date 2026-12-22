"""Cross-platform ADB executable discovery, device detection, Wireless ADB & safe shell execution."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import List, Optional, Tuple


class AdbError(RuntimeError):
    """Raised when ADB is missing, unauthorized, timed out, or no device is attached."""


SAMSUNG_USB_DRIVER_URL = "https://developer.samsung.com/android-usb-driver"


def get_app_base_dir() -> Path:
    """Return writable base folder (supports PyInstaller .exe without writing to _MEI temp)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        try:
            probe = exe_dir / ".write_probe"
            probe.touch()
            probe.unlink(missing_ok=True)
            return exe_dir
        except Exception:
            fallback = Path.home() / "UniversalAndroidOptimizer"
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback
    return Path(__file__).resolve().parent.parent


@dataclass
class AdbDeviceInfo:
    """Represents one device line returned by `adb devices -l`."""

    serial: str
    state: str
    model: str = ""
    product: str = ""
    device: str = ""
    transport_id: str = ""

    @property
    def is_ready(self) -> bool:
        return self.state == "device"

    @property
    def is_wireless(self) -> bool:
        return ":" in self.serial or "_adb-tls-" in self.serial

    @property
    def display_label(self) -> str:
        name = self.model.replace("_", " ") if self.model else self.device or "Android Device"
        conn = "Wi-Fi" if self.is_wireless else "USB"
        return f"{name} ({self.serial}) [{conn} | {self.state}]"


def _no_window_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def detect_windows_missing_usb_driver() -> Optional[str]:
    """Return OEM hint if Windows sees a plugged-in Samsung/Android phone missing its ADB driver."""
    if os.name != "nt":
        return None
    try:
        proc = subprocess.run(
            ["pnputil", "/enum-devices", "/problem"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            **_no_window_kwargs(),
        )
        txt = (proc.stdout or "") + "\n" + (proc.stderr or "")
    except Exception:
        return None

    low = txt.lower()
    if "vid_04e8" in low or "samsung_android" in low or "samsung mobile" in low:
        return "Samsung"
    if "adb interface" in low or "android composite" in low:
        return "Android"
    return None


def find_adb_executable(custom_path: Optional[str] = None) -> str:
    """Locate adb binary across bundled PyInstaller dirs, app dir, PATH, SDK & WinGet."""
    candidates: List[Path] = []
    exe_name = "adb.exe" if os.name == "nt" else "adb"

    if custom_path:
        candidates.append(Path(custom_path))

    # 1. Bundled inside PyInstaller _MEIPASS or next to frozen .exe / repo root
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        mp = Path(meipass)
        candidates.extend([mp / exe_name, mp / "platform-tools" / exe_name])

    base_dir = get_app_base_dir()
    candidates.extend([base_dir / exe_name, base_dir / "platform-tools" / exe_name])

    here = Path(__file__).resolve().parent.parent
    candidates.extend([here / exe_name, here / "platform-tools" / exe_name])

    # 2. PATH & Environment Variables
    env_adb = shutil.which("adb")
    if env_adb:
        candidates.append(Path(env_adb))

    android_home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if android_home:
        candidates.append(Path(android_home) / "platform-tools" / exe_name)

    # 3. Standard Android SDK & WinGet locations on Windows
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        la = Path(local_app)
        candidates.append(la / "Android" / "Sdk" / "platform-tools" / "adb.exe")
        winget_pkgs = la / "Microsoft" / "WinGet" / "Packages"
        if winget_pkgs.is_dir():
            for p in winget_pkgs.glob("Google.PlatformTools*/platform-tools/adb.exe"):
                candidates.append(p)

    if os.name == "nt":
        candidates.extend([Path("C:/platform-tools/adb.exe"), Path("C:/adb/adb.exe")])

    home = Path.home()
    candidates.extend(
        [
            home / "Android" / "Sdk" / "platform-tools" / exe_name,
            home / "Library" / "Android" / "sdk" / "platform-tools" / exe_name,
            Path("/usr/bin/adb"),
            Path("/opt/homebrew/bin/adb"),
        ]
    )

    for cand in candidates:
        if cand and cand.is_file():
            return str(cand)

    raise AdbError(
        "ADB executable (`adb.exe`) was not found on this PC.\n\n"
        "How to fix in 30 seconds:\n"
        "• Place Android SDK `platform-tools` (containing `adb.exe` and `AdbWinApi.dll`) in the same folder as this app, OR\n"
        "• Install via Windows Terminal: `winget install Google.PlatformTools`, OR\n"
        "• Install Android Studio / Platform Tools into `%LOCALAPPDATA%\\Android\\Sdk\\platform-tools`."
    )


def _normalize_host_port(raw: str) -> str:
    """Clean whitespace around colons and validate host:port syntax."""
    cleaned = re.sub(r"\s+", "", (raw or "").strip())
    return cleaned


class AdbClient:
    """Thin, safe wrapper around ADB CLI commands with timeout and freeze protection."""

    def __init__(self, adb_path: Optional[str] = None):
        self.adb_path = find_adb_executable(adb_path)

    def run_raw(
        self,
        args: List[str],
        serial: Optional[str] = None,
        stdin_text: Optional[str] = None,
        timeout: int = 30,
    ) -> subprocess.CompletedProcess:
        cmd = [self.adb_path]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(args)

        try:
            return subprocess.run(
                cmd,
                input=stdin_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                **_no_window_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise AdbError(
                f"ADB command timed out after {timeout}s ({' '.join(args[:3])}).\n"
                "If using Wireless Debugging, verify phone & PC are on the same Wi-Fi and screen is unlocked; "
                "if using USB, try another port/cable."
            ) from exc
        except OSError as exc:
            raise AdbError(f"Failed to execute ADB ({self.adb_path}): {exc}") from exc

    def list_devices(self) -> List[AdbDeviceInfo]:
        self.run_raw(["start-server"], timeout=15)
        proc = self.run_raw(["devices", "-l"], timeout=15)
        devices: List[AdbDeviceInfo] = []
        for raw_line in proc.stdout.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("List of devices") or line.startswith("*"):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            serial, state = parts[0], parts[1]
            if serial.startswith("emulator-"):
                continue
            kv = {}
            for token in parts[2:]:
                if ":" in token:
                    k, v = token.split(":", 1)
                    kv[k] = v
            devices.append(
                AdbDeviceInfo(
                    serial=serial,
                    state=state,
                    model=kv.get("model", ""),
                    product=kv.get("product", ""),
                    device=kv.get("device", ""),
                    transport_id=kv.get("transport_id", ""),
                )
            )
        return devices

    def list_mdns_wireless_services(self) -> List[Tuple[str, str]]:
        """Return [(service_type, ip:port)] of Wireless Debugging devices visible via mDNS."""
        try:
            self.run_raw(["start-server"], timeout=10)
            proc = self.run_raw(["mdns", "services"], timeout=8)
        except AdbError:
            return []

        found: List[Tuple[str, str]] = []
        for raw in (proc.stdout or "").splitlines():
            line = raw.strip()
            m = re.search(r"(_adb-tls-(?:connect|pairing)\._tcp)\s+([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+:[0-9]+)", line)
            if m:
                found.append((m.group(1), m.group(2)))
        return found

    def require_ready_devices(self) -> List[AdbDeviceInfo]:
        all_devs = self.list_devices()
        ready = [d for d in all_devs if d.is_ready]
        if ready:
            return ready

        unauth = [d for d in all_devs if d.state == "unauthorized"]
        if unauth:
            raise AdbError(
                f"Device {unauth[0].serial} is connected via ADB but UNAUTHORIZED.\n\n"
                "Fix:\n"
                "1. Unlock your phone screen.\n"
                "2. Check 'Always allow from this computer' and tap Allow on the 'Allow USB debugging?' popup.\n"
                "3. On Xiaomi / Redmi / POCO, also enable 'USB debugging (Security settings)' in Developer options.\n"
                "4. Click 'Re-Scan Phone'."
            )

        offline = [d for d in all_devs if d.state == "offline"]
        if offline:
            raise AdbError(
                f"Device {offline[0].serial} is OFFLINE.\n\n"
                "• If using Wireless ADB: phones sleep Wi-Fi or change ports on lock — toggle Wireless debugging OFF/ON and reconnect via 'Wireless ADB'.\n"
                "• If using USB: unplug & replug cable, switch USB mode to File Transfer (MTP), and toggle USB Debugging OFF/ON."
            )

        missing_drv = detect_windows_missing_usb_driver()
        if missing_drv == "Samsung":
            raise AdbError(
                "Your Samsung Galaxy is plugged into USB, but Windows is missing the Samsung USB ADB driver!\n\n"
                "Choose either quick fix:\n"
                "1. Fastest (No Driver Needed): Click 'Wireless ADB' at the top -> on your Samsung go to "
                "Settings -> Developer options -> Wireless debugging -> Pair device with pairing code.\n"
                f"2. For USB Cable: Install the official Samsung Android USB Driver ({SAMSUNG_USB_DRIVER_URL}), "
                "replug your cable, unlock the phone, tap Allow, then click Re-Scan Phone."
            )
        if missing_drv == "Android":
            raise AdbError(
                "An Android phone is plugged into USB, but Windows failed to load its ADB driver.\n\n"
                "Use the 'Wireless ADB' button (no USB driver required) via Developer options -> Wireless debugging, "
                "or install your phone brand's official Windows USB driver and replug."
            )

        mdns = [addr for svc, addr in self.list_mdns_wireless_services() if "connect" in svc]
        mdns_hint = ""
        if mdns:
            mdns_hint = (
                f"\n\nFound Wireless Debugging on your Wi-Fi: {', '.join(mdns)}\n"
                "Click 'Wireless ADB' at the top and connect to that IP:Port!"
            )

        raise AdbError(
            "No physical Android device detected over ADB.\n\n"
            "Setup checklist:\n"
            "• Xiaomi / Redmi / POCO (HyperOS & MIUI): Settings -> About phone -> tap OS/MIUI version 7x -> "
            "Additional settings -> Developer options -> enable BOTH:\n"
            "   1) USB debugging\n"
            "   2) USB debugging (Security settings)  [Required for system tweaks & optimization!]\n"
            "• Samsung Galaxy: Settings -> About phone -> Software information -> tap Build number 7x -> "
            "Developer options -> enable USB debugging (or click 'Wireless ADB' if missing Samsung USB driver).\n"
            "• Huawei / Honor: Settings -> About phone -> tap Build number 7x -> System & updates -> "
            "Developer options -> enable USB debugging & Allow ADB debugging in charge-only mode.\n"
            "• USB Tip: Change USB mode from 'No data transfer / Charging' to 'File Transfer (MTP)'."
            + mdns_hint
        )

    def connect_wireless(
        self,
        connect_addr: str,
        pair_addr: str = "",
        pair_code: str = "",
    ) -> str:
        """Pair (optional) and connect cleanly to an Android device over Wireless ADB."""
        conn_clean = _normalize_host_port(connect_addr)
        pair_clean = _normalize_host_port(pair_addr)
        code_clean = re.sub(r"\s+", "", (pair_code or "").strip())

        if ":" not in conn_clean or not conn_clean.split(":")[-1].isdigit():
            raise AdbError(
                f"Invalid Main IP:Port '{connect_addr}'.\n"
                "Expected format like 192.168.1.50:39421 (copy the exact IP address & Port shown on your phone's Wireless debugging screen)."
            )

        logs: List[str] = []
        self.run_raw(["start-server"], timeout=12)

        if pair_clean or code_clean:
            if not pair_clean or ":" not in pair_clean or not pair_clean.split(":")[-1].isdigit():
                raise AdbError(
                    "Invalid Pairing IP:Port.\n"
                    "Tap 'Pair device with pairing code' on your phone and enter BOTH the Pairing IP:Port AND the 6-digit code "
                    "(note: Pairing Port is DIFFERENT from the main Wireless debugging Port)."
                )
            if not code_clean.isdigit() or len(code_clean) < 5:
                raise AdbError("Invalid Pairing Code — enter the 6-digit numeric code shown on your phone.")

            pair_proc = self.run_raw(["pair", pair_clean, code_clean], timeout=18)
            pair_out = ((pair_proc.stdout or "") + " " + (pair_proc.stderr or "")).strip()
            logs.append(f"Pair: {pair_out}")
            if pair_proc.returncode != 0 or any(w in pair_out.lower() for w in ("failed", "error", "wrong", "protocol fault")):
                raise AdbError(
                    f"Wireless pairing failed:\n{pair_out}\n\n"
                    "Common causes:\n"
                    "• The 6-digit pairing popup closed/expired before pressing Pair (keep the popup open on the phone).\n"
                    "• Entered the main port instead of the Pairing popup's port.\n"
                    "• Router AP/Client Isolation or Windows Firewall is blocking local Wi-Fi device-to-device traffic."
                )

        conn_proc = self.run_raw(["connect", conn_clean], timeout=15)
        conn_out = ((conn_proc.stdout or "") + " " + (conn_proc.stderr or "")).strip()
        logs.append(f"Connect: {conn_out}")
        low = conn_out.lower()
        if conn_proc.returncode != 0 or "failed" in low or "unable" in low or "refused" in low:
            raise AdbError(
                f"Wireless connect failed:\n{conn_out}\n\n"
                "Checklist:\n"
                "• Make sure phone & PC are on the exact same Wi-Fi (disable VPN on both phone and PC).\n"
                "• Confirm 'Wireless debugging' switch stays ON and check that the main Port number didn't change."
            )
        return "\n".join(logs)

    def shell(self, serial: str, command: str, timeout: int = 30) -> str:
        proc = self.run_raw(["shell", command], serial=serial, timeout=timeout)
        return (proc.stdout or "") + (proc.stderr or "")

    def shell_script(self, serial: str, script: str, timeout: int = 120) -> str:
        lf_script = script.replace("\r\n", "\n")
        if not lf_script.endswith("\n"):
            lf_script += "\n"
        proc = self.run_raw(["shell", "sh"], serial=serial, stdin_text=lf_script, timeout=timeout)
        return (proc.stdout or "") + (proc.stderr or "")

    def reboot(self, serial: str) -> str:
        proc = self.run_raw(["reboot"], serial=serial, timeout=15)
        if proc.returncode != 0:
            raise AdbError(proc.stderr.strip() or "Failed to send reboot command.")
        return "Reboot command sent."
