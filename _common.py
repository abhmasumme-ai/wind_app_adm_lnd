"""
_common.py — shared bootstrap for every clicker.
"""
import json
import math
import os
import queue
import sys
import threading
import time
from typing import Callable
import urllib.request


_REPORT_QUEUE = queue.Queue(maxsize=256)
_REPORT_LOCK = threading.Lock()
_REPORT_THREAD = None
_CLICKER_PAUSED = threading.Event()
_CLICKER_RESUME = threading.Event()
_CLICK_ACTION_LOCK = threading.Lock()
if os.environ.get("CLICKER_START_PAUSED") == "1":
    _CLICKER_PAUSED.set()
else:
    _CLICKER_RESUME.set()
_GUARD_QUEUE = queue.Queue(maxsize=256)
_GUARD_THREAD = None
_GUARD_THREAD_LOCK = threading.Lock()
_GUARD_WARNING_LOCK = threading.Lock()
_GUARD_WARNING_LAST: dict[tuple[str, str, str], float] = {}


def is_clicker_paused() -> bool:
    return _CLICKER_PAUSED.is_set()


def set_clicker_paused(paused: bool) -> None:
    if paused:
        _CLICKER_PAUSED.set()
        _CLICKER_RESUME.clear()
        with _CLICK_ACTION_LOCK:
            pass
    else:
        _CLICKER_PAUSED.clear()
        _CLICKER_RESUME.set()


def wait_if_clicker_paused(stop_event: threading.Event) -> bool:
    while not _CLICKER_RESUME.wait(timeout=0.1):
        if stop_event.is_set():
            return False
    return not stop_event.is_set()


def click_when_resumed(
    stop_event: threading.Event,
    action: Callable[[], None],
) -> bool:
    while wait_if_clicker_paused(stop_event):
        with _CLICK_ACTION_LOCK:
            if _CLICKER_PAUSED.is_set():
                continue
            action()
            return True
    return False


def create_clicker_context(playwright, cdp_url: str):
    browser = playwright.chromium.connect_over_cdp(cdp_url)
    if not browser.contexts:
        raise RuntimeError("The shared Playwright browser has no context available.")
    return browser, browser.contexts[0], False


def get_clicker_page(context):
    for page in context.pages:
        if not page.is_closed():
            return page
    return context.new_page()


def close_clicker_context(page, context, owns_context: bool) -> None:
    try:
        if owns_context:
            browser = context.browser
            if browser is not None:
                browser.close()
            else:
                context.close()
    except Exception as e:
        print(f"[BROWSER] context cleanup failed: {e!r}", flush=True)


def _guard_warning(key: tuple[str, str, str], message: str) -> None:
    now = time.monotonic()
    with _GUARD_WARNING_LOCK:
        if now - _GUARD_WARNING_LAST.get(key, 0.0) < 5:
            return
        _GUARD_WARNING_LAST[key] = now
    print(f"[GUARD] WARNING: {message}", flush=True)


def _guard_observer_worker() -> None:
    while True:
        url, payload, headers = _GUARD_QUEUE.get()
        kind = str(payload["type"])
        match_key = str(payload["match_key"])
        warning_key = (kind, match_key, "observer")
        try:
            request = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=1.5) as response:
                result = json.loads(response.read().decode("utf-8"))
            if not isinstance(result, dict):
                _guard_warning(
                    warning_key,
                    "invalid observer response; the click already executed.",
                )
            elif result.get("warning"):
                used = result.get("used", "?")
                limit = result.get("limit", "?")
                reason = result["warning"]
                if reason == "match_mismatch":
                    detail = "active match mismatch"
                elif reason == "limit_reached":
                    detail = f"match limit reached ({used}/{limit})"
                elif reason == "limit_exceeded":
                    detail = f"match limit exceeded ({used}/{limit})"
                else:
                    detail = str(reason)
                _guard_warning(
                    warning_key,
                    f"{detail}; the click already executed (warning-only mode).",
                )
            elif result.get("observed") is not True:
                _guard_warning(
                    warning_key,
                    "observer did not confirm the click; the click already executed.",
                )
        except Exception as e:
            _guard_warning(
                warning_key,
                f"observation failed after the click: {e!r}",
            )
        finally:
            _GUARD_QUEUE.task_done()


def observe_click(kind: str) -> None:
    url = os.environ.get("CLICKER_GUARD_URL", "").strip()
    match_key = os.environ.get("CLICKER_MATCH_ID", "").strip()
    warning_key = (kind, match_key, "observer")
    if not url:
        _guard_warning(warning_key, "observer is not configured; the click already executed.")
        return
    if not match_key:
        _guard_warning(warning_key, "match key missing; the click already executed.")
        return

    headers = {"Content-Type": "application/json"}
    auth_token = os.environ.get("CLICKER_AUTH_TOKEN", "").strip()
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    payload = {"type": kind, "match_key": match_key}
    try:
        _GUARD_QUEUE.put_nowait((url, payload, headers))
    except queue.Full:
        _guard_warning(
            (kind, match_key, "queue-full"),
            "observer queue is full; the click already executed and was not checked.",
        )
        return

    global _GUARD_THREAD
    with _GUARD_THREAD_LOCK:
        if _GUARD_THREAD is None or not _GUARD_THREAD.is_alive():
            _GUARD_THREAD = threading.Thread(
                target=_guard_observer_worker,
                name="clicker-guard-observer",
                daemon=True,
            )
            _GUARD_THREAD.start()


def _report_worker(url: str) -> None:
    while True:
        payload = _REPORT_QUEUE.get()
        try:
            data = json.dumps(payload).encode("utf-8")
            headers = {"Content-Type": "application/json"}
            auth_token = os.environ.get("CLICKER_AUTH_TOKEN", "").strip()
            if auth_token:
                headers["Authorization"] = f"Bearer {auth_token}"
            request = urllib.request.Request(
                url,
                data=data,
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=1) as response:
                if response.status >= 400:
                    print(f"[METRICS] report failed: HTTP {response.status}", flush=True)
        except Exception as e:
            print(f"[METRICS] report failed: {e!r}", flush=True)
        finally:
            _REPORT_QUEUE.task_done()


def _queue_report(payload: dict) -> None:
    url = os.environ.get("CLICKER_REPORT_URL", "").strip()
    if not url:
        return

    try:
        _REPORT_QUEUE.put_nowait(payload)
    except queue.Full:
        print("[METRICS] report queue full; click metric dropped", flush=True)
        return

    global _REPORT_THREAD
    with _REPORT_LOCK:
        if _REPORT_THREAD is None or not _REPORT_THREAD.is_alive():
            _REPORT_THREAD = threading.Thread(
                target=_report_worker,
                args=(url,),
                name="clicker-metrics",
                daemon=True,
            )
            _REPORT_THREAD.start()


def report_click(kind: str, duration_ms: int, run=None, ring_key: str | None = None) -> None:
    payload = {
        "type": kind,
        "duration_ms": max(0, int(duration_ms)),
        "match_key": os.environ.get("CLICKER_MATCH_ID", ""),
    }
    if run is not None:
        payload["run"] = str(run)
    if ring_key is not None:
        payload["ring_key"] = ring_key
    _queue_report(payload)


def report_server_latency(kind: str, server_ts_ms) -> None:
    if isinstance(server_ts_ms, bool) or not isinstance(server_ts_ms, (int, float)):
        return
    try:
        server_ts_ms = float(server_ts_ms)
    except OverflowError:
        return
    if not math.isfinite(server_ts_ms):
        return
    payload = {
        "type": kind,
        "server_latency_ms": max(0, round(time.time() * 1000 - server_ts_ms)),
        "match_key": os.environ.get("CLICKER_MATCH_ID", ""),
    }
    _queue_report(payload)


def get_clicker_viewport_size(page) -> tuple[int, int]:
    """Return the usable page area inside the fixed-size browser window."""
    size = page.evaluate("() => ({width: window.innerWidth, height: window.innerHeight})")
    width, height = size["width"], size["height"]
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        raise RuntimeError(f"Invalid clicker viewport size: {size!r}")
    return width, height


def safe_input(prompt: str, default: str = "") -> str:
    """input() that NEVER hangs in subprocess mode."""
    if os.environ.get("CLICKER_NO_PROMPT") == "1":
        return default
    try:
        if not sys.stdin or not sys.stdin.isatty():
            return default
    except Exception:
        return default
    try:
        val = input(prompt).strip()
        return val or default
    except (EOFError, KeyboardInterrupt, OSError):
        return default


async def send_watch(ws, match_id: str):
    """Send proper JSON watch message to relay."""
    try:
        await ws.send(json.dumps({"type": "watch", "key": str(match_id)}))
        print(f"[WS] watch sent → {match_id}", flush=True)
    except Exception as e:
        print(f"[WS] watch send failed: {e!r}", flush=True)