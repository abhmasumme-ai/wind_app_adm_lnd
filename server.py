"""
server.py — Cricket Control Panel relay (VPS-side)
v2 — bugfixes:
  [CRIT] xball + batsman_out passthrough in ball_event
  [CRIT] hash-only auth works (sha256 index)
  [HIGH] match_key validation (no path injection)
  [HIGH] session memory leak fixed
  [HIGH] token scrubbing in all logs
  [MED]  accept-then-close, stale panel re-check, api_match age check
  [MED]  dispatch backlog drop now warns (rate-limited)
"""
import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import logging.handlers
import os
import re
import secrets
import smtplib
import ssl
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from email.message import EmailMessage
from pathlib import Path

import httpx
import websockets
from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from urllib.parse import urlsplit

from auth_store import (
    ActivePlanDeviceRequiredError,
    AuthStore,
    DEFAULT_LANDING_CONTENT,
    DeviceLimitExceededError,
    DeviceMacMismatchError,
    LANDING_BRAND_LOGOS,
    SERVICE_KEY_CATEGORIES as SERVICE_KEY_CATEGORY_LABELS,
    SERVICE_PLAN_MONTHS,
    SERVICE_PLAN_PRICES_USD,
    SUBSCRIPTION_PLAN_DAYS,
    normalize_device_mac,
)
from entity_stream import normalize_upstream, slim_match

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    import uvloop
    uvloop.install()
except ImportError:
    pass

try:
    import orjson as _orjson
except ImportError:
    _orjson = None


def _dumps(obj) -> str:
    if _orjson is not None:
        try:
            return _orjson.dumps(obj).decode("utf-8")
        except Exception:
            pass
    return json.dumps(obj, separators=(",", ":"), default=str)


# ═══════════════════════════════════════════════════════════
#  CONFIG
# ═══════════════════════════════════════════════════════════
log = logging.getLogger("relay")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def _is_windows_proactor_peer_reset(context):
    if os.name != "nt":
        return False
    exception = context.get("exception")
    handle = context.get("handle")
    callback = getattr(handle, "_callback", None)
    return (
        isinstance(exception, ConnectionResetError)
        and getattr(exception, "winerror", None) == 10054
        and getattr(callback, "__name__", None) == "_call_connection_lost"
        and getattr(callback, "__module__", None) == "asyncio.proactor_events"
    )


_ES_TOKEN = os.environ.get("ES_TOKEN", "").strip()
PUSH_TOKEN = os.environ.get("ES_PUSH_TOKEN", "").strip() or _ES_TOKEN
REST_TOKEN = os.environ.get("ES_REST_TOKEN", "").strip() or _ES_TOKEN
PUSH_ENABLED = os.environ.get("ES_PUSH_ENABLED", "0").strip().lower() not in (
    "0", "false", "no", "off",
)
PUSH_URL   = os.environ.get("ES_PUSH_URL", "ws://webhook.entitysport.com:8087/connect")

_REST_RAW  = os.environ.get("ES_REST_BASE", "https://restapi.entitysport.com/v2").strip()
REST_BASE  = _REST_RAW.split("?")[0].rstrip("/")
REST_BASE  = re.sub(r"/matches/?$", "", REST_BASE).rstrip("/")

APP_ENV = os.environ.get("APP_ENV", "development").strip().lower()
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8443"))
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_SECURITY = os.environ.get("SMTP_SECURITY", "starttls").strip().lower()
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip()

USERS_FILE = Path(os.environ.get("USERS_FILE", "users.json"))
ALLOWED_ORIGINS = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
SERVICE_KEY_CATEGORIES = {"delivery", "wicket", "batsman"}
MAX_PAYMENT_IMAGE_BYTES = 3 * 1024 * 1024
MAX_PAYMENT_REQUEST_BYTES = 4_300_000
MAX_LANDING_CONTENT_BYTES = 8 * 1024 * 1024
MAX_LANDING_IMAGE_BYTES = 5 * 1024 * 1024
MAX_LANDING_VIDEO_BYTES = 100 * 1024 * 1024
BASE_DIR = Path(__file__).resolve().parent
LANDING_MEDIA_DIR = Path(
    os.environ.get("LANDING_MEDIA_DIR") or str(BASE_DIR / "landing_media")
)
BRAND_ASSETS_DIR = BASE_DIR / "brand_assets"
BRAND_ASSET_FILENAMES = frozenset(
    url.rsplit("/", 1)[-1] for url in LANDING_BRAND_LOGOS.values()
)
RELAY_LOG_DIR = Path(
    os.environ.get("RELAY_LOG_DIR", str(BASE_DIR / "logs"))
)
RELAY_LOG_FILE = RELAY_LOG_DIR / "relay.log"
RELAY_LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
if os.name == "posix":
    RELAY_LOG_DIR.chmod(0o700)
_relay_file_handler = logging.handlers.RotatingFileHandler(
    RELAY_LOG_FILE,
    maxBytes=2 * 1024 * 1024,
    backupCount=3,
    encoding="utf-8",
)
_relay_file_handler.setFormatter(
    logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
)
logging.getLogger().addHandler(_relay_file_handler)
LANDING_PAGE = BASE_DIR / "landing.html"
LANDING_CSS = BASE_DIR / "landing.css"
LANDING_JS = BASE_DIR / "landing.js"
LANDING_LOGO = BASE_DIR / "landing-logo.png"
COMPANY_LOGO_MARK = BASE_DIR / "company-logo-mark.svg"
ADMIN_PAGE = BASE_DIR / "admin.html"
ADMIN_CSS = BASE_DIR / "admin.css"
ADMIN_JS = BASE_DIR / "admin.js"
APP_INSTALLER_FILE = Path(
    os.environ.get("APP_INSTALLER_FILE")
    or (BASE_DIR / "downloads" / "DarkMullingSystemSetup.exe")
)

STATUS_MAP = {1: "not_started", 2: "completed", 3: "started", 4: "cancelled"}

MAX_CACHE = 500
CACHE_FRESH_MS = 60_000
REST_REFRESH_S = 25
CONN_QUEUE_SIZE = 500
MAX_DISPATCH_TASKS = 1000
BACKLOG_WARN_INTERVAL_S = 10.0

# ── token scrubbing ────────────────────────────────────
_TOKEN_RE = re.compile(r"(token=)[^&\s'\"<>]+", re.I)


def _scrub(obj) -> str:
    """Strip ES tokens from any exception/log string."""
    s = str(obj)
    s = _TOKEN_RE.sub(r"\1<redacted>", s)
    for v in (PUSH_TOKEN, REST_TOKEN):
        if v and len(v) > 8:
            s = s.replace(v, "<redacted>")
    return s


# ── match key validation ──────────────────────────────
_KEY_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def _valid_match_key(k: str) -> bool:
    return bool(k and _KEY_RE.match(k))


# ═══════════════════════════════════════════════════════════
#  USER DB  — hash-only + legacy plaintext + key_hash index
# ═══════════════════════════════════════════════════════════
USERS: dict[str, dict] = {}
_HASH_INDEX: dict[str, str] = {}     # sha256hex -> USERS key
AUTH_STORE: AuthStore | None = None
_AUTH_WS_SESSIONS: dict[str, set[WebSocket]] = {}


def _rebuild_hash_index():
    global _HASH_INDEX
    idx: dict[str, str] = {}
    for uid, u in USERS.items():
        kh = u.get("key_hash")
        if not kh:
            continue
        algo, _, digest = kh.partition(":")
        if algo != "sha256" or not digest:
            continue
        idx[digest.strip().lower()] = uid
    _HASH_INDEX = idx


def _load_users():
    global USERS
    try:
        if USERS_FILE.exists():
            USERS = json.loads(USERS_FILE.read_text(encoding="utf-8"))
            log.info("loaded %d users from %s", len(USERS), USERS_FILE)
        else:
            USERS = {}
            log.warning(
                "users file not found: %s (legacy user-key authentication disabled)",
                USERS_FILE,
            )
    except Exception as e:
        USERS = {}
        log.error("users load error: %s", _scrub(e))
    _rebuild_hash_index()


def check_user_key(key: str) -> bool:
    """
    Supports 3 formats in users.json:

      1) {"usr_xxx": {"expires": 123}}                          ← plaintext
      2) {"usr_xxx": {"key_hash": "sha256:<hex>", "expires": 123}}  ← legacy hash
      3) {"cust_001": {"key_hash": "sha256:<hex>", "expires": 123}} ← hash-only (best)

    Format 3 is the only one where the file never contains the actual key.
    """
    if not key or not key.startswith("usr_"):
        return False
    now = time.time()

    # 1) hash-index lookup (hash-only entries)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    uid = _HASH_INDEX.get(digest)
    if uid:
        u = USERS.get(uid) or {}
        exp = u.get("expires")
        if exp and exp < now:
            return False
        return True

    # 2) legacy plaintext
    u = USERS.get(key)
    if not u:
        return False
    exp = u.get("expires")
    if exp and exp < now:
        return False
    kh = u.get("key_hash")
    if kh:
        algo, _, h = kh.partition(":")
        if algo != "sha256":
            return False
        if hashlib.sha256(key.encode("utf-8")).hexdigest() != h.strip().lower():
            return False
    return True


# ═══════════════════════════════════════════════════════════
#  STATE
# ═══════════════════════════════════════════════════════════
client = httpx.AsyncClient(timeout=15)

UP = {"connected": False, "msgs": 0, "last": 0.0}

LATEST_OBJ: "OrderedDict[str, dict]" = OrderedDict()
FIX: "OrderedDict[str, dict]" = OrderedDict()
_fix_pending: set[str] = set()
_dispatch_tasks: set[asyncio.Task] = set()
_last_backlog_warn_ts: float = 0.0

_rest = {
    "ts": 0.0, "rows": [], "last_error": "",
    "last_ok_ts": 0.0, "refreshing": False,
}
_rest_lock = asyncio.Lock()


def _lr_put(store: "OrderedDict[str, dict]", key: str, val: dict):
    store[key] = val
    store.move_to_end(key)
    while len(store) > MAX_CACHE:
        store.popitem(last=False)


def _lr_get(store: "OrderedDict[str, dict]", key: str):
    v = store.get(key)
    if v is not None:
        store.move_to_end(key)
    return v


def _schedule(coro_fn, *args):
    global _last_backlog_warn_ts
    if len(_dispatch_tasks) >= MAX_DISPATCH_TASKS:
        now = time.time()
        if now - _last_backlog_warn_ts >= BACKLOG_WARN_INTERVAL_S:
            _last_backlog_warn_ts = now
            log.warning(
                "dispatch backlog full (%d >= %d), dropping task — "
                "ball events may be missed",
                len(_dispatch_tasks), MAX_DISPATCH_TASKS,
            )
        return
    t = asyncio.create_task(coro_fn(*args))
    _dispatch_tasks.add(t)
    t.add_done_callback(_dispatch_tasks.discard)


# ═══════════════════════════════════════════════════════════
#  HELPERS
# ═══════════════════════════════════════════════════════════
def _i(v, d=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return d


def fixture_row(mi):
    ta, tb = mi.get("teama") or {}, mi.get("teamb") or {}
    return {
        "key": str(mi.get("match_id")),
        "title": mi.get("title") or mi.get("short_title") or "",
        "format": mi.get("format_str") or "",
        "status": STATUS_MAP.get(_i(mi.get("status")), "not_started"),
        "start_at": mi.get("timestamp_start"),
        "teams": {"a": {"name": ta.get("name")}, "b": {"name": tb.get("name")}},
    }


def _fresh(obj):
    d = dict(obj)
    d["_server_ts"] = time.time() * 1000
    d.pop("_lag_ms", None)
    return d


# ═══════════════════════════════════════════════════════════
#  REST POLLING  (scrubbed errors)
# ═══════════════════════════════════════════════════════════
async def _fetch_status(status: int, per_page: int):
    try:
        r = await client.get(
            f"{REST_BASE}/matches/",
            params={"status": status, "per_page": per_page, "paged": 1, "token": REST_TOKEN},
        )
        if not r.is_success:
            return {"status": status, "error": f"HTTP {r.status_code}", "rows": []}
        resp = r.json().get("response")
        if not isinstance(resp, dict):
            return {"status": status, "error": "unexpected response type", "rows": []}
        items = resp.get("items") or []
        rows = [fixture_row(i) for i in items if isinstance(i, dict) and i.get("match_id")]
        return {"status": status, "error": "", "rows": rows}
    except Exception as e:
        return {"status": status, "error": f"exception: {_scrub(e)}", "rows": []}


async def _do_rest_fetch():
    if not REST_TOKEN:
        return
    async with _rest_lock:
        if _rest["refreshing"]:
            return
        _rest["refreshing"] = True
        try:
            parts = await asyncio.gather(
                _fetch_status(3, 50),
                _fetch_status(1, 50),
                _fetch_status(2, 50),
                _fetch_status(4, 20),
            )
            errors = [_scrub(p["error"]) for p in parts if p["error"]]
            merged: dict[str, dict] = {}
            for p in parts:
                for row in p["rows"]:
                    if row["key"] not in merged:
                        merged[row["key"]] = row
            rows = list(merged.values())
            now = time.time()
            _rest["rows"] = rows
            _rest["ts"] = now
            if not errors:
                _rest["last_error"] = ""
                _rest["last_ok_ts"] = now
            else:
                _rest["last_error"] = "; ".join(errors)
                log.warning("REST partial failure: %s", _rest["last_error"])
            log.info("REST refresh: %d fixtures", len(rows))
        finally:
            _rest["refreshing"] = False


async def _fixture_refresh_loop():
    if not REST_TOKEN:
        log.warning("ES_REST_TOKEN missing — fixture limited to push only")
        return
    try:
        await _do_rest_fetch()
    except Exception as e:
        log.warning("initial REST fetch failed: %s", _scrub(e))
    while True:
        await asyncio.sleep(REST_REFRESH_S)
        try:
            await _do_rest_fetch()
        except Exception as e:
            log.warning("periodic REST fetch failed: %s", _scrub(e))


# ═══════════════════════════════════════════════════════════
#  FIX (push fallback metadata)
# ═══════════════════════════════════════════════════════════
def _create_stub_fix(mid: str):
    if mid in FIX:
        return
    _lr_put(FIX, mid, {
        "key": mid, "title": f"Match {mid}", "format": "",
        "status": "started", "start_at": None,
        "teams": {"a": {}, "b": {}},
    })


async def _fetch_fix_metadata(mid: str):
    try:
        if not REST_TOKEN:
            _create_stub_fix(mid)
            return
        r = await client.get(f"{REST_BASE}/matches/{mid}/info", params={"token": REST_TOKEN})
        if not r.is_success:
            _create_stub_fix(mid)
            return
        resp = r.json().get("response") or {}
        mi = resp.get("match_info") if isinstance(resp.get("match_info"), dict) else resp
        if isinstance(mi, dict) and mi.get("match_id"):
            _lr_put(FIX, mid, fixture_row(mi))
            log.info("FIX populated via REST: %s → %s", mid, FIX[mid].get("title"))
        else:
            _create_stub_fix(mid)
    except Exception as e:
        log.warning("FIX fetch %s failed: %s", mid, _scrub(e))
        _create_stub_fix(mid)
    finally:
        _fix_pending.discard(mid)


def _ensure_fix(mid: str):
    if mid in FIX:
        return
    if REST_TOKEN:
        if mid not in _fix_pending:
            _fix_pending.add(mid)
            _schedule(_fetch_fix_metadata, mid)
        return
    _create_stub_fix(mid)


# ═══════════════════════════════════════════════════════════
#  PER-USER SESSIONS  (with cleanup)
# ═══════════════════════════════════════════════════════════
class UserSession:
    def __init__(self, user_key: str):
        self.user_key = user_key
        self.panels: dict[WebSocket, str] = {}
        self.clickers: dict[WebSocket, str] = {}

    def panel_targets(self, mid: str) -> list[WebSocket]:
        return [ws for ws, w in self.panels.items() if w == mid]


_sessions: dict[str, UserSession] = {}


def _session(user_key: str) -> UserSession:
    s = _sessions.get(user_key)
    if s is None:
        s = UserSession(user_key)
        _sessions[user_key] = s
    return s


def _maybe_cleanup_session(token: str):
    sess = _sessions.get(token)
    if sess is not None and not sess.panels and not sess.clickers:
        _sessions.pop(token, None)


# ═══════════════════════════════════════════════════════════
#  DISPATCH  (per-panel stale re-check)
# ═══════════════════════════════════════════════════════════
async def _dispatch_event(mid: str, out: dict):
    txt = _dumps(out)
    for sess in list(_sessions.values()):
        for clicker, clicker_match in list(sess.clickers.items()):
            if clicker_match != mid:
                continue
            try:
                await clicker.send_text(txt)
            except Exception:
                sess.clickers.pop(clicker, None)
        targets = sess.panel_targets(mid)
        dead = []
        for p in targets:
            if sess.panels.get(p) != mid:
                continue
            try:
                await p.send_text(txt)
            except Exception:
                dead.append(p)
        for p in dead:
            sess.panels.pop(p, None)


async def _dispatch_match(mid: str, out: dict):
    txt = _dumps(out)
    for sess in list(_sessions.values()):
        targets = sess.panel_targets(mid)
        dead = []
        for p in targets:
            if sess.panels.get(p) != mid:
                continue
            try:
                await p.send_text(txt)
            except Exception:
                dead.append(p)
        for p in dead:
            sess.panels.pop(p, None)


# ═══════════════════════════════════════════════════════════
#  UPSTREAM  — xball + batsman_out passthrough
# ═══════════════════════════════════════════════════════════
def handle_upstream(raw):
    update = normalize_upstream(raw)
    if update is None:
        return
    mid = update["id"]
    match_info = update["match_info"]

    if match_info.get("match_id"):
        _lr_put(FIX, mid, fixture_row(match_info))
        _fix_pending.discard(mid)
    else:
        _ensure_fix(mid)

    if update["kind"] == "event":
        _schedule(_dispatch_event, mid, update["payload"])
        return

    _lr_put(LATEST_OBJ, mid, update["payload"])
    _schedule(_dispatch_match, mid, update["payload"])


async def upstream_loop():
    if not PUSH_TOKEN:
        log.warning("ES_PUSH_TOKEN missing — push disabled")
        return
    url = f"{PUSH_URL}?token={PUSH_TOKEN}"
    delay = 3
    while True:
        t0 = time.time()
        msgs0 = UP["msgs"]
        try:
            async with websockets.connect(url, ping_interval=None, max_size=None) as ws:
                UP["connected"] = True
                log.info("Entity push connected")
                async for raw in ws:
                    UP["msgs"] += 1
                    UP["last"] = time.time()
                    try:
                        handle_upstream(raw)
                    except Exception as e:
                        log.warning("push message skip: %s", _scrub(e))
                    await asyncio.sleep(0)
                log.warning("Entity push server close (code=%s)", ws.close_code)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("Entity push disconnected: %s", _scrub(e))
        UP["connected"] = False
        if time.time() - t0 > 30 or UP["msgs"] > msgs0:
            delay = 3
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)


# ═══════════════════════════════════════════════════════════
#  APP + LIFESPAN
# ═══════════════════════════════════════════════════════════
def _validate_deployment_config(database_url: str) -> None:
    if APP_ENV not in {"development", "production"}:
        raise RuntimeError("APP_ENV must be 'development' or 'production'")
    if APP_ENV != "production":
        return
    if not database_url:
        raise RuntimeError("DATABASE_URL is required in production")
    if not ALLOWED_ORIGINS or "*" in ALLOWED_ORIGINS:
        raise RuntimeError(
            "ALLOWED_ORIGINS must contain explicit trusted origins in production"
        )
    if not os.environ.get("SERVICE_KEY_ENCRYPTION_KEY", "").strip():
        raise RuntimeError("SERVICE_KEY_ENCRYPTION_KEY is required in production")
    email_error = _password_reset_email_config_error()
    if email_error:
        raise RuntimeError(email_error)


def _password_reset_email_config_error() -> str | None:
    if not SMTP_HOST or not SMTP_FROM:
        return "SMTP_HOST and SMTP_FROM are required for password reset"
    if not 1 <= SMTP_PORT <= 65535:
        return "SMTP_PORT must be between 1 and 65535"
    if SMTP_SECURITY not in {"starttls", "ssl"}:
        return "SMTP_SECURITY must be 'starttls' or 'ssl'"
    if bool(SMTP_USERNAME) != bool(SMTP_PASSWORD):
        return "SMTP_USERNAME and SMTP_PASSWORD must be set together"
    if "@" not in SMTP_FROM or any(char.isspace() for char in SMTP_FROM):
        return "SMTP_FROM must be a valid sender email address"
    return None


def _send_smtp_message(message: EmailMessage) -> None:
    context = ssl.create_default_context()
    if SMTP_SECURITY == "ssl":
        client = smtplib.SMTP_SSL(
            SMTP_HOST, SMTP_PORT, timeout=15, context=context
        )
    else:
        client = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15)
    with client:
        if SMTP_SECURITY == "starttls":
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
        if SMTP_USERNAME:
            client.login(SMTP_USERNAME, SMTP_PASSWORD)
        client.send_message(message)


def _send_password_reset_code_email(recipient: str, code: str) -> None:
    message = EmailMessage()
    message["Subject"] = "Your Spider X password reset code"
    message["From"] = SMTP_FROM
    message["To"] = recipient
    message.set_content(
        "Use this code on the Spider X landing page to reset your password:\n\n"
        f"{code}\n\n"
        "The code expires in 10 minutes. If you did not request this, ignore this email."
    )
    _send_smtp_message(message)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global AUTH_STORE
    loop = asyncio.get_running_loop()
    previous_exception_handler = loop.get_exception_handler()

    def handle_loop_exception(loop, context):
        if _is_windows_proactor_peer_reset(context):
            log.debug("Peer reset while closing a Windows Proactor connection")
            return
        if previous_exception_handler is not None:
            previous_exception_handler(loop, context)
        else:
            loop.default_exception_handler(context)

    _load_users()
    database_url = os.environ.get("DATABASE_URL", "").strip()
    _validate_deployment_config(database_url)
    if database_url:
        AUTH_STORE = await AuthStore.connect(database_url)
        await AUTH_STORE.seed_entity_push_token(PUSH_TOKEN)
        admin_values = (
            os.environ.get("BOOTSTRAP_ADMIN_USERNAME", "").strip(),
            os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip(),
            os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", ""),
        )
        if any(admin_values) and not all(admin_values):
            raise RuntimeError(
                "Set BOOTSTRAP_ADMIN_USERNAME, BOOTSTRAP_ADMIN_EMAIL, "
                "and BOOTSTRAP_ADMIN_PASSWORD together"
            )
        if all(admin_values):
            await AUTH_STORE.bootstrap_project_admin(*admin_values)
    else:
        log.warning("DATABASE_URL missing — username/password login disabled")
    if ALLOWED_ORIGINS == ["*"]:
        log.warning("CORS allow_origins=['*'] — set ALLOWED_ORIGINS in production")
    tasks = []
    if PUSH_TOKEN and PUSH_ENABLED:
        tasks.append(asyncio.create_task(upstream_loop()))
    elif PUSH_TOKEN:
        log.info("Entity push disabled on relay; desktop main owns the push connection")
    if REST_TOKEN:
        tasks.append(asyncio.create_task(_fixture_refresh_loop()))
    log.info("relay up | REST=%s | push=%s | users=%d | hashed=%d",
             bool(REST_TOKEN), bool(PUSH_TOKEN and PUSH_ENABLED), len(USERS), len(_HASH_INDEX))
    if os.name == "nt":
        loop.set_exception_handler(handle_loop_exception)
    try:
        yield
    finally:
        try:
            for t in tasks:
                t.cancel()
                try:
                    await t
                except BaseException:
                    pass
            for t in list(_dispatch_tasks):
                t.cancel()
            if _dispatch_tasks:
                await asyncio.gather(*_dispatch_tasks, return_exceptions=True)
            await client.aclose()
            if AUTH_STORE:
                await AUTH_STORE.close()
        finally:
            if os.name == "nt":
                loop.set_exception_handler(previous_exception_handler)


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _bearer_value(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    return authorization[7:].strip()


async def _auth_header(authorization: str | None) -> str:
    key = _bearer_value(authorization)
    if check_user_key(key):
        return key
    if AUTH_STORE:
        session = await AUTH_STORE.find_session(key)
        if session and (
            session["role"] != "project_admin"
            or session["client_type"] == "desktop"
        ):
            return f"app:{session['id']}"
    raise HTTPException(401, "invalid or expired session")


async def _require_session(
    authorization: str | None,
    *,
    allow_project_admin: bool = False,
) -> dict:
    token = _bearer_value(authorization)
    if AUTH_STORE is None:
        raise HTTPException(503, "database authentication is not configured")
    session = await AUTH_STORE.find_session(token)
    if session is None:
        raise HTTPException(401, "invalid or expired session")
    if session["role"] == "project_admin" and not allow_project_admin:
        raise HTTPException(403, "System Admin sessions cannot access app accounts")
    return dict(session)


async def _require_project_admin(authorization: str | None) -> dict:
    session = await _require_session(authorization, allow_project_admin=True)
    if session["role"] != "project_admin":
        raise HTTPException(403, "System Admin access required")
    return session


async def _limited_json_body(req: Request, max_bytes: int) -> dict:
    content_length = req.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > max_bytes:
                raise HTTPException(413, "request body is too large")
        except ValueError as error:
            raise HTTPException(400, "invalid Content-Length header") from error
    chunks = []
    total = 0
    async for chunk in req.stream():
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(413, "request body is too large")
        chunks.append(chunk)
    try:
        body = json.loads(b"".join(chunks))
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    return body


async def _limited_raw_body(req: Request, max_bytes: int) -> bytes:
    content_length = req.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > max_bytes:
                raise HTTPException(413, "uploaded file is too large")
        except ValueError as error:
            raise HTTPException(400, "invalid Content-Length header") from error
    chunks = []
    total = 0
    async for chunk in req.stream():
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(413, "uploaded file is too large")
        chunks.append(chunk)
    if not chunks:
        raise HTTPException(400, "uploaded file is empty")
    return b"".join(chunks)


def _decode_image_data_url(
    value: object,
    *,
    max_bytes: int,
    label: str,
) -> tuple[str, bytes]:
    if not isinstance(value, str) or len(value) > max_bytes * 4 // 3 + 256:
        raise HTTPException(400, f"{label} must be an image no larger than 3 MB")
    match = re.fullmatch(
        r"data:(image/(?:jpeg|png|webp));base64,([A-Za-z0-9+/]+={0,2})",
        value,
    )
    if match is None:
        raise HTTPException(400, f"{label} must be JPEG, PNG, or WebP")
    try:
        image_bytes = base64.b64decode(match.group(2), validate=True)
    except (ValueError, binascii.Error) as error:
        raise HTTPException(400, f"invalid {label} encoding") from error
    if not image_bytes or len(image_bytes) > max_bytes:
        raise HTTPException(400, f"{label} must be an image no larger than 3 MB")
    mime_type = match.group(1)
    valid_signature = (
        mime_type == "image/jpeg" and image_bytes.startswith(b"\xff\xd8\xff")
        or mime_type == "image/png" and image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
        or mime_type == "image/webp"
        and image_bytes[:4] == b"RIFF"
        and image_bytes[8:12] == b"WEBP"
    )
    if not valid_signature:
        raise HTTPException(400, f"{label} content does not match its format")
    return mime_type, image_bytes


LANDING_COPY_LIMITS = {
    "brand_name": 64,
    "hero_kicker": 100,
    "hero_title": 180,
    "hero_description": 1200,
    "features_title": 120,
    "features_intro": 500,
    "plan_title": 120,
    "plan_description": 1000,
    "download_title": 120,
    "download_description": 1000,
    "user_management_title": 120,
    "user_management_description": 500,
    "tutorial_title": 120,
    "tutorial_description": 1000,
    "contact_title": 120,
    "contact_description": 500,
    "footer_description": 300,
    "risk_notice": 500,
    "terms_of_use_text": 5000,
    "privacy_policy_text": 5000,
    "refund_policy_text": 4000,
    "footer_text": 200,
}
LANDING_IMAGE_URL_RE = re.compile(
    r"^/landing-media/[a-f0-9]{32}\.(?:jpg|png|webp)$"
)
LANDING_VIDEO_URL_RE = re.compile(
    r"^/landing-media/(?:[a-f0-9]{32}\.(?:mp4|webm)|demo_video\.mp4)$"
)
LANDING_MEDIA_MIME_TYPES = {
    "image/jpeg": (".jpg", "image"),
    "image/png": (".png", "image"),
    "image/webp": (".webp", "image"),
    "video/mp4": (".mp4", "video"),
    "video/webm": (".webm", "video"),
}


def _required_landing_text(value: object, label: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise HTTPException(
            400,
            f"{label} must be 1-{max_length} characters",
        )
    return value.strip()


def _optional_landing_text(value: object, label: str, max_length: int) -> str:
    if not isinstance(value, str) or len(value) > max_length:
        raise HTTPException(400, f"{label} must be at most {max_length} characters")
    return value.strip()


def _landing_media_reference(value: object, *, kind: str, label: str) -> str:
    if not isinstance(value, str):
        raise HTTPException(400, f"{label} must be an uploaded media URL")
    value = value.strip()
    if not value:
        return ""
    pattern = LANDING_VIDEO_URL_RE if kind == "video" else LANDING_IMAGE_URL_RE
    if pattern.fullmatch(value):
        return value
    if kind == "image" and value in LANDING_BRAND_LOGOS.values():
        return value
    if kind == "image" and value.startswith("data:"):
        _decode_image_data_url(
            value,
            max_bytes=MAX_PAYMENT_IMAGE_BYTES,
            label=label,
        )
        return value
    raise HTTPException(400, f"{label} must use an uploaded {kind} file")


def _validate_landing_content(body: dict) -> dict:
    if set(body) != set(DEFAULT_LANDING_CONTENT):
        raise HTTPException(400, "landing content fields are incomplete or unknown")

    content = {
        key: _required_landing_text(body[key], key, limit)
        for key, limit in LANDING_COPY_LIMITS.items()
    }
    content["logo_url"] = _landing_media_reference(
        body["logo_url"], kind="image", label="logo",
    )
    content["home_video_url"] = _landing_media_reference(
        body["home_video_url"], kind="video", label="home video",
    )
    content["demo_video_url"] = _landing_media_reference(
        body["demo_video_url"], kind="video", label="demo video",
    )

    features = body["features"]
    if not isinstance(features, list) or not 1 <= len(features) <= 8:
        raise HTTPException(400, "add between 1 and 8 landing page features")
    content["features"] = []
    feature_ids = set()
    for feature in features:
        if not isinstance(feature, dict):
            raise HTTPException(400, "each feature must be an object")
        feature_id = feature.get("id")
        if (
            not isinstance(feature_id, str)
            or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", feature_id)
            or feature_id in feature_ids
        ):
            raise HTTPException(400, "feature IDs must be unique lowercase identifiers")
        feature_ids.add(feature_id)
        content["features"].append({
            "id": feature_id,
            "title": _required_landing_text(feature.get("title"), "feature title", 80),
            "description": _required_landing_text(
                feature.get("description"), "feature description", 500,
            ),
        })

    contacts = body["contacts"]
    if not isinstance(contacts, list) or len(contacts) > 12:
        raise HTTPException(400, "configure no more than 12 contact methods")
    content["contacts"] = []
    contact_ids = set()
    for contact in contacts:
        if not isinstance(contact, dict):
            raise HTTPException(400, "each contact method must be an object")
        contact_id = contact.get("id")
        if (
            not isinstance(contact_id, str)
            or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", contact_id)
            or contact_id in contact_ids
        ):
            raise HTTPException(400, "contact IDs must be unique lowercase identifiers")
        contact_ids.add(contact_id)
        label = _required_landing_text(contact.get("label"), "contact label", 60)
        url = _optional_landing_text(contact.get("url"), "contact link", 2048)
        if url:
            parsed_url = urlsplit(url)
            if parsed_url.scheme == "https":
                if not parsed_url.netloc:
                    raise HTTPException(400, "contact links must be valid HTTPS URLs")
            elif parsed_url.scheme == "mailto":
                address = parsed_url.path
                if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", address):
                    raise HTTPException(400, "email contacts must use a valid mailto link")
            elif parsed_url.scheme == "tel":
                number = parsed_url.path
                if not re.fullmatch(r"[0-9+(). -]{5,32}", number):
                    raise HTTPException(400, "phone contacts must use a valid tel link")
            else:
                raise HTTPException(400, "contact links must use HTTPS, mailto, or tel")
        content["contacts"].append({
            "id": contact_id,
            "label": label,
            "url": url,
            "logo_url": LANDING_BRAND_LOGOS.get(contact_id, ""),
        })

    prices = body["prices_usd"]
    if not isinstance(prices, dict) or set(prices) != {"1", "2", "3"}:
        raise HTTPException(400, "prices must include 1, 2, and 3 key plans")
    content["prices_usd"] = {}
    for key_count in ("1", "2", "3"):
        duration_prices = prices[key_count]
        if not isinstance(duration_prices, dict) or set(duration_prices) != {
            "1", "3", "6", "12",
        }:
            raise HTTPException(400, "each plan must include 1, 3, 6, and 12 month prices")
        content["prices_usd"][key_count] = {}
        for months in ("1", "3", "6", "12"):
            amount = duration_prices[months]
            if type(amount) is not int or not 1 <= amount <= 1_000_000:
                raise HTTPException(400, "plan prices must be whole USD amounts from 1 to 1000000")
            content["prices_usd"][key_count][months] = amount

    methods = body["payment_methods"]
    if not isinstance(methods, list) or len(methods) > 12:
        raise HTTPException(400, "configure no more than 12 payment methods")
    content["payment_methods"] = []
    method_ids = set()
    for method in methods:
        if not isinstance(method, dict):
            raise HTTPException(400, "each payment method must be an object")
        method_id = method.get("id")
        if (
            not isinstance(method_id, str)
            or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", method_id)
            or method_id in method_ids
        ):
            raise HTTPException(400, "payment method IDs must be unique lowercase identifiers")
        method_ids.add(method_id)
        label = _required_landing_text(method.get("label"), "payment method name", 60)
        enabled = method.get("enabled")
        if not isinstance(enabled, bool):
            raise HTTPException(400, "payment method enabled must be boolean")
        instructions = _optional_landing_text(
            method.get("instructions"), "payment instructions", 2000,
        )
        payment_url = _optional_landing_text(
            method.get("payment_url"), "payment URL", 2048,
        )
        if payment_url:
            parsed_url = urlsplit(payment_url)
            if parsed_url.scheme != "https" or not parsed_url.netloc:
                raise HTTPException(400, "payment URLs must use HTTPS")
        qr_url = _landing_media_reference(
            method.get("qr_url"), kind="image", label="payment QR",
        )
        content["payment_methods"].append({
            "id": method_id,
            "label": label,
            "enabled": enabled,
            "instructions": instructions,
            "payment_url": payment_url,
            "logo_url": LANDING_BRAND_LOGOS.get(method_id, ""),
            "qr_url": qr_url,
        })

    tutorials = body["tutorials"]
    if not isinstance(tutorials, list) or len(tutorials) > 30:
        raise HTTPException(400, "configure no more than 30 tutorial steps")
    content["tutorials"] = []
    tutorial_ids = set()
    for tutorial in tutorials:
        if not isinstance(tutorial, dict):
            raise HTTPException(400, "each tutorial step must be an object")
        tutorial_id = tutorial.get("id")
        if (
            not isinstance(tutorial_id, str)
            or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", tutorial_id)
            or tutorial_id in tutorial_ids
        ):
            raise HTTPException(400, "tutorial IDs must be unique lowercase identifiers")
        tutorial_ids.add(tutorial_id)
        steps = tutorial.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
            raise HTTPException(400, "each tutorial needs between 1 and 20 steps")
        content["tutorials"].append({
            "id": tutorial_id,
            "title": _required_landing_text(tutorial.get("title"), "tutorial title", 120),
            "summary": _required_landing_text(
                tutorial.get("summary"), "tutorial summary", 500,
            ),
            "steps": [
                _required_landing_text(step, "tutorial instruction", 1000)
                for step in steps
            ],
            "image_url": _landing_media_reference(
                tutorial.get("image_url"), kind="image", label="tutorial screenshot",
            ),
        })

    return content


def _save_landing_media(filename: str, media: bytes) -> Path:
    LANDING_MEDIA_DIR.mkdir(mode=0o750, parents=True, exist_ok=True)
    path = LANDING_MEDIA_DIR / filename
    path.write_bytes(media)
    if os.name == "posix":
        path.chmod(0o640)
    return path


async def _close_auth_session_sockets(session_ids: list[str]) -> None:
    for session_id in session_ids:
        for socket in list(_AUTH_WS_SESSIONS.pop(session_id, set())):
            try:
                await socket.close(code=4401, reason="session access revoked")
            except Exception:
                pass


def _admin_user_json(user: dict) -> dict:
    result = dict(user)
    for key in ("created_at", "subscription_expires_at"):
        value = result.get(key)
        if value is not None:
            result[key] = value.isoformat()
    return result


@app.get("/", response_class=HTMLResponse)
async def landing_page():
    if not LANDING_PAGE.is_file():
        raise HTTPException(404, "landing page is missing")
    return FileResponse(LANDING_PAGE, media_type="text/html")


@app.get("/landing.css")
async def landing_css():
    if not LANDING_CSS.is_file():
        raise HTTPException(404, "landing stylesheet is missing")
    return FileResponse(
        LANDING_CSS,
        media_type="text/css",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/landing.js")
async def landing_js():
    if not LANDING_JS.is_file():
        raise HTTPException(404, "landing script is missing")
    return FileResponse(
        LANDING_JS,
        media_type="application/javascript",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/landing-logo.png")
async def landing_logo():
    if not LANDING_LOGO.is_file():
        raise HTTPException(404, "landing logo is missing")
    return FileResponse(
        LANDING_LOGO,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/company-logo-mark.svg")
async def company_logo_mark():
    if not COMPANY_LOGO_MARK.is_file():
        raise HTTPException(404, "company logo is missing")
    return FileResponse(
        COMPANY_LOGO_MARK,
        media_type="image/svg+xml",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/admin", response_class=HTMLResponse)
async def admin_page():
    if not ADMIN_PAGE.is_file():
        raise HTTPException(404, "admin panel is missing")
    return FileResponse(
        ADMIN_PAGE,
        media_type="text/html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/admin.css")
async def admin_css():
    if not ADMIN_CSS.is_file():
        raise HTTPException(404, "admin stylesheet is missing")
    return FileResponse(
        ADMIN_CSS,
        media_type="text/css",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/admin.js")
async def admin_js():
    if not ADMIN_JS.is_file():
        raise HTTPException(404, "admin script is missing")
    return FileResponse(
        ADMIN_JS,
        media_type="application/javascript",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/app/download-info")
async def app_download_info(authorization: str | None = Header(None)):
    session = await _require_session(authorization)
    assert AUTH_STORE is not None
    has_active_key = await AUTH_STORE.has_active_service_key(session["user_id"])
    installer_available = APP_INSTALLER_FILE.is_file()
    return JSONResponse(
        content={
            "available": has_active_key and installer_available,
            "has_active_service_key": has_active_key,
            "installer_available": installer_available,
            "filename": "DarkMullingSystemSetup.exe",
            "size_bytes": (
                APP_INSTALLER_FILE.stat().st_size
                if has_active_key and installer_available else 0
            ),
        },
        headers={"Cache-Control": "no-store"},
    )


@app.delete("/api/download/project-admin-access")
async def api_project_admin_download_access_revoke(
    authorization: str | None = Header(None),
):
    if AUTH_STORE is None:
        raise HTTPException(503, "database authentication is not configured")
    token = _bearer_value(authorization)
    if not await AUTH_STORE.consume_project_admin_download_token(token):
        raise HTTPException(401, "invalid or expired download token")
    return JSONResponse(
        content={"status": "ok"},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/download")
async def app_download(authorization: str | None = Header(None)):
    token = _bearer_value(authorization)
    if AUTH_STORE is None:
        raise HTTPException(503, "database authentication is not configured")
    session = await AUTH_STORE.find_session(token)
    if session is not None:
        if session["role"] == "project_admin":
            raise HTTPException(
                403,
                "Use the short-lived System Admin download access instead",
            )
        if not await AUTH_STORE.has_active_service_key(session["user_id"]):
            raise HTTPException(
                403,
                "An active approved service key is required to download the app",
            )
    elif not await AUTH_STORE.consume_project_admin_download_token(token):
        raise HTTPException(401, "invalid or expired download session")
    if not APP_INSTALLER_FILE.is_file():
        raise HTTPException(503, "App installer is not available yet")
    return FileResponse(
        APP_INSTALLER_FILE,
        media_type="application/vnd.microsoft.portable-executable",
        filename="DarkMullingSystemSetup.exe",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/auth/signup", status_code=201)
async def api_auth_signup(req: Request):
    if AUTH_STORE is None:
        raise HTTPException(503, "Account registration is not configured")
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as e:
        raise HTTPException(400, "invalid JSON body") from e
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")

    username = body.get("username")
    email = body.get("email")
    password = body.get("password")
    full_name = body.get("full_name")
    country = body.get("country")
    city = body.get("city")
    if not isinstance(full_name, str) or not 2 <= len(full_name.strip()) <= 120:
        raise HTTPException(400, "Full name must be 2-120 characters")
    if not isinstance(country, str) or not 1 <= len(country.strip()) <= 100:
        raise HTTPException(400, "Country is required and must be at most 100 characters")
    if not isinstance(city, str) or not 1 <= len(city.strip()) <= 100:
        raise HTTPException(400, "City is required and must be at most 100 characters")
    if body.get("user_agreement") is not True:
        raise HTTPException(400, "You must accept the user agreement")
    if not isinstance(username, str) or not 5 <= len(username.strip()) <= 32:
        raise HTTPException(400, "Username must be 5-32 characters")
    if (
        not isinstance(email, str)
        or len(email.strip()) > 254
        or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email.strip())
    ):
        raise HTTPException(400, "A valid email address is required")
    if not isinstance(password, str) or len(password) < 8 or len(password) > 1024:
        raise HTTPException(400, "Password must be 8-1024 characters")

    try:
        user = await AUTH_STORE.register_user(
            username.strip(),
            email.strip().lower(),
            password,
            full_name.strip(),
            country.strip(),
            city.strip(),
        )
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    return {"status": "ok", "user": user, "approved": True}


@app.post("/api/auth/login")
async def api_auth_login(req: Request):
    if AUTH_STORE is None:
        raise HTTPException(503, "password authentication is not configured")
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as e:
        raise HTTPException(400, "invalid JSON body") from e
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    identifier = body.get("identifier")
    password = body.get("password")
    if (not isinstance(identifier, str) or not identifier.strip()
            or not isinstance(password, str) or not password or len(password) > 1024):
        raise HTTPException(400, "username/email and password are required")
    if len(password) < 8:
        raise HTTPException(400, "password must be at least 8 characters")
    result = await AUTH_STORE.authenticate(
        identifier,
        password,
        project_admin_only=True,
        client_type="project_admin",
    )
    if result is None:
        raise HTTPException(401, "invalid credentials or account not approved")
    return result


@app.post("/api/auth/landing-login")
async def api_auth_landing_login(req: Request):
    if AUTH_STORE is None:
        raise HTTPException(503, "password authentication is not configured")
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    identifier = body.get("identifier")
    password = body.get("password")
    if (
        not isinstance(identifier, str) or not identifier.strip()
        or not isinstance(password, str) or not password or len(password) > 1024
    ):
        raise HTTPException(400, "username/email and password are required")
    if len(password) < 8:
        raise HTTPException(400, "password must be at least 8 characters")
    result = await AUTH_STORE.authenticate(
        identifier, password, client_type="landing"
    )
    if result is None:
        download_access = await AUTH_STORE.create_project_admin_download_token(
            identifier, password
        )
        if download_access is None:
            raise HTTPException(401, "invalid credentials or account not approved")
        if not APP_INSTALLER_FILE.is_file():
            await AUTH_STORE.consume_project_admin_download_token(
                download_access["download_token"]
            )
            raise HTTPException(503, "App installer is not available yet")
        return JSONResponse(
            content={
                "login_type": "project_admin_download",
                "download_token": download_access["download_token"],
                "expires_at": download_access["expires_at"],
                "user": {"username": download_access["username"]},
                "available": True,
                "size_bytes": APP_INSTALLER_FILE.stat().st_size,
            },
            headers={"Cache-Control": "no-store"},
        )
    return result


@app.post("/api/auth/password-reset/request")
async def api_auth_password_reset_request(req: Request):
    if AUTH_STORE is None:
        raise HTTPException(503, "password authentication is not configured")
    email_error = _password_reset_email_config_error()
    if email_error:
        raise HTTPException(503, email_error)
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    email = body.get("email") if isinstance(body, dict) else None
    if (
        not isinstance(email, str)
        or len(email.strip()) > 254
        or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email.strip())
    ):
        raise HTTPException(400, "A valid email address is required")

    reset = await AUTH_STORE.create_password_reset_challenge(email.strip())
    challenge_token = (
        reset["token"] if reset is not None
        else "prt_" + secrets.token_urlsafe(32)
    )
    if reset is not None:
        try:
            await asyncio.to_thread(
                _send_password_reset_code_email,
                reset["email"],
                reset["code"],
            )
        except (OSError, smtplib.SMTPException, TimeoutError, ValueError) as error:
            log.error(
                "password reset code email delivery failed: %s",
                type(error).__name__,
            )

    return JSONResponse(
        content={
            "status": "ok",
            "challenge_token": challenge_token,
            "message": (
                "If an active account uses that email, a reset code has been "
                "sent. Enter the code and your new password below."
            ),
        },
        status_code=202,
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/auth/password-reset/resend-code")
async def api_auth_password_reset_resend_code(req: Request):
    if AUTH_STORE is None:
        raise HTTPException(503, "password authentication is not configured")
    email_error = _password_reset_email_config_error()
    if email_error:
        raise HTTPException(503, email_error)
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    challenge_token = body.get("challenge_token")
    if not isinstance(challenge_token, str) or not 1 <= len(challenge_token) <= 256:
        raise HTTPException(400, "password reset request is invalid or expired")

    reset = await AUTH_STORE.resend_password_reset_code(challenge_token)
    if reset is not None:
        try:
            await asyncio.to_thread(
                _send_password_reset_code_email,
                reset["email"],
                reset["code"],
            )
        except (OSError, smtplib.SMTPException, TimeoutError, ValueError) as error:
            log.error(
                "password reset code email delivery failed: %s",
                type(error).__name__,
            )
    return JSONResponse(
        content={
            "status": "ok",
            "message": (
                "If the reset request is valid, a new code has been sent."
            ),
        },
        status_code=202,
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/auth/password-reset/complete")
async def api_auth_password_reset_complete(req: Request):
    if AUTH_STORE is None:
        raise HTTPException(503, "password authentication is not configured")
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    challenge_token = body.get("challenge_token")
    confirmation_code = body.get("confirmation_code")
    new_password = body.get("new_password")
    if (
        not isinstance(challenge_token, str)
        or not 1 <= len(challenge_token) <= 256
    ):
        raise HTTPException(400, "password reset request is invalid or expired")
    if (
        not isinstance(confirmation_code, str)
        or not re.fullmatch(r"[0-9]{6}", confirmation_code)
    ):
        raise HTTPException(400, "enter the 6-digit confirmation code")
    if not isinstance(new_password, str) or not 8 <= len(new_password) <= 1024:
        raise HTTPException(400, "new password must be 8-1024 characters")

    session_ids = await AUTH_STORE.reset_password_with_confirmation_code(
        challenge_token, confirmation_code, new_password
    )
    if session_ids is None:
        raise HTTPException(400, "confirmation code is invalid or expired")
    await _close_auth_session_sockets(session_ids)
    return JSONResponse(
        content={"status": "ok"},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/auth/desktop-login")
async def api_auth_desktop_login(req: Request):
    if AUTH_STORE is None:
        raise HTTPException(503, "password authentication is not configured")
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as e:
        raise HTTPException(400, "invalid JSON body") from e
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    if body.get("device_mac_consent") is not True:
        raise HTTPException(
            428,
            "Consent to device MAC registration is required before app login.",
        )

    identifier = body.get("identifier")
    password = body.get("password")
    device_mac = body.get("device_mac")
    if (
        not isinstance(identifier, str)
        or not identifier.strip()
        or not isinstance(password, str)
        or not password
        or len(password) > 1024
    ):
        raise HTTPException(400, "username/email and password are required")
    if len(password) < 8:
        raise HTTPException(400, "password must be at least 8 characters")
    try:
        device_mac = normalize_device_mac(device_mac)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    if not await AUTH_STORE.get_entity_push_token():
        raise HTTPException(503, "EntitySports push token is not configured")
    try:
        result = await AUTH_STORE.authenticate_desktop(
            identifier, password, device_mac
        )
    except DeviceLimitExceededError as error:
        raise HTTPException(403, str(error)) from error
    except DeviceMacMismatchError as error:
        try:
            claim = await AUTH_STORE.create_device_claim(
                error.user_id, device_mac, error.registered_mac
            )
        except ValueError as claim_error:
            raise HTTPException(409, str(claim_error)) from claim_error
        return JSONResponse(
            status_code=403,
            content={
                "detail": (
                    "This device is not registered. Continue to the landing page "
                    "to add or replace the device for this account."
                ),
                "device_claim": claim["token"],
            },
        )
    if result is None:
        raise HTTPException(401, "invalid credentials or account not approved")
    await _close_auth_session_sockets(result.pop("revoked_session_ids", []))
    return result


@app.post("/api/auth/device-request")
async def api_auth_device_request(req: Request):
    if AUTH_STORE is None:
        raise HTTPException(503, "password authentication is not configured")
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    identifier = body.get("identifier")
    password = body.get("password")
    try:
        device_mac = normalize_device_mac(body.get("device_mac"))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if (
        not isinstance(identifier, str) or not identifier.strip()
        or not isinstance(password, str) or not password or len(password) > 1024
    ):
        raise HTTPException(400, "username/email and password are required")
    if len(password) < 8:
        raise HTTPException(400, "password must be at least 8 characters")
    result = await AUTH_STORE.request_device_change(identifier, password, device_mac)
    if result is None:
        raise HTTPException(401, "invalid credentials or account not approved")
    await _close_auth_session_sockets(result.pop("session_ids", []))
    return {
        "status": "ok",
        "request_status": result["status"],
        "device_mac": result["device_mac"],
    }


@app.get("/api/account")
async def api_account(authorization: str | None = Header(None)):
    session = await _require_session(authorization)
    assert AUTH_STORE is not None
    account = await AUTH_STORE.get_account(session["user_id"])
    if account is None:
        raise HTTPException(404, "account not found")
    return JSONResponse(
        content=jsonable_encoder({"status": "ok", "account": account}),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/plans")
async def api_service_plans():
    assert AUTH_STORE is not None
    content = await AUTH_STORE.get_landing_content()
    return {
        "status": "ok",
        "months": list(SERVICE_PLAN_MONTHS),
        "categories": [
            {"id": category, "name": label}
            for category, label in SERVICE_KEY_CATEGORY_LABELS.items()
        ],
        "prices_usd": {
            str(key_count): {
                str(months): price
                for months, price in duration_prices.items()
            }
            for key_count, duration_prices in content["prices_usd"].items()
        },
    }


@app.get("/api/landing-content")
async def api_public_landing_content():
    assert AUTH_STORE is not None
    content = await AUTH_STORE.get_landing_content()
    public_content = dict(content)
    public_content["payment_methods"] = [
        method for method in content["payment_methods"]
        if method.get("enabled") is True
    ]
    return JSONResponse(
        content={"status": "ok", "content": public_content},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/landing-media/{filename}")
async def api_landing_media(filename: str):
    match = re.fullmatch(
        r"([a-f0-9]{32}\.(?:jpg|png|webp|mp4|webm)|demo_video\.mp4)",
        filename,
    )
    if match is None:
        raise HTTPException(404, "media file not found")
    media_path = LANDING_MEDIA_DIR / match.group(1)
    if not media_path.is_file():
        raise HTTPException(404, "media file not found")
    extension = media_path.suffix.lower()
    media_type = next(
        mime for mime, media_info in LANDING_MEDIA_MIME_TYPES.items()
        if media_info[0] == extension
    )
    return FileResponse(
        media_path,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/brand-assets/{filename}")
async def api_brand_asset(filename: str):
    if filename not in BRAND_ASSET_FILENAMES:
        raise HTTPException(404, "brand asset not found")
    asset_path = BRAND_ASSETS_DIR / filename
    if not asset_path.is_file():
        raise HTTPException(404, "brand asset not found")
    return FileResponse(
        asset_path,
        media_type="image/svg+xml",
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.post("/api/admin/landing-media", status_code=201)
async def api_admin_upload_landing_media(
    req: Request,
    kind: str,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    if kind not in {"image", "video"}:
        raise HTTPException(400, "media kind must be image or video")
    mime_type = req.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    media_type = LANDING_MEDIA_MIME_TYPES.get(mime_type)
    if media_type is None or media_type[1] != kind:
        raise HTTPException(415, f"unsupported {kind} file type")
    max_bytes = MAX_LANDING_IMAGE_BYTES if kind == "image" else MAX_LANDING_VIDEO_BYTES
    media = await _limited_raw_body(req, max_bytes)
    valid_signature = (
        mime_type == "image/jpeg" and media.startswith(b"\xff\xd8\xff")
        or mime_type == "image/png" and media.startswith(b"\x89PNG\r\n\x1a\n")
        or mime_type == "image/webp"
        and media[:4] == b"RIFF"
        and media[8:12] == b"WEBP"
        or mime_type == "video/mp4" and len(media) >= 12 and media[4:8] == b"ftyp"
        or mime_type == "video/webm" and media.startswith(b"\x1a\x45\xdf\xa3")
    )
    if not valid_signature:
        raise HTTPException(400, "uploaded file content does not match its format")
    filename = secrets.token_hex(16) + media_type[0]
    await asyncio.to_thread(_save_landing_media, filename, media)
    return {"status": "ok", "url": f"/landing-media/{filename}"}


@app.get("/api/payment-settings")
async def api_public_payment_settings():
    assert AUTH_STORE is not None
    settings = await AUTH_STORE.get_payment_settings()
    content = await AUTH_STORE.get_landing_content()
    settings["payment_methods"] = [
        method for method in content["payment_methods"]
        if method.get("enabled") is True
    ]
    return JSONResponse(
        content={"status": "ok", "settings": settings},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/account/plan-orders", status_code=201)
async def api_account_create_plan_order(
    req: Request,
    authorization: str | None = Header(None),
):
    session = await _require_session(authorization)
    assert AUTH_STORE is not None
    body = await _limited_json_body(req, MAX_PAYMENT_REQUEST_BYTES)
    key_count = body.get("key_count")
    duration_months = body.get("duration_months")
    categories = body.get("categories")
    payment_method = body.get("payment_method")
    payment_reference = body.get("payment_reference")
    if type(key_count) is not int or key_count not in SERVICE_PLAN_PRICES_USD:
        raise HTTPException(400, "key_count must be 1, 2, or 3")
    if type(duration_months) is not int or duration_months not in SERVICE_PLAN_MONTHS:
        raise HTTPException(400, "duration_months must be 1, 3, 6, or 12")
    if (
        not isinstance(categories, list)
        or len(categories) != key_count
        or any(not isinstance(category, str) for category in categories)
    ):
        raise HTTPException(400, "select one service category for each key")
    if (
        len(set(categories)) != key_count
        or any(category not in SERVICE_KEY_CATEGORIES for category in categories)
    ):
        raise HTTPException(400, "choose a different valid category for each key")
    if not isinstance(payment_method, str) or not re.fullmatch(
        r"[a-z][a-z0-9_-]{0,31}", payment_method,
    ):
        raise HTTPException(400, "select a valid payment method")
    landing_content = await AUTH_STORE.get_landing_content()
    selected_method = next(
        (
            method for method in landing_content["payment_methods"]
            if method.get("id") == payment_method and method.get("enabled") is True
        ),
        None,
    )
    if selected_method is None:
        raise HTTPException(400, "payment method is not enabled")
    has_payment_details = any(
        selected_method.get(field)
        for field in ("instructions", "payment_url", "qr_url")
    )
    if not has_payment_details:
        raise HTTPException(400, "payment details are not configured for this method")
    if (
        not isinstance(payment_reference, str)
        or not payment_reference.strip()
        or len(payment_reference.strip()) > 128
    ):
        raise HTTPException(400, "payment reference must be 1-128 characters")
    proof_mime, proof_bytes = _decode_image_data_url(
        body.get("payment_proof"),
        max_bytes=MAX_PAYMENT_IMAGE_BYTES,
        label="payment screenshot",
    )
    try:
        order = await AUTH_STORE.create_plan_order(
            session["user_id"],
            key_count,
            duration_months,
            categories,
            payment_method,
            payment_reference.strip(),
            proof_bytes,
            proof_mime,
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return JSONResponse(
        status_code=201,
        content=jsonable_encoder({"status": "ok", "order": order}),
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/account/device-claim")
async def api_account_device_claim_preview(
    req: Request,
    authorization: str | None = Header(None),
):
    session = await _require_session(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    token = body.get("claim_token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token.startswith("dvc_"):
        raise HTTPException(400, "valid device claim is required")
    claim = await AUTH_STORE.get_device_claim(session["user_id"], token)
    if claim is None:
        raise HTTPException(404, "device claim is invalid or expired")
    return {
        "status": "ok",
        "device_mac": claim["device_mac"],
        "expires_at": claim["expires_at"].isoformat(),
    }


@app.post("/api/account/device-claim/consume")
async def api_account_device_claim_consume(
    req: Request,
    authorization: str | None = Header(None),
):
    session = await _require_session(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    token = body.get("claim_token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token.startswith("dvc_"):
        raise HTTPException(400, "valid device claim is required")
    result = await AUTH_STORE.consume_device_claim(session["user_id"], token)
    if result is None:
        raise HTTPException(409, "device claim expired or device registration changed")
    await _close_auth_session_sockets(result["session_ids"])
    return {
        "status": "ok",
        "device_mac": result["device_mac"],
        "revoked": len(result["session_ids"]),
    }


@app.delete("/api/account/device")
async def api_account_delete_device(authorization: str | None = Header(None)):
    session = await _require_session(authorization)
    assert AUTH_STORE is not None
    try:
        session_ids = await AUTH_STORE.delete_account_device(session["user_id"])
    except ActivePlanDeviceRequiredError as error:
        raise HTTPException(409, str(error)) from error
    if session_ids is None:
        raise HTTPException(404, "account not found")
    await _close_auth_session_sockets(session_ids)
    return {"status": "ok", "device_mac": None, "revoked": len(session_ids)}


@app.put("/api/account/profile-image")
async def api_account_profile_image(
    req: Request,
    authorization: str | None = Header(None),
):
    session = await _require_session(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    image = body.get("image") if isinstance(body, dict) else None
    if image is not None:
        if not isinstance(image, str) or len(image) > 3_000_000:
            raise HTTPException(400, "profile image must be at most 2 MB")
        match = re.fullmatch(
            r"data:(image/(?:jpeg|png|webp));base64,([A-Za-z0-9+/]+={0,2})",
            image,
        )
        if match is None:
            raise HTTPException(400, "profile image must be JPEG, PNG, or WebP")
        try:
            image_bytes = base64.b64decode(match.group(2), validate=True)
        except (ValueError, binascii.Error) as error:
            raise HTTPException(400, "invalid profile image encoding") from error
        if not image_bytes or len(image_bytes) > 2 * 1024 * 1024:
            raise HTTPException(400, "profile image must be at most 2 MB")
        mime_type = match.group(1)
        valid_signature = (
            mime_type == "image/jpeg" and image_bytes.startswith(b"\xff\xd8\xff")
            or mime_type == "image/png"
            and image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
            or mime_type == "image/webp"
            and image_bytes[:4] == b"RIFF"
            and image_bytes[8:12] == b"WEBP"
        )
        if not valid_signature:
            raise HTTPException(400, "profile image content does not match its format")
    if not await AUTH_STORE.update_profile_image(session["user_id"], image):
        raise HTTPException(404, "account not found")
    return {"status": "ok"}


@app.post("/api/account/password")
async def api_account_change_password(
    req: Request,
    authorization: str | None = Header(None),
):
    session = await _require_session(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    current_password = body.get("current_password")
    new_password = body.get("new_password")
    if not isinstance(current_password, str) or not current_password:
        raise HTTPException(400, "current password is required")
    if not isinstance(new_password, str) or not 8 <= len(new_password) <= 1024:
        raise HTTPException(400, "new password must be 8-1024 characters")
    revoked_session_ids = await AUTH_STORE.change_password(
        session["user_id"],
        current_password,
        new_password,
        str(session["id"]),
    )
    if revoked_session_ids is None:
        raise HTTPException(400, "current password is incorrect")
    await _close_auth_session_sockets(revoked_session_ids)
    return {"status": "ok"}


@app.post("/api/account/subscription-requests")
async def api_account_subscription_request(
    req: Request,
    authorization: str | None = Header(None),
):
    session = await _require_session(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    plan = body.get("plan")
    reference = body.get("payment_reference", "")
    if plan not in SUBSCRIPTION_PLAN_DAYS:
        raise HTTPException(400, "plan must be monthly or yearly")
    if not isinstance(reference, str) or len(reference) > 128:
        raise HTTPException(400, "payment reference must be at most 128 characters")
    try:
        request = await AUTH_STORE.request_subscription(
            session["user_id"], plan, reference
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return {"status": "ok", "request": request}


@app.get("/api/auth/entity-push-token")
async def api_auth_entity_push_token(authorization: str | None = Header(None)):
    token = _bearer_value(authorization)
    if AUTH_STORE is None:
        raise HTTPException(503, "password authentication is not configured")
    session = await AUTH_STORE.find_session(token)
    if session is None:
        raise HTTPException(401, "invalid or expired session")
    if session["client_type"] != "desktop" or not session["device_mac"]:
        raise HTTPException(403, "a registered desktop session is required")
    push_token = await AUTH_STORE.get_entity_push_token()
    if not push_token:
        raise HTTPException(503, "EntitySports push token is not configured")
    return JSONResponse(
        {"es_token": push_token},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/auth/ws-ticket")
async def api_auth_ws_ticket(authorization: str | None = Header(None)):
    token = _bearer_value(authorization)
    if AUTH_STORE is None:
        raise HTTPException(503, "password authentication is not configured")
    session = await AUTH_STORE.find_session(token)
    if session is None or session["role"] == "project_admin":
        raise HTTPException(401, "invalid or expired session")
    ticket = await AUTH_STORE.create_ticket(token)
    if ticket is None:
        raise HTTPException(401, "invalid or expired session")
    return {"ticket": ticket, "expires_in": 30}


@app.post("/api/auth/logout")
async def api_auth_logout(authorization: str | None = Header(None)):
    token = _bearer_value(authorization)
    if AUTH_STORE is None:
        raise HTTPException(503, "password authentication is not configured")
    revoked = await AUTH_STORE.revoke_session(token)
    if revoked is None:
        raise HTTPException(401, "invalid or expired session")
    await _close_auth_session_sockets([str(revoked["id"])])
    return {"status": "ok"}


@app.get("/api/admin/status")
async def api_admin_status(authorization: str | None = Header(None)):
    session = await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    return {
        "status": "ok",
        "user": {
            "id": session["user_id"],
            "username": session["username"],
            "email": session["email"],
            "role": session["role"],
        },
        "database": await AUTH_STORE.database_stats(),
    }


def _read_relay_log_tail(limit: int) -> list[str]:
    with RELAY_LOG_FILE.open("r", encoding="utf-8", errors="replace") as log_file:
        return [line.rstrip("\r\n") for line in deque(log_file, maxlen=limit)]


@app.get("/api/admin/logs")
async def api_admin_logs(
    limit: int = 200,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    if limit < 1 or limit > 500:
        raise HTTPException(400, "limit must be between 1 and 500")
    if not RELAY_LOG_FILE.is_file():
        raise HTTPException(503, "relay log file is not available")
    try:
        lines = await asyncio.to_thread(_read_relay_log_tail, limit)
    except OSError as error:
        raise HTTPException(503, "relay log file could not be read") from error
    return JSONResponse(
        content={"lines": lines},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/admin/settings/entity-push-token")
async def api_admin_get_entity_push_token(authorization: str | None = Header(None)):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    return {
        "status": "ok",
        "configured": bool(await AUTH_STORE.get_entity_push_token()),
    }


@app.post("/api/admin/owner-service-keys")
async def api_admin_owner_service_keys(authorization: str | None = Header(None)):
    session = await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    try:
        keys = await AUTH_STORE.ensure_project_admin_service_keys(
            session["user_id"]
        )
    except RuntimeError as error:
        raise HTTPException(503, str(error)) from error
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    return JSONResponse(
        content={"status": "ok", "keys": keys},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/admin/settings/entity-push-token/reveal")
async def api_admin_reveal_entity_push_token(
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    token = await AUTH_STORE.get_entity_push_token()
    if not token:
        raise HTTPException(404, "EntitySports push token is not configured")
    return JSONResponse(
        content={"token": token},
        headers={"Cache-Control": "no-store"},
    )


@app.put("/api/admin/settings/entity-push-token")
async def api_admin_set_entity_push_token(
    req: Request,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as e:
        raise HTTPException(400, "invalid JSON body") from e
    push_token = body.get("token") if isinstance(body, dict) else None
    if (
        not isinstance(push_token, str)
        or not push_token.strip()
        or len(push_token.strip()) > 4096
    ):
        raise HTTPException(400, "EntitySports push token must be 1-4096 characters")
    await AUTH_STORE.set_entity_push_token(push_token)
    return {"status": "ok", "configured": True}


@app.get("/api/admin/landing-content")
async def api_admin_get_landing_content(
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    content = await AUTH_STORE.get_landing_content()
    return JSONResponse(
        content={"status": "ok", "content": content},
        headers={"Cache-Control": "no-store"},
    )


@app.put("/api/admin/landing-content")
async def api_admin_set_landing_content(
    req: Request,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    body = await _limited_json_body(req, MAX_LANDING_CONTENT_BYTES)
    content = _validate_landing_content(body)
    await AUTH_STORE.set_landing_content(content)
    return JSONResponse(
        content={"status": "ok", "content": content},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/admin/payment-settings")
async def api_admin_get_payment_settings(
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    settings = await AUTH_STORE.get_payment_settings()
    return JSONResponse(
        content={"status": "ok", "settings": settings},
        headers={"Cache-Control": "no-store"},
    )


@app.put("/api/admin/payment-settings")
async def api_admin_set_payment_settings(
    req: Request,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    body = await _limited_json_body(req, MAX_PAYMENT_REQUEST_BYTES)
    binance_instructions = body.get("binance_instructions", "")
    card_instructions = body.get("card_instructions", "")
    card_url = body.get("card_url", "")
    if not isinstance(binance_instructions, str) or len(binance_instructions) > 2000:
        raise HTTPException(400, "Binance instructions must be at most 2000 characters")
    if not isinstance(card_instructions, str) or len(card_instructions) > 2000:
        raise HTTPException(400, "Card instructions must be at most 2000 characters")
    if not isinstance(card_url, str) or len(card_url) > 2048:
        raise HTTPException(400, "card payment link must be at most 2048 characters")
    card_url = card_url.strip()
    if card_url:
        parsed_url = urlsplit(card_url)
        if parsed_url.scheme != "https" or not parsed_url.netloc:
            raise HTTPException(400, "card payment link must be an HTTPS URL")
    qr_data_url = body.get("binance_qr_data_url", "")
    if not isinstance(qr_data_url, str):
        raise HTTPException(400, "Binance QR must be an image")
    if qr_data_url:
        qr_mime, qr_bytes = _decode_image_data_url(
            qr_data_url,
            max_bytes=MAX_PAYMENT_IMAGE_BYTES,
            label="Binance QR",
        )
        qr_data_url = (
            f"data:{qr_mime};base64,"
            + base64.b64encode(qr_bytes).decode("ascii")
        )
    await AUTH_STORE.set_payment_settings({
        "binance_instructions": binance_instructions.strip(),
        "binance_qr_data_url": qr_data_url,
        "card_url": card_url.strip(),
        "card_instructions": card_instructions.strip(),
    })
    return {"status": "ok"}


@app.get("/api/admin/users")
async def api_admin_users(authorization: str | None = Header(None)):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    users = await AUTH_STORE.list_users()
    return {"status": "ok", "users": [_admin_user_json(user) for user in users]}


@app.get("/api/admin/users/{user_id}/details")
async def api_admin_user_details(
    user_id: int,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    account = await AUTH_STORE.get_account(user_id)
    if account is None or account.get("role") == "project_admin":
        raise HTTPException(404, "user not found")
    return {"status": "ok", "account": account}


@app.post("/api/admin/users", status_code=201)
async def api_admin_create_user(
    req: Request,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as e:
        raise HTTPException(400, "invalid JSON body") from e
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")

    username = body.get("username")
    email = body.get("email")
    password = body.get("password")
    role = body.get("role", "user")
    approved = body.get("approved", True)
    disabled = body.get("disabled", False)
    subscription_plan = body.get("subscription_plan")
    if not isinstance(username, str) or not 5 <= len(username.strip()) <= 32:
        raise HTTPException(400, "username must be 5-32 characters")
    if (
        not isinstance(email, str)
        or len(email.strip()) > 254
        or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email.strip())
    ):
        raise HTTPException(400, "invalid email")
    if not isinstance(password, str) or len(password) < 8 or len(password) > 1024:
        raise HTTPException(400, "password must be 8-1024 characters")
    if role != "user":
        raise HTTPException(400, "managed accounts must have the user role")
    if not isinstance(approved, bool) or not isinstance(disabled, bool):
        raise HTTPException(400, "approved and disabled must be boolean")
    if subscription_plan not in (None, *SUBSCRIPTION_PLAN_DAYS):
        raise HTTPException(400, "subscription plan must be monthly or yearly")
    try:
        user = await AUTH_STORE.create_managed_user(
            username.strip(),
            email.strip().lower(),
            password,
            role=role,
            approved=approved,
            disabled=disabled,
            subscription_plan=subscription_plan,
        )
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    return {"status": "ok", "user": _admin_user_json(user)}


@app.post("/api/admin/users/{user_id}/subscription")
async def api_admin_set_subscription(
    user_id: int,
    req: Request,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    plan = body.get("plan")
    extend = body.get("extend", True)
    if plan not in SUBSCRIPTION_PLAN_DAYS:
        raise HTTPException(400, "plan must be monthly or yearly")
    if not isinstance(extend, bool):
        raise HTTPException(400, "extend must be boolean")
    try:
        subscription = await AUTH_STORE.set_user_subscription(
            user_id, plan, extend=extend
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if subscription is None:
        raise HTTPException(404, "user not found")
    return {"status": "ok", "subscription": _admin_user_json(subscription)}


@app.get("/api/admin/subscription-requests")
async def api_admin_subscription_requests(authorization: str | None = Header(None)):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    requests = await AUTH_STORE.list_subscription_requests()
    return {"status": "ok", "requests": [_admin_user_json(item) for item in requests]}


@app.post("/api/admin/subscription-requests/{request_id}/review")
async def api_admin_review_subscription_request(
    request_id: int,
    req: Request,
    authorization: str | None = Header(None),
):
    session = await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    approve = body.get("approve") if isinstance(body, dict) else None
    if not isinstance(approve, bool):
        raise HTTPException(400, "approve must be boolean")
    try:
        result = await AUTH_STORE.review_subscription_request(
            request_id, session["user_id"], approve=approve
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    if result is None:
        raise HTTPException(404, "subscription request not found")
    return {"status": "ok", "request": result}


@app.get("/api/admin/plan-orders")
async def api_admin_plan_orders(
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    orders = await AUTH_STORE.list_plan_orders()
    return JSONResponse(
        content=jsonable_encoder({"status": "ok", "orders": orders}),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/admin/plan-orders/{order_id}/proof")
async def api_admin_plan_order_proof(
    order_id: int,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    proof = await AUTH_STORE.get_plan_order_proof(order_id)
    if proof is None:
        raise HTTPException(404, "payment screenshot not found")
    return Response(
        content=proof["payment_proof"],
        media_type=proof["payment_proof_mime"],
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": 'inline; filename="payment-proof"',
        },
    )


@app.post("/api/admin/plan-orders/{order_id}/review")
async def api_admin_review_plan_order(
    order_id: int,
    req: Request,
    authorization: str | None = Header(None),
):
    session = await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    body = await _limited_json_body(req, 65_536)
    approve = body.get("approve")
    if not isinstance(approve, bool):
        raise HTTPException(400, "approve must be boolean")
    try:
        result = await AUTH_STORE.review_plan_order(
            order_id, session["user_id"], approve=approve
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    except RuntimeError as error:
        raise HTTPException(503, str(error)) from error
    if result is None:
        raise HTTPException(404, "payment request not found")
    return JSONResponse(
        content=jsonable_encoder({"status": "ok", "order": result}),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/admin/device-requests")
async def api_admin_device_requests(authorization: str | None = Header(None)):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    requests = await AUTH_STORE.list_device_requests()
    return {"status": "ok", "requests": [_admin_user_json(item) for item in requests]}


@app.post("/api/admin/device-requests/{request_id}/review")
async def api_admin_review_device_request(
    request_id: int,
    req: Request,
    authorization: str | None = Header(None),
):
    session = await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    approve = body.get("approve") if isinstance(body, dict) else None
    if not isinstance(approve, bool):
        raise HTTPException(400, "approve must be boolean")
    try:
        result = await AUTH_STORE.review_device_request(
            request_id, session["user_id"], approve=approve
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    if result is None:
        raise HTTPException(404, "device request not found")
    await _close_auth_session_sockets(result["session_ids"])
    result.pop("session_ids")
    return {"status": "ok", "request": result}


@app.patch("/api/admin/users/{user_id}")
async def api_admin_update_user(
    user_id: int,
    req: Request,
    authorization: str | None = Header(None),
):
    session = await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as e:
        raise HTTPException(400, "invalid JSON body") from e
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    role = body.get("role")
    approved = body.get("approved")
    disabled = body.get("disabled")
    allow_second_device = body.get("allow_second_device")
    if role != "user":
        raise HTTPException(400, "managed accounts must have the user role")
    if not isinstance(approved, bool) or not isinstance(disabled, bool):
        raise HTTPException(400, "approved and disabled must be boolean")
    if allow_second_device is not None and not isinstance(allow_second_device, bool):
        raise HTTPException(400, "allow_second_device must be boolean")
    if user_id == session["user_id"]:
        raise HTTPException(400, "System Admin accounts cannot be changed here")
    try:
        user = await AUTH_STORE.update_user(
            user_id,
            role=role,
            approved=approved,
            disabled=disabled,
            allow_second_device=allow_second_device,
        )
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    revoked_session_ids = user.pop("revoked_session_ids", [])
    await _close_auth_session_sockets(revoked_session_ids)
    if not approved or disabled:
        session_ids = await AUTH_STORE.session_ids_for_user(user_id)
        await AUTH_STORE.revoke_user_sessions(user_id)
        await _close_auth_session_sockets(session_ids)
    return {"status": "ok", "user": _admin_user_json(user)}


@app.post("/api/admin/users/{user_id}/password")
async def api_admin_reset_password(
    user_id: int,
    req: Request,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as e:
        raise HTTPException(400, "invalid JSON body") from e
    password = body.get("password") if isinstance(body, dict) else None
    if not isinstance(password, str) or len(password) < 8 or len(password) > 1024:
        raise HTTPException(400, "password must be 8-1024 characters")
    if not await AUTH_STORE.reset_user_password(user_id, password):
        raise HTTPException(404, "user not found")
    session_ids = await AUTH_STORE.session_ids_for_user(user_id)
    await AUTH_STORE.revoke_user_sessions(user_id)
    await _close_auth_session_sockets(session_ids)
    return {"status": "ok"}


@app.post("/api/admin/users/{user_id}/revoke-sessions")
async def api_admin_revoke_sessions(
    user_id: int,
    authorization: str | None = Header(None),
):
    session = await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    if user_id == session["user_id"]:
        raise HTTPException(400, "you cannot revoke your own current session")
    session_ids = await AUTH_STORE.session_ids_for_user(user_id)
    revoked = await AUTH_STORE.revoke_user_sessions(user_id)
    await _close_auth_session_sockets(session_ids)
    return {"status": "ok", "revoked": revoked}


@app.post("/api/admin/users/{user_id}/device/reset")
async def api_admin_reset_user_device(
    user_id: int,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    session_ids = await AUTH_STORE.reset_user_device(user_id)
    if session_ids is None:
        raise HTTPException(404, "user not found")
    await _close_auth_session_sockets(session_ids)
    return {"status": "ok", "device_mac": None, "revoked": len(session_ids)}


@app.put("/api/admin/users/{user_id}/device")
async def api_admin_set_user_device(
    user_id: int,
    req: Request,
    authorization: str | None = Header(None),
):
    await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(400, "invalid JSON body") from error
    device_mac = body.get("device_mac") if isinstance(body, dict) else None
    try:
        device_mac = normalize_device_mac(device_mac)
        result = await AUTH_STORE.set_user_device_mac(user_id, device_mac)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if result is None:
        raise HTTPException(404, "user not found")
    await _close_auth_session_sockets(result["session_ids"])
    return {
        "status": "ok",
        "device_mac": result["device_mac"],
        "revoked": len(result["session_ids"]),
    }


@app.delete("/api/admin/users/{user_id}")
async def api_admin_delete_user(
    user_id: int,
    authorization: str | None = Header(None),
):
    session = await _require_project_admin(authorization)
    assert AUTH_STORE is not None
    session_ids = await AUTH_STORE.session_ids_for_user(user_id)
    try:
        deleted = await AUTH_STORE.delete_user(user_id, session["user_id"])
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not deleted:
        raise HTTPException(404, "user not found")
    await _close_auth_session_sockets(session_ids)
    return {"status": "ok"}


@app.post("/api/service/validate")
async def api_validate_service_key(
    req: Request,
    authorization: str | None = Header(None),
):
    if AUTH_STORE is None:
        raise HTTPException(503, "database authentication is not configured")
    auth_token = _bearer_value(authorization)
    session = await AUTH_STORE.find_session(auth_token)
    if session is None:
        raise HTTPException(401, "invalid or expired session")
    elif (
        session["role"] == "project_admin"
        and session.get("client_type") != "desktop"
    ):
        raise HTTPException(403, "System Admin service keys require a desktop session")
    try:
        body = await req.json()
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "invalid JSON body")
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")

    category = body.get("category")
    service_key = body.get("service_key")
    if not isinstance(category, str) or category not in SERVICE_KEY_CATEGORIES:
        raise HTTPException(400, "invalid service category")
    if not isinstance(service_key, str) or not service_key.strip():
        raise HTTPException(400, "service_key required")
    service_key = service_key.strip()
    if await AUTH_STORE.validate_service_key(
        session["user_id"], category, service_key
    ):
        return {"status": "ok", "valid": True}
    raise HTTPException(403, "invalid service key for this account and category")


# ═══════════════════════════════════════════════════════════
#  WS /relay  — accept-then-close + match_key validation
# ═══════════════════════════════════════════════════════════
@app.websocket("/relay")
async def relay_ws(ws: WebSocket):
    token = ws.query_params.get("token", "")
    ticket = ws.query_params.get("ticket", "")
    role = ws.query_params.get("role", "panel").lower()

    await ws.accept()                                    # accept first

    auth_session_id = None
    if ticket:
        if role != "panel" or AUTH_STORE is None:
            await ws.close(code=4401, reason="invalid WebSocket ticket")
            return
        try:
            auth_session = await AUTH_STORE.consume_ticket(ticket)
        except Exception as e:
            log.error("WebSocket ticket validation failed: %s", _scrub(e))
            await ws.close(code=1011, reason="authentication unavailable")
            return
        if auth_session is None:
            await ws.close(code=4401, reason="invalid or expired WebSocket ticket")
            return
        auth_session_id = auth_session["session_id"]
        token = f"app:{auth_session_id}"
        _AUTH_WS_SESSIONS.setdefault(auth_session_id, set()).add(ws)
    elif not check_user_key(token):
        await ws.close(code=4401, reason="invalid user key")
        return

    sess = _session(token)

    # ── CLICKER ─────────────────────────────────────────
    if role == "clicker":
        sess.clickers[ws] = ""
        log.info("clicker connected: user=%s...", token[:10])

        try:
            while True:
                raw = await ws.receive_text()
                if raw == "ping":
                    await ws.send_text("pong")
                    continue
                try:
                    m = json.loads(raw)
                except Exception:
                    continue
                t = m.get("type")
                if t == "watch":
                    new_key = (m.get("key") or "").strip()
                    if new_key and not _valid_match_key(new_key):
                        log.warning("clicker watch: invalid key %r", new_key)
                        continue
                    sess.clickers[ws] = new_key
                    log.info("clicker watch: user=%s... key=%s",
                             token[:10], new_key or "(none)")
                    if new_key:
                        obj = _lr_get(LATEST_OBJ, new_key)
                        if obj:
                            try:
                                await ws.send_text(_dumps(_fresh(obj)))
                            except Exception:
                                pass
                elif t == "ping":
                    await ws.send_text("pong")
        except WebSocketDisconnect:
            pass
        except Exception as e:
            log.warning("clicker err: %s", _scrub(e))
        finally:
            sess.clickers.pop(ws, None)
            if auth_session_id:
                _AUTH_WS_SESSIONS.get(auth_session_id, set()).discard(ws)
            _maybe_cleanup_session(token)
            log.info("clicker disconnected: user=%s...", token[:10])
        return

    # ── PANEL ───────────────────────────────────────────
    sess.panels[ws] = ""
    log.info("panel connected: user=%s... (%d panels)", token[:10], len(sess.panels))
    try:
        while True:
            raw = await ws.receive_text()
            if raw == "ping":
                await ws.send_text("pong")
                continue
            if raw.startswith("watch:"):
                new_key = raw[6:].strip()
                if new_key and not _valid_match_key(new_key):
                    log.warning("panel watch: invalid key %r", new_key)
                    continue
                sess.panels[ws] = new_key
                log.info("watch: user=%s... key=%s", token[:10], new_key or "(none)")

                for clicker in list(sess.clickers):
                    sess.clickers[clicker] = new_key
                    try:
                        await clicker.send_text(
                            _dumps({"type": "watch", "key": new_key})
                        )
                    except Exception:
                        sess.clickers.pop(clicker, None)

                if new_key:
                    obj = _lr_get(LATEST_OBJ, new_key)
                    if obj:
                        await ws.send_text(_dumps(_fresh(obj)))
                    else:
                        _schedule(_send_baseline, ws, sess, new_key)
                continue
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        sess.panels.pop(ws, None)
        if auth_session_id:
            sockets = _AUTH_WS_SESSIONS.get(auth_session_id)
            if sockets:
                sockets.discard(ws)
                if not sockets:
                    _AUTH_WS_SESSIONS.pop(auth_session_id, None)
        _maybe_cleanup_session(token)
        log.info("panel disconnected: user=%s... (%d panels left)",
                 token[:10], len(sess.panels))


async def _send_baseline(ws: WebSocket, sess: UserSession, mid: str):
    if not REST_TOKEN:
        return
    if not _valid_match_key(mid):
        return
    if sess.panels.get(ws) != mid:
        return                                       # panel already moved on

    obj = _lr_get(LATEST_OBJ, mid)
    if obj is None:
        try:
            r = await client.get(f"{REST_BASE}/matches/{mid}/info",
                                 params={"token": REST_TOKEN})
            if not r.is_success:
                return
            resp = r.json().get("response") or {}
            mi = resp.get("match_info") if isinstance(resp.get("match_info"), dict) else resp
            if not isinstance(mi, dict) or not mi.get("match_id"):
                return
            obj = slim_match({"response": {"match_id": mid, "match_info": mi}}, time.time())
            obj["id"] = str(mid)
            _lr_put(LATEST_OBJ, mid, obj)
        except Exception as e:
            log.warning("baseline fetch failed %s: %s", mid, _scrub(e))
            return

    if sess.panels.get(ws) != mid:
        return
    try:
        await ws.send_text(_dumps(_fresh(obj)))
    except Exception:
        pass


# ═══════════════════════════════════════════════════════════
#  REST API
# ═══════════════════════════════════════════════════════════
@app.get("/api/matches")
async def api_matches(authorization: str | None = Header(None)):
    await _auth_header(authorization)
    merged: dict[str, dict] = {}

    for row in _rest["rows"]:
        merged[row["key"]] = dict(row)

    for k, row in FIX.items():
        is_stub = str(row.get("title", "")).startswith("Match ") and not row.get("format")
        if is_stub and k in merged:
            continue
        if k in merged:
            base = merged[k]
            for kk, vv in row.items():
                if vv not in (None, "", {}):
                    base[kk] = vv
        else:
            merged[k] = dict(row)

    order = {"started": 0, "not_started": 1, "completed": 2, "cancelled": 3}
    matches = sorted(merged.values(), key=lambda r: order.get(r.get("status"), 9))
    return {"status": "ok", "data": {"matches": matches}}


@app.get("/api/match/{match_key}")
async def api_match(match_key: str, authorization: str | None = Header(None)):
    await _auth_header(authorization)
    if not _valid_match_key(match_key):
        raise HTTPException(400, "invalid match key")

    # 1. fresh cache
    obj = _lr_get(LATEST_OBJ, match_key)
    if obj:
        age_ms = time.time() * 1000 - obj.get("_server_ts", 0)
        if age_ms < CACHE_FRESH_MS:
            return {"status": "ok", "data": _fresh(obj)}

    # 2. REST
    if REST_TOKEN:
        try:
            r = await client.get(f"{REST_BASE}/matches/{match_key}/info",
                                 params={"token": REST_TOKEN})
            if r.is_success:
                try:
                    resp = r.json().get("response") or {}
                except Exception:
                    resp = {}
                if not (isinstance(resp, dict) and resp.get("error")):
                    mi = resp.get("match_info") if isinstance(resp.get("match_info"), dict) else resp
                    if isinstance(mi, dict) and mi.get("match_id"):
                        obj = slim_match(
                            {"response": {"match_id": match_key, "match_info": mi}},
                            time.time(),
                        )
                        obj["id"] = str(match_key)
                        _lr_put(LATEST_OBJ, match_key, obj)
                        return {"status": "ok", "data": _fresh(obj)}
        except Exception as e:
            log.warning("baseline %s err: %s", match_key, _scrub(e))

    # 3. stale cache fallback
    if obj:
        return {"status": "ok", "data": _fresh(obj), "stale": True}

    # 4. FIX fallback
    fix = _lr_get(FIX, match_key)
    if fix:
        return {
            "status": "ok",
            "data": {
                "t": "match", "id": str(match_key),
                "_server_ts": time.time() * 1000,
                "status": fix.get("status", "started"),
                "fmt": fix.get("format", ""),
                "title": fix.get("title", ""),
                "a": {"name": fix.get("teams", {}).get("a", {}).get("name", "")},
                "b": {"name": fix.get("teams", {}).get("b", {}).get("name", "")},
                "score": None, "comm": [],
            },
        }

    return JSONResponse(
        {"status": "error", "message": "match info not available"},
        status_code=404,
    )


@app.post("/api/click")
async def api_click(req: Request, authorization: str | None = Header(None)):
    user_key = await _auth_header(authorization)
    try:
        body = await req.json()
    except Exception:
        body = {}

    sess = _sessions.get(user_key)
    delivered = False
    clicker = next(reversed(sess.clickers), None) if sess and sess.clickers else None
    if clicker is not None:
        try:
            await clicker.send_text(_dumps({"type": "manual_click", "payload": body}))
            delivered = True
        except Exception:
            pass
    return {"status": "ok", "delivered": delivered}


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "push_connected": UP["connected"],
        "push_msgs": UP["msgs"],
        "push_last_age_s": round(time.time() - UP["last"], 1) if UP["last"] else None,
        "matches_cached": len(LATEST_OBJ),
        "fixtures_cached": len(FIX),
        "rest_token_set": bool(REST_TOKEN),
        "rest_cache_age_s": round(time.time() - _rest["ts"], 1) if _rest["ts"] else None,
        "rest_rows": len(_rest["rows"]),
        "sessions": len(_sessions),
        "users_online": len([s for s in _sessions.values() if s.panels or s.clickers]),
        "panels_total": sum(len(s.panels) for s in _sessions.values()),
        "clickers_total": sum(len(s.clickers) for s in _sessions.values()),
        "dispatch_backlog": len(_dispatch_tasks),
        "users_loaded": len(USERS),
        "hashed_users": len(_HASH_INDEX),
    }


# ═══════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "server:app",
        host=HOST,
        port=PORT,
        workers=1,
        access_log=False,
        log_level="warning",
        ws_per_message_deflate=False,
    )