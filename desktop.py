"""Starts the local server and opens the app in a native Windows WebView2 window.

Speed-optimized launcher with self-check:
  * Runtime self-check — re-verifies dependencies on every launch (~100ms).
  * Critical failure → error dialog, no black-screen crash.
  * Non-critical warnings → stderr + %LOCALAPPDATA%\\DarkMullingSystem\\startup.log.
  * --verify flag prints full report to console.
  * Lazy imports, splash, DWM dark title bar, WM_SETICON taskbar icon, winloop.
"""
from __future__ import annotations

import glob
import json
import os
import struct
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox
from urllib.parse import urlsplit


APP_DIR = Path(__file__).resolve().parent
APP_ICON = APP_DIR / "app_icon.ico"
if not APP_ICON.is_file():
    APP_ICON = APP_DIR / "installer" / "app_icon.ico"
INSTALL_WARN_FILE = APP_DIR / ".venv" / ".install_warnings.json"
STARTUP_LOG = Path(os.environ.get("LOCALAPPDATA", APP_DIR)) / "DarkMullingSystem" / "startup.log"
_INSTANCE_MUTEX_NAME = "Local\\DarkMullingSystem.Desktop.1"
_INSTANCE_MUTEX_HANDLE = None
_LOCAL_RELAY_SERVER = None
_LOCAL_RELAY_THREAD = None


# ══════════════════════════════════════════════════════════════
#  SELF-CHECK
# ══════════════════════════════════════════════════════════════
def _self_check() -> tuple[list[str], list[str]]:
    """Return (critical_errors, warnings). Fast (<100ms)."""
    critical: list[str] = []
    warnings: list[str] = []

    # 1. Python version
    if sys.version_info < (3, 10):
        critical.append(
            f"Python {sys.version_info.major}.{sys.version_info.minor} too old — need 3.10+"
        )
    if sys.version_info >= (3, 16):
        critical.append(
            f"Python {sys.version_info.major}.{sys.version_info.minor} has not been validated — "
            "use Python 3.10 through 3.15"
        )

    # 2. Python bit
    if struct.calcsize("P") * 8 == 32:
        critical.append("32-bit Python detected — 64-bit required")

    # 3. Critical imports
    critical_imports = [
        ("pywebview",  "import webview"),
        ("fastapi",    "import fastapi"),
        ("uvicorn",    "import uvicorn"),
        ("httpx",      "import httpx"),
        ("playwright", "from playwright.sync_api import sync_playwright"),
    ]
    for name, code in critical_imports:
        try:
            exec(code, {})
        except Exception as e:
            err = str(e).splitlines()[0] if str(e) else type(e).__name__
            critical.append(f"{name}: {err}")

    # 4. Non-critical (performance) imports
    optional_imports = [
        (
            "pythonnet",
            "import clr; clr.AddReference('System.Drawing'); "
            "from System import Action; from System.Drawing import Icon",
            "pythonnet unavailable — the .NET window icon may be disabled",
        ),
        ("winloop", "import winloop", "winloop not installed — performance reduced"),
        ("orjson", "import orjson", "orjson not installed — performance reduced"),
    ]
    for name, code, warning in optional_imports:
        try:
            exec(code, {})
        except Exception:
            warnings.append(warning)

    # 5. Icon file
    if not APP_ICON.is_file():
        warnings.append(f"App icon missing: {APP_ICON.name}")

    # 6. Playwright Chromium binary
    localappdata = os.environ.get("LOCALAPPDATA", "")
    if localappdata:
        pattern = os.path.join(
            localappdata, "ms-playwright", "chromium-*", "chrome-win*", "chrome.exe"
        )
        if not glob.glob(pattern):
            warnings.append(
                "Playwright Chromium not installed — clickers will fail to launch"
            )

    # 7. Bootstrap warnings (from install-time)
    if INSTALL_WARN_FILE.is_file():
        try:
            data = json.loads(INSTALL_WARN_FILE.read_text(encoding="utf-8"))
            for w in data.get("warnings", []):
                if w not in warnings:
                    warnings.append(w)
        except Exception:
            pass

    return critical, warnings


def _log_warnings(warnings: list[str]) -> None:
    """Write warnings to stderr and %LOCALAPPDATA%/DarkMullingSystem/startup.log."""
    if not warnings:
        return
    for w in warnings:
        print(f"[startup warning] {w}", file=sys.stderr)
    try:
        STARTUP_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(STARTUP_LOG, "a", encoding="utf-8") as f:
            from datetime import datetime
            f.write(f"\n--- {datetime.now().isoformat()} ---\n")
            for w in warnings:
                f.write(f"WARN: {w}\n")
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════
#  SINGLE INSTANCE + APP ID
# ══════════════════════════════════════════════════════════════
def acquire_single_instance() -> bool:
    if os.name != "nt":
        return True
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_mutex = kernel32.CreateMutexW
    create_mutex.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    create_mutex.restype = ctypes.c_void_p
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (ctypes.c_void_p,)
    close_handle.restype = ctypes.c_int
    ctypes.set_last_error(0)
    handle = create_mutex(None, True, _INSTANCE_MUTEX_NAME)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:
        close_handle(handle)
        try:
            ctypes.windll.user32.MessageBoxW(
                0, "Dark Mulling System is already running.",
                "Dark Mulling System", 0x40,
            )
        except Exception:
            pass
        return False
    global _INSTANCE_MUTEX_HANDLE
    _INSTANCE_MUTEX_HANDLE = handle
    return True


def set_windows_app_id() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "DarkMullingSystem.Desktop.1"
        )
    except (AttributeError, OSError):
        pass


# ══════════════════════════════════════════════════════════════
#  DWM (dark title bar + rounded corners)
# ══════════════════════════════════════════════════════════════
def apply_dwm_dark(window_title: str = "Dark Mulling System") -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

        hwnd = user32.FindWindowW(None, window_title)
        if not hwnd:
            return

        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        value = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))

        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        corner = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))

        # DWMWA_BORDER_COLOR = 34
        colorref = ctypes.c_int(0x00301E15)
        dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(colorref), ctypes.sizeof(colorref))

        # DWMWA_CAPTION_COLOR = 35
        caption = ctypes.c_int(0x001C1412)
        dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption), ctypes.sizeof(caption))
    except Exception:
        pass


def _poll_apply_dwm(window_title: str, max_wait: float = 6.0) -> None:
    deadline = time.time() + max_wait
    while time.time() < deadline:
        try:
            import ctypes
            hwnd = ctypes.windll.user32.FindWindowW(None, window_title)
            if hwnd:
                apply_dwm_dark(window_title)
                return
        except Exception:
            pass
        time.sleep(0.15)


# ══════════════════════════════════════════════════════════════
#  Taskbar icon via WM_SETICON
# ══════════════════════════════════════════════════════════════
def _apply_taskbar_icon(hwnd: int) -> None:
    if os.name != "nt" or not APP_ICON.is_file():
        return
    try:
        import ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SendMessageW.argtypes = (
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
        )
        user32.SendMessageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = (
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
            ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        )
        user32.LoadImageW.restype = ctypes.c_void_p

        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x00000010
        WM_SETICON = 0x0080
        ICON_SMALL, ICON_BIG = 0, 1

        cx_small = user32.GetSystemMetrics(49)
        cy_small = user32.GetSystemMetrics(50)
        cx_big = user32.GetSystemMetrics(11)
        cy_big = user32.GetSystemMetrics(12)

        icon_path = str(APP_ICON)
        hicon_big = user32.LoadImageW(None, icon_path, IMAGE_ICON, cx_big, cy_big, LR_LOADFROMFILE)
        hicon_small = user32.LoadImageW(None, icon_path, IMAGE_ICON, cx_small, cy_small, LR_LOADFROMFILE)

        if hicon_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
        if hicon_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
    except Exception:
        pass


def _poll_taskbar_icon(window_title: str, max_wait: float = 8.0) -> None:
    deadline = time.time() + max_wait
    while time.time() < deadline:
        try:
            import ctypes
            hwnd = ctypes.windll.user32.FindWindowW(None, window_title)
            if hwnd:
                _apply_taskbar_icon(hwnd)
                return
        except Exception:
            pass
        time.sleep(0.15)


# ══════════════════════════════════════════════════════════════
#  Config helpers
# ══════════════════════════════════════════════════════════════
def _read_cfg():
    appdata = Path(os.environ.get("APPDATA") or Path.home())
    for path in (
        appdata / "DarkMullingSystem" / "config.json",
        appdata / "CricketPanel" / "config.json",
        APP_DIR / "config.json",
    ):
        try:
            return json.loads(path.read_text())
        except Exception:
            continue
    return {}


def _local_relay_port(cfg: dict) -> int | None:
    relay_url = str(cfg.get("relay_url") or "").strip()
    if not relay_url:
        return None
    try:
        parsed = urlsplit(relay_url)
        port = parsed.port
    except ValueError as error:
        raise RuntimeError("Invalid relay_url in config.json") from error
    if parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        return None
    return port or (443 if parsed.scheme == "wss" else 80)


def _relay_health(port: int) -> bool:
    import httpx
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.0)
    except httpx.ConnectError:
        return False
    if response.status_code != 200:
        raise RuntimeError(
            f"Local relay port {port} is responding with HTTP {response.status_code}"
        )
    return True


def start_local_relay_if_needed(cfg: dict) -> None:
    global _LOCAL_RELAY_SERVER, _LOCAL_RELAY_THREAD
    port = _local_relay_port(cfg)
    if port is None or _relay_health(port):
        return
    import uvicorn
    try:
        from dotenv import load_dotenv
    except ImportError as error:
        raise RuntimeError("python-dotenv is required to load local relay settings") from error
    load_dotenv(APP_DIR / ".env", override=False)
    os.environ["ES_PUSH_ENABLED"] = "0"
    _LOCAL_RELAY_SERVER = uvicorn.Server(
        uvicorn.Config("server:app", host="127.0.0.1", port=port,
                       log_level="warning", access_log=False)
    )
    _LOCAL_RELAY_THREAD = threading.Thread(
        target=_LOCAL_RELAY_SERVER.run, name="local-relay", daemon=True,
    )
    _LOCAL_RELAY_THREAD.start()
    deadline = time.time() + 30.0
    while time.time() < deadline:
        if _LOCAL_RELAY_THREAD is None or not _LOCAL_RELAY_THREAD.is_alive():
            stop_local_relay()
            raise RuntimeError("Local relay failed to start")
        if _relay_health(port):
            return
        time.sleep(0.2)
    stop_local_relay()
    raise RuntimeError("Local relay did not become ready within 30s")


def stop_local_relay() -> None:
    global _LOCAL_RELAY_SERVER, _LOCAL_RELAY_THREAD
    if _LOCAL_RELAY_SERVER is not None:
        _LOCAL_RELAY_SERVER.should_exit = True
    if _LOCAL_RELAY_THREAD is not None:
        _LOCAL_RELAY_THREAD.join(timeout=10.0)
    _LOCAL_RELAY_SERVER = None
    _LOCAL_RELAY_THREAD = None


def wait_until_up(port: int, timeout: float = 20.0) -> bool:
    import httpx
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            r = httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.0)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


# ══════════════════════════════════════════════════════════════
#  Splash
# ══════════════════════════════════════════════════════════════
def show_splash() -> tk.Tk | None:
    try:
        root = tk.Tk()
        root.title("Dark Mulling System")
        if APP_ICON.is_file():
            try:
                root.iconbitmap(str(APP_ICON))
            except Exception:
                pass
        root.overrideredirect(True)
        root.configure(bg="#12141c")
        w, h = 380, 180
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
        frame = tk.Frame(root, bg="#12141c", highlightthickness=1, highlightbackground="#17f0e0")
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text="DARK MULLING SYSTEM", font=("Segoe UI", 14, "bold"),
                 fg="#17f0e0", bg="#12141c").pack(pady=(36, 8))
        tk.Label(frame, text="Starting local services…", font=("Segoe UI", 9),
                 fg="#94a3b8", bg="#12141c").pack()
        root.update()
        return root
    except Exception:
        return None


def show_error(error: BaseException) -> None:
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror("Dark Mulling System", str(error))
    root.destroy()


def set_window_icon(window) -> None:
    if os.name != "nt" or not APP_ICON.is_file():
        return
    try:
        import clr
        clr.AddReference("System.Drawing")
        from System import Action
        from System.Drawing import Icon

        def apply_icon() -> None:
            try:
                window.native.Icon = Icon(str(APP_ICON))
            except Exception:
                pass

        window.native.Invoke(Action(apply_icon))
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════
#  Main
# ══════════════════════════════════════════════════════════════
def main():
    if not acquire_single_instance():
        return
    set_windows_app_id()

    # ── Self-check (critical failure blocks start) ──
    critical, warnings = _self_check()
    if critical:
        detail = "\n\n".join(f"• {c}" for c in critical)
        show_error(RuntimeError(
            f"Dark Mulling System cannot start:\n\n{detail}\n\n"
            "Please reinstall the app, or run:\n"
            "  pip install -r requirements.txt"
        ))
        return
    _log_warnings(warnings)

    cfg = _read_cfg()
    port = int(cfg.get("local_port", 5000))
    cdp_port = int(os.environ.get("PLAYWRIGHT_CDP_PORT", "9222"))

    # winloop — faster asyncio on Windows
    try:
        import winloop  # noqa: F401
        winloop.install()
    except ImportError:
        pass

    splash = show_splash()
    try:
        start_local_relay_if_needed(cfg)
        os.environ["PLAYWRIGHT_CDP_URL"] = f"http://127.0.0.1:{cdp_port}"
        os.environ.setdefault("PYTHONUNBUFFERED", "1")

        import uvicorn
        threading.Thread(
            target=uvicorn.run,
            args=("main:app",),
            kwargs={"host": "127.0.0.1", "port": port,
                    "access_log": False, "log_level": "warning"},
            daemon=True,
        ).start()

        if not wait_until_up(port):
            raise RuntimeError("main.py failed to start")

        if splash is not None:
            try:
                splash.destroy()
            except Exception:
                pass

        import webview
        window = webview.create_window(
            title="Dark Mulling System",
            url=f"http://127.0.0.1:{port}/",
            width=1440, height=900,
            min_size=(1100, 700),
            maximized=True,
            text_select=False,
            confirm_close=True,
            background_color="#12141c",
        )

        def on_closing() -> None:
            try:
                from clicker_manager import stop_all as stop_all_clickers
                import main as app_server
                stop_all_clickers()
                app_server.stop_all_browser_hosts()
            except Exception:
                pass

        window.events.shown += set_window_icon
        window.events.shown += lambda: threading.Thread(
            target=_poll_apply_dwm, args=("Dark Mulling System",), daemon=True,
        ).start()
        window.events.shown += lambda: threading.Thread(
            target=_poll_taskbar_icon, args=("Dark Mulling System",), daemon=True,
        ).start()
        window.events.closing += on_closing

        webview.start(gui="edgechromium", debug=bool(os.environ.get("DMS_DEBUG")))
    finally:
        if splash is not None:
            try:
                splash.destroy()
            except Exception:
                pass
        stop_local_relay()


if __name__ == "__main__":
    # --verify flag: print self-check report without launching
    if "--verify" in sys.argv:
        critical, warnings = _self_check()
        print("Dark Mulling System — Self-check report")
        print(f"  Critical failures: {len(critical)}")
        for c in critical:
            print(f"    ✗ {c}")
        print(f"  Warnings: {len(warnings)}")
        for w in warnings:
            print(f"    ⚠ {w}")
        sys.exit(0 if not critical else 1)

    try:
        main()
    except Exception as error:
        show_error(error)