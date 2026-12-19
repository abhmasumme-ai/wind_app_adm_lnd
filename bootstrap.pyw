"""
bootstrap.pyw - prepares the local environment without a console window.

Self-verifying installer:
  * Pre-flight check — fails fast on Python 3.16+ / 32-bit / old versions.
  * Post-install verify — imports every critical dependency to confirm pip worked.
  * Saves non-critical warnings to .venv/.install_warnings.json for later display.
"""
import json
import os
import queue
import struct
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk


APP_DIR = Path(__file__).resolve().parent
VENV_DIR = APP_DIR / ".venv"
VENV_PYTHON = VENV_DIR / "Scripts" / "python.exe"
WARN_FILE = VENV_DIR / ".install_warnings.json"
APP_ICON = APP_DIR / "app_icon.ico"
if not APP_ICON.is_file():
    APP_ICON = APP_DIR / "installer" / "app_icon.ico"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class BootstrapWindow:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Dark Mulling System")
        if APP_ICON.is_file():
            self.root.iconbitmap(str(APP_ICON))
        self.root.geometry("450x160")
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.root.destroy)

        frame = ttk.Frame(self.root, padding=24)
        frame.pack(fill="both", expand=True)
        self.title = ttk.Label(
            frame,
            text="Preparing Dark Mulling System...",
            font=("Segoe UI", 12, "bold"),
        )
        self.title.pack(anchor="w")
        self.status = ttk.Label(frame, text="Checking local environment...")
        self.status.pack(anchor="w", pady=(12, 6))
        self.progress = ttk.Progressbar(
            frame,
            maximum=100,
            mode="determinate",
            length=400,
        )
        self.progress.pack(fill="x")
        self.percent = ttk.Label(frame, text="0%")
        self.percent.pack(anchor="e", pady=(6, 0))

        self.messages = queue.Queue()
        self.root.after(100, self._poll_messages)
        threading.Thread(target=self._prepare, daemon=True).start()

    def _set_progress(self, value: int, status: str) -> None:
        value = max(0, min(100, int(value)))
        self.messages.put(("progress", value, status))

    def _poll_messages(self) -> None:
        try:
            while True:
                message = self.messages.get_nowait()
                kind = message[0]
                if kind == "progress":
                    _, value, status = message
                    self.progress["value"] = value
                    self.percent["text"] = f"{value}%"
                    self.status["text"] = status
                elif kind == "error":
                    messagebox.showerror("Dark Mulling System", message[1])
                    self.root.destroy()
                    return
                elif kind == "done":
                    self.root.destroy()
                    return
        except queue.Empty:
            pass
        self.root.after(100, self._poll_messages)

    def _child_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
        return env

    def _run_checked(self, command: list[str], status: str, start: int, end: int) -> str:
        self._set_progress(start, status)
        process = subprocess.Popen(
            command,
            cwd=APP_DIR,
            env=self._child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=NO_WINDOW,
        )
        output = []
        assert process.stdout is not None
        for line in process.stdout:
            output.append(line)
            text = line.strip()
            if text:
                self._set_progress(start, f"{status} {text[:72]}")
        exit_code = process.wait()
        if exit_code != 0:
            detail = "".join(output[-30:])
            raise RuntimeError(
                f"Command failed ({exit_code}): {' '.join(command)}\n{detail}".strip()
            )
        self._set_progress(end, status)
        return "".join(output)

    # ─────────────────────────────────────────────────────────
    # ① Pre-flight: fail fast before venv/pip if Python incompatible
    # ─────────────────────────────────────────────────────────
    def _check_python_compat(self) -> None:
        major, minor = sys.version_info[:2]

        if major < 3 or (major == 3 and minor < 10):
            raise RuntimeError(
                f"Python {major}.{minor} detected, but Python 3.10+ is required.\n\n"
                "Download Python 3.11 (recommended):\n"
                "https://www.python.org/downloads/release/python-3119/"
            )

        if (major, minor) >= (3, 16):
            raise RuntimeError(
                f"Python {major}.{minor} has not been validated yet.\n\n"
                "Use Python 3.10 through 3.15. Python 3.15.2 is tested; "
                "Python 3.13 and 3.14 have not been independently tested."
            )

        if struct.calcsize("P") * 8 == 32:
            raise RuntimeError(
                "32-bit Python detected.\n\n"
                "Dark Mulling System requires 64-bit Python.\n"
                "Download the 64-bit installer from python.org"
            )

    def _install_requirements(self) -> None:
        requirements = (APP_DIR / "requirements.txt").read_text(
            encoding="utf-8"
        ).splitlines()
        requirement_count = sum(
            1 for line in requirements if line.strip() and not line.lstrip().startswith("#")
        )
        requirement_count = max(1, requirement_count)
        self._set_progress(10, "Installing Python requirements...")

        process = subprocess.Popen(
            [
                str(VENV_PYTHON),
                "-m",
                "pip",
                "install",
                "-r",
                "requirements.txt",
                "--disable-pip-version-check",
                "--progress-bar",
                "on",
                "--timeout",
                "120",
                "--retries",
                "3",
            ],
            cwd=APP_DIR,
            env=self._child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=NO_WINDOW,
        )
        output = []
        seen = 0
        assert process.stdout is not None
        for line in process.stdout:
            output.append(line)
            text = line.strip()
            if text.startswith(("Collecting ", "Requirement already satisfied:")):
                seen += 1
                value = 10 + int(70 * min(seen / requirement_count, 1))
                self._set_progress(value, f"Installing requirements ({seen}/{requirement_count})...")
            elif "Installing collected packages" in text:
                self._set_progress(72, "Installing collected packages...")
            elif "Successfully installed" in text:
                self._set_progress(80, "Requirements installed.")
        exit_code = process.wait()
        if exit_code != 0:
            detail = "".join(output[-30:])
            raise RuntimeError(f"Requirements install failed ({exit_code}).\n{detail}".strip())
        self._set_progress(80, "Requirements installed.")

    # ─────────────────────────────────────────────────────────
    # ② Post-install: actually import every dependency
    # ─────────────────────────────────────────────────────────
    def _verify_after_install(self) -> dict:
        checks = [
            # (name, code, is_critical)
            ("pywebview",   "import webview",                                    True),
            (
                "pythonnet",
                "import clr; clr.AddReference('System.Drawing'); "
                "from System import Action; from System.Drawing import Icon",
                False,
            ),
            ("fastapi",     "import fastapi",                                    True),
            ("uvicorn",     "import uvicorn",                                    True),
            ("httpx",       "import httpx",                                      True),
            ("websockets",  "import websockets",                                 True),
            ("playwright",  "from playwright.sync_api import sync_playwright",   True),
            ("winloop",     "import winloop",                                    False),
            ("orjson",      "import orjson",                                     False),
        ]
        critical_failures = []
        warnings = []

        for name, code, is_critical in checks:
            self._set_progress(96, f"Verifying {name}...")
            try:
                result = subprocess.run(
                    [str(VENV_PYTHON), "-c", code],
                    cwd=APP_DIR,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    creationflags=NO_WINDOW,
                    env=self._child_env(),
                )
            except subprocess.TimeoutExpired:
                if is_critical:
                    critical_failures.append(f"{name}: import timed out")
                else:
                    warnings.append(f"{name}: import timed out")
                continue

            if result.returncode != 0:
                err = (result.stderr or result.stdout or "unknown error").strip()
                err = err.splitlines()[-1] if err else "import failed"
                if is_critical:
                    critical_failures.append(f"{name}: {err}")
                else:
                    warnings.append(f"{name}: {err}")

        # Playwright Chromium binary check
        import glob
        localappdata = os.environ.get("LOCALAPPDATA", "")
        if localappdata:
            pattern = os.path.join(
                localappdata, "ms-playwright", "chromium-*", "chrome-win*", "chrome.exe"
            )
            if not glob.glob(pattern):
                critical_failures.append(
                    "Playwright Chromium browser missing — clickers won't work"
                )

        return {"critical": critical_failures, "warnings": warnings}

    def _save_warnings(self, warnings: list[str]) -> None:
        try:
            WARN_FILE.parent.mkdir(parents=True, exist_ok=True)
            WARN_FILE.write_text(
                json.dumps({"warnings": warnings}, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _prepare(self) -> None:
        try:
            # ── ① Pre-flight: fail BEFORE downloading 500MB ──
            self._set_progress(2, "Checking Python compatibility...")
            self._check_python_compat()

            if not VENV_PYTHON.is_file():
                self._run_checked(
                    [sys.executable, "-m", "venv", str(VENV_DIR)],
                    "Creating local environment...",
                    5,
                    10,
                )
            else:
                self._set_progress(10, "Local environment found.")

            self._install_requirements()

            self._run_checked(
                [str(VENV_PYTHON), "-m", "playwright", "install", "chromium"],
                "Installing Chromium...",
                80,
                92,
            )

            # ── ② Post-install verify ──
            self._set_progress(95, "Verifying installation...")
            results = self._verify_after_install()

            if results["critical"]:
                msg = "Installation verification failed:\n\n"
                for c in results["critical"]:
                    msg += f"✗ {c}\n\n"
                msg += (
                    "Please reinstall the app.\n\n"
                    f"If the problem persists, share:\n{WARN_FILE}"
                )
                raise RuntimeError(msg)

            if results["warnings"]:
                self._save_warnings(results["warnings"])

            self._set_progress(98, "Starting Dark Mulling System...")
            subprocess.Popen(
                [str(VENV_PYTHON), "desktop.py"],
                cwd=APP_DIR,
                env=self._child_env(),
                creationflags=NO_WINDOW,
            )
            self._set_progress(100, "Dark Mulling System started.")
            self.messages.put(("done",))
        except Exception as exc:
            self.messages.put(("error", str(exc)))


def main() -> None:
    app = BootstrapWindow()
    app.root.mainloop()


if __name__ == "__main__":
    main()