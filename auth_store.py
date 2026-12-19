import asyncio
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
from cryptography.fernet import Fernet, InvalidToken


SESSION_TTL = timedelta(hours=12)
TICKET_TTL = timedelta(seconds=30)
DEVICE_CLAIM_TTL = timedelta(minutes=10)
PROJECT_ADMIN_DOWNLOAD_TTL = timedelta(minutes=5)
PASSWORD_RESET_TTL = timedelta(minutes=30)
PASSWORD_RESET_CONFIRMATION_TTL = timedelta(minutes=10)
PASSWORD_RESET_CONFIRMATION_MAX_ATTEMPTS = 5
PASSWORD_RESET_CONFIRMATION_MAX_SENDS = 3
ENTITY_PUSH_TOKEN_KEY = "entitysports_push_token"
_DEVICE_MAC_RE = re.compile(r"^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$")
SUBSCRIPTION_PLAN_DAYS = {"monthly": 30, "yearly": 365}
SERVICE_PLAN_MONTHS = (1, 3, 6, 12)
SERVICE_PLAN_PRICES_USD = {
    1: {1: 120, 3: 300, 6: 650, 12: 1100},
    2: {1: 220, 3: 600, 6: 1300, 12: 2200},
    3: {1: 300, 3: 800, 6: 1500, 12: 2800},
}
SERVICE_KEY_CATEGORIES = {
    "delivery": "Delivery",
    "wicket": "Wicket",
    "batsman": "Batsman",
}
SERVICE_PAYMENT_METHODS = {"binance", "card"}
LANDING_CONTENT_SETTING_KEY = "landing_page_content"
_PREVIOUS_DEFAULT_DEMO_VIDEO_URLS = (
    "/landing-media/d8db5a5b4451d9a8b45ecadac6c6db81.mp4",
    "/landing-media/225464303faa4126837080c5b07928e9.mp4",
)
LANDING_BRAND_LOGOS = {
    "visa": "/brand-assets/visa.svg",
    "mastercard": "/brand-assets/mastercard.svg",
    "binance": "/brand-assets/binance.svg",
    "telegram": "/brand-assets/telegram.svg",
    "whatsapp": "/brand-assets/whatsapp.svg",
    "email": "/brand-assets/email.svg",
    "live-chat": "/brand-assets/live-chat.svg",
}
DEFAULT_LANDING_CONTENT = {
    "brand_name": "Spider X",
    "logo_url": "",
    "hero_kicker": "CRICKET AUTOMATION ENGINE",
    "hero_title": "Follow the match. Let Spider X handle the clicks.",
    "hero_description": (
        "A Windows desktop tool for configured cricket markets, with separate "
        "Delivery, Wicket and Batsman engines and account-bound service keys."
    ),
    "home_video_url": "/landing-media/demo_video.mp4",
    "demo_video_url": "/landing-media/demo_video.mp4",
    "features_title": "One workspace for your cricket engines",
    "features_intro": "Choose an engine that matches the market you use.",
    "features": [
        {
            "id": "delivery",
            "title": "Delivery",
            "description": "Configure the Delivery Run Over/Under engine for your selected match.",
        },
        {
            "id": "wicket",
            "title": "Wicket",
            "description": "Use a separate Wicket in Fall engine with its own category-specific key.",
        },
        {
            "id": "batsman",
            "title": "Batsman",
            "description": "Set up the Batsman Under engine independently from the other categories.",
        },
    ],
    "plan_title": "Choose a plan that fits your setup",
    "plan_description": (
        "Public visitors can compare prices. Sign up and log in to submit a "
        "purchase; System Admin checks payment proof before keys are issued."
    ),
    "download_title": "Download Spider X",
    "download_description": (
        "Download access requires an account with at least one active, "
        "System-Admin-approved service key."
    ),
    "tutorial_title": "Step-by-step tutorial",
    "tutorial_description": (
        "Follow these guides to navigate and use the Spider X Windows control panel. "
        "Screenshots use example values only; no live match or automation is shown."
    ),
    "user_management_title": "User Management",
    "user_management_description": (
        "Sign up or log in to buy plans, access tutorials, and manage your keys."
    ),
    "contact_title": "Contact us",
    "contact_description": "Choose a contact channel.",
    "footer_description": "An automated AI tool for cricket-market workflows.",
    "risk_notice": (
        "Spider X is an automated AI tool, not financial advice. Results are not "
        "guaranteed. Users are responsible for their decisions and transactions."
    ),
    "terms_of_use_text": (
        "Spider X is an automated AI tool intended to assist with cricket-market "
        "workflows. It is not financial, investment, betting, or legal advice. "
        "AI and automation can produce inaccurate, delayed, or unintended actions; "
        "no outcome, profit, uninterrupted availability, or successful execution "
        "is guaranteed.\n\n"
        "You decide whether and how to use Spider X. You are responsible for your "
        "decisions, funds, transactions, compliance with local laws, and the rules "
        "of any third-party platform you use. Use only with funds you can afford "
        "to lose.\n\n"
        "Keep your password and service keys private. Service keys are account-bound "
        "and limited to the approved plan. Do not share, resell, bypass access "
        "controls, interfere with the service, or use Spider X unlawfully. Access "
        "may be restricted for misuse or security concerns.\n\n"
        "Plan access begins only after payment proof is reviewed and approved, and "
        "applies for the displayed duration. External market or platform "
        "availability may affect operation."
    ),
    "privacy_policy_text": (
        "To operate accounts, we collect details you submit such as your full name, "
        "username, email, country, and city, plus a password hash. If you choose a "
        "profile image, we store it. If you explicitly consent to device registration, "
        "the app sends a device MAC address for account and device binding. For manual "
        "payment review, we store transaction references and uploaded payment proof. "
        "Password recovery sends a single-use six-digit code to the registered "
        "email address; reset challenges and codes are stored as hashes, and the "
        "code expires after 10 minutes. We also "
        "process service keys, plan status, and limited session and security data to "
        "provide access and investigate abuse.\n\n"
        "This data is used to manage accounts, authenticate users, review payments, "
        "provide support, enforce account-bound keys and device limits, and protect "
        "the service. Access is limited to authorized operators who need it. Spider X "
        "does not require your card PIN, account password, wallet recovery phrase, or "
        "full card number in a payment screenshot; never send those details.\n\n"
        "Data may be retained as needed to provide the service, maintain security, "
        "resolve payment disputes, and meet legal obligations. Links to Telegram, "
        "live chat, email, or third-party payment services are governed by those "
        "providers' own privacy policies. For questions or a data request, use the "
        "support links in the footer. Some records may need to be kept for outstanding "
        "orders or legal reasons."
    ),
    "refund_policy_text": (
        "Review the plan, duration, and amount before paying. Use only the payment "
        "methods shown on the site. Never send a card PIN, account password, or "
        "wallet recovery phrase. Include an accurate transaction reference and clear "
        "payment proof. An administrator manually reviews each payment; plan access "
        "and service keys are issued only after payment is verified and approved.\n\n"
        "If a payment is duplicated, the amount or method is wrong, or an approved "
        "plan is not delivered, contact support with the transaction reference before "
        "submitting another order. Refund requests for unfulfilled orders are reviewed "
        "individually. Once plan access or service keys have been issued or activated, "
        "payments are generally non-refundable, except where required by applicable "
        "law or where the service cannot be provided. This policy does not limit any "
        "mandatory consumer rights."
    ),
    "footer_text": "© 2026 Spider X. All rights reserved.",
    "contacts": [
        {
            "id": "telegram",
            "label": "Telegram",
            "url": "",
            "logo_url": LANDING_BRAND_LOGOS["telegram"],
        },
        {
            "id": "whatsapp",
            "label": "WhatsApp",
            "url": "",
            "logo_url": LANDING_BRAND_LOGOS["whatsapp"],
        },
        {
            "id": "email",
            "label": "Email",
            "url": "",
            "logo_url": LANDING_BRAND_LOGOS["email"],
        },
        {
            "id": "live-chat",
            "label": "Live chat",
            "url": "",
            "logo_url": LANDING_BRAND_LOGOS["live-chat"],
        },
    ],
    "prices_usd": {
        "1": {"1": 120, "3": 300, "6": 650, "12": 1100},
        "2": {"1": 220, "3": 600, "6": 1300, "12": 2200},
        "3": {"1": 300, "3": 800, "6": 1500, "12": 2800},
    },
    "payment_methods": [
        {
            "id": "visa",
            "label": "Visa",
            "enabled": False,
            "instructions": "",
            "payment_url": "",
            "logo_url": LANDING_BRAND_LOGOS["visa"],
            "qr_url": "",
        },
        {
            "id": "mastercard",
            "label": "Mastercard",
            "enabled": False,
            "instructions": "",
            "payment_url": "",
            "logo_url": LANDING_BRAND_LOGOS["mastercard"],
            "qr_url": "",
        },
        {
            "id": "binance",
            "label": "Binance Pay",
            "enabled": False,
            "instructions": "",
            "payment_url": "",
            "logo_url": LANDING_BRAND_LOGOS["binance"],
            "qr_url": "",
        },
    ],
    "tutorials": [
        {
            "id": "install",
            "title": "Get access and install",
            "summary": "Download access requires an active, System-Admin-approved service key.",
            "steps": [
                "Sign in to your Spider X account on the landing page.",
                "Make sure your service key is active and approved.",
                "Download and run the Windows installer.",
                "Open Spider X and sign in with your app account.",
            ],
            "image_url": "/landing-media/ea8804f6ffb38edbe13884388415cbc2.png",
        },
        {
            "id": "navigation",
            "title": "Navigate the control panel",
            "summary": (
                "A map of the Spider X Windows app: setup is on the left, match and "
                "engine panels are in the center, and monitoring is on the right."
            ),
            "steps": [
                "1. Navigation (left): optionally configure PROXY, enter a website you are "
                "authorized to use, then choose LAUNCH.",
                "2. Paste the match page URL and choose VERIFY. In Fixture, refresh and "
                "select the same match; compare both match keys and the format before "
                "choosing LOCK.",
                "3. Viewport shows the selected match state. Fixture lists the server "
                "matches available to select.",
                "4. Engine contains Delivery, Wicket, and Batsman controls. Use the "
                "category that matches your own service key; the screenshot does not "
                "start an engine.",
                "5. Terminal shows app messages. Event management, Indicator, and Latency "
                "on the right display session status and metrics.",
                "6. The top-right controls differ: Pause pauses clickers but leaves "
                "browser windows open; Kill stops clicker processes; Stop ends the live "
                "listener and all clickers.",
                "On narrower windows, use the hamburger menu to jump to Viewport, Fixture, "
                "Engine, Event management, Indicator, and Latency.",
            ],
            "image_url": "/landing-media/7303020324f59004cc05f6b9f814ba6a.png",
        },
        {
            "id": "launch",
            "title": "Launch your website",
            "summary": "Open the website you are authorized to use from the desktop app.",
            "steps": [
                "Enter the authorized website URL in the Website URL field.",
                "Select Launch and wait for the browser to open.",
                "Keep the app and browser available while you set up the match.",
            ],
            "image_url": "/landing-media/5a88ef4a04b8148a864ccd9f073e9687.png",
        },
        {
            "id": "match",
            "title": "Verify and lock a match",
            "summary": "Pair the verified website match with its corresponding server fixture before starting an engine.",
            "steps": [
                "Copy the match page URL from the browser and paste it into Match URL.",
                "Select Verify to create the Site Match Key.",
                "Refresh the fixture list and select the corresponding match to set the Server Match Key and format.",
                "Check that both keys identify the same match, then select Lock.",
                "Unlocking to change matches stops the clickers before the match keys change.",
            ],
            "image_url": "/landing-media/959778c0bb0ac2b386049a6c8f89f081.png",
        },
        {
            "id": "fixture-engine-flow",
            "title": "From Fixture to Engine",
            "summary": (
                "Pair the website match with its server fixture, activate it in the "
                "Viewport, then check the Engine prerequisites."
            ),
            "steps": [
                "Choose Refresh in Fixture to load server matches. KEY, TEAMS, FORMAT, and "
                "STATUS describe each row; refreshing does not start automation.",
                "Verify the website match URL to create the Site Match Key, then select "
                "the matching Fixture row to fill the Server Match Key and format.",
                "Compare both keys, teams, and format. The checkbox beside the fixture "
                "key activates that match in the Viewport.",
                "Lock only after confirming the website and server keys refer to the same "
                "match. A clicker also requires that locked server match to be active.",
                "Expand Delivery, Wicket, or Batsman and use the service key issued for "
                "that same category. SOLO uses the default single-candidate mode; HYBRID "
                "enables multi-candidate mode. Starting an Engine can trigger automated "
                "clicks, so verify the match and use a demo setup when learning.",
                "The next guide explains how to read the Indicator, Event management, and "
                "Latency panels after reports arrive.",
            ],
            "image_url": "/landing-media/8127db42da778c7cadcf865aad30184b.png",
        },
        {
            "id": "engine",
            "title": "Choose an engine and key",
            "summary": "Use the engine category that matches your active service key and configured market.",
            "steps": [
                "Choose Delivery, Wicket, or Batsman.",
                "Enter the active service key issued for that same category.",
                "Review your configuration, then choose Solo or Hybrid as appropriate.",
            ],
            "image_url": "/landing-media/f182d3387529da826576ebfaad9873d7.png",
        },
        {
            "id": "monitor",
            "title": "Monitor and control the session",
            "summary": "Review live status and understand the difference between Pause, Kill, and Stop.",
            "steps": [
                "Monitor the Viewport, Fixture, indicators, and Terminal.",
                "Pause all clickers to pause them while keeping browser windows open.",
                "Kill all clickers to stop clicker processes; Stop ends the live listener and all clickers.",
                "Max Clicks per Match is a warning-only monitor; it does not block clicks.",
            ],
            "image_url": "/landing-media/6788b28bbc73344b11f001fcd1a215dc.png",
        },
        {
            "id": "live-metrics",
            "title": "Read Indicator and timing panels",
            "summary": (
                "Understand the per-category counters and the separate latency "
                "measurements shown at the right of the control panel."
            ),
            "steps": [
                "Indicator tiles show reported counts for 0.5 OVER, 0.5 UNDER, WICKET, "
                "2/3 OVER, 4/6 OVER, and BATSMAN. Counts belong to the clicker match and "
                "reset when a clicker starts with a different match key; they are not "
                "probabilities or predictions.",
                "Indicator tiles are also buttons: clicking one sends that tile's action. Do not click a tile just to select or inspect it.",
                "Event management shows Res (server-to-clicker latency) and D, B, W (the "
                "latest reported click duration for Delivery, Batsman, and Wicket), in "
                "milliseconds.",
                "Latency shows S (EntitySports event to server) and C (server to clicker), in milliseconds. These are timing measurements, not match results.",
                "The screenshot is a disconnected demo with automation stopped. Zero or "
                "-- means no measurement is available yet; it does not prove a live "
                "connection has zero delay.",
            ],
            "image_url": "/landing-media/2fcd70f15ac2312fbf7b4c69229683cc.png",
        },
    ],
}

_LEGACY_DEFAULT_CONTACTS = [
    {"id": "telegram", "label": "Telegram", "url": ""},
    {"id": "live-chat", "label": "Live chat", "url": ""},
    {"id": "email", "label": "Email", "url": ""},
]
_LEGACY_DEFAULT_PAYMENT_METHODS = [
    {
        "id": "binance",
        "label": "Binance Pay",
        "enabled": False,
        "instructions": "",
        "payment_url": "",
        "qr_url": "",
    },
    {
        "id": "card",
        "label": "Card",
        "enabled": False,
        "instructions": "",
        "payment_url": "",
        "qr_url": "",
    },
]

_LEGACY_DEFAULT_LANDING_TUTORIALS = [
    {
        "id": "install",
        "title": "Install and sign in",
        "summary": "Download the installer after your service key is active, then open the app and sign in to your account.",
        "steps": [
            "Sign in to the landing page and open Download.",
            "Download and run the Windows installer.",
            "Open Spider X and sign in with your app account.",
        ],
        "image_url": "",
    },
    {
        "id": "engine",
        "title": "Choose your engine",
        "summary": "Select the engine category that matches the service key and market you plan to use.",
        "steps": [
            "Choose Delivery, Wicket, or Batsman in the app.",
            "Open the matching engine panel.",
            "Use only the service key for that category.",
        ],
        "image_url": "",
    },
    {
        "id": "key",
        "title": "Add your service key",
        "summary": "Copy an active key from your account and enter it in the matching engine's key field.",
        "steps": [
            "Open User Management and find Active plans & keys.",
            "Copy the key for the engine category you selected.",
            "Paste it into that same category's Service Key field in the app.",
        ],
        "image_url": "",
    },
    {
        "id": "match",
        "title": "Connect a match",
        "summary": "Follow the app's match setup controls, then monitor its status from the desktop workspace.",
        "steps": [
            "Open the match in your browser and copy its URL.",
            "Paste the URL into the app's Match URL field.",
            "Review the selected category and app status before starting.",
        ],
        "image_url": "",
    },
]
_LEGACY_DEFAULT_TUTORIAL_DESCRIPTION = (
    "Browse the steps below. Sign up to open each full guide. App screenshots "
    "will be added when the tutorial images are provided."
)
_SCREENSHOTLESS_DEFAULT_TUTORIAL_DESCRIPTION = (
    "Follow these guides to install the app, connect a match, choose an engine, "
    "and monitor its status."
)
_PREVIOUS_DEFAULT_TUTORIAL_IMAGES = {
    "install": "/landing-media/ea8804f6ffb38edbe13884388415cbc2.png",
    "navigation": "/landing-media/ae759b6af25f5e10bb5a02af901c83bc.png",
    "launch": "/landing-media/1c3a5e5304872f1329b5524001fd1cba.png",
    "match": "/landing-media/8e981680dfd260bef3bde29a0e393267.png",
    "fixture-engine-flow": "/landing-media/8e981680dfd260bef3bde29a0e393267.png",
    "engine": "/landing-media/b634231a43721cb69975758b2f321b76.png",
    "monitor": "/landing-media/376b641e4b76bda88cf2b28226c4b5bb.png",
    "live-metrics": "/landing-media/376b641e4b76bda88cf2b28226c4b5bb.png",
}


class DeviceMacMismatchError(Exception):
    def __init__(self, user_id: int, registered_mac: str):
        super().__init__("registered device MAC does not match")
        self.user_id = user_id
        self.registered_mac = registered_mac


class DeviceLimitExceededError(Exception):
    def __init__(self):
        super().__init__(
            "This account is approved for two simultaneous devices and both are in use."
        )


class ActivePlanDeviceRequiredError(Exception):
    def __init__(self):
        super().__init__(
            "A registered device is required while an active plan or service key is active."
        )


def normalize_device_mac(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("device MAC address is required")
    mac = value.strip().replace("-", ":").upper()
    if not _DEVICE_MAC_RE.fullmatch(mac):
        raise ValueError("device MAC address must contain six hexadecimal octets")
    return mac


def hash_password(password: str) -> str:
    if not password or len(password) > 1024:
        raise ValueError("password must be between 1 and 1024 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=1 << 14, r=8, p=1, dklen=32,
        maxmem=64 * 1024 * 1024,
    )
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def validate_user_password(password: str) -> None:
    if not isinstance(password, str) or not 8 <= len(password) <= 1024:
        raise ValueError("password must be between 8 and 1024 characters")


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt_hex, digest_hex = encoded.split("$")
        if algorithm != "scrypt":
            return False
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p), dklen=len(expected),
            maxmem=64 * 1024 * 1024,
        )
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthStore:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool
        encryption_key = os.environ.get("SERVICE_KEY_ENCRYPTION_KEY", "").strip()
        self.service_key_cipher = (
            Fernet(encryption_key.encode("ascii")) if encryption_key else None
        )

    @classmethod
    async def connect(cls, dsn: str):
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=10)
        store = cls(pool)
        await store.initialize()
        return store

    async def initialize(self) -> None:
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS app_users (
                id BIGSERIAL PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                device_mac TEXT,
                approved BOOLEAN NOT NULL DEFAULT FALSE,
                disabled BOOLEAN NOT NULL DEFAULT FALSE,
                allow_second_device BOOLEAN NOT NULL DEFAULT FALSE,
                role TEXT NOT NULL DEFAULT 'user',
                full_name TEXT,
                country TEXT,
                city TEXT,
                user_agreement_accepted_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS app_sessions (
                id UUID PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                token_hash TEXT NOT NULL UNIQUE,
                expires_at TIMESTAMPTZ NOT NULL,
                client_type TEXT NOT NULL DEFAULT 'legacy',
                device_mac TEXT,
                revoked_at TIMESTAMPTZ
            )
            """
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS app_project_admin_download_tokens (
                token_hash TEXT PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                expires_at TIMESTAMPTZ NOT NULL,
                consumed_at TIMESTAMPTZ,
                confirmation_code_hash TEXT,
                confirmation_expires_at TIMESTAMPTZ,
                confirmation_attempts SMALLINT NOT NULL DEFAULT 0,
                confirmation_requests SMALLINT NOT NULL DEFAULT 0,
                pending_password_hash TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS app_password_reset_tokens (
                token_hash TEXT PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                expires_at TIMESTAMPTZ NOT NULL,
                consumed_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        await self.pool.execute(
            "ALTER TABLE app_password_reset_tokens "
            "ADD COLUMN IF NOT EXISTS confirmation_code_hash TEXT"
        )
        await self.pool.execute(
            "ALTER TABLE app_password_reset_tokens "
            "ADD COLUMN IF NOT EXISTS confirmation_expires_at TIMESTAMPTZ"
        )
        await self.pool.execute(
            "ALTER TABLE app_password_reset_tokens "
            "ADD COLUMN IF NOT EXISTS confirmation_attempts SMALLINT NOT NULL DEFAULT 0"
        )
        await self.pool.execute(
            "ALTER TABLE app_password_reset_tokens "
            "ADD COLUMN IF NOT EXISTS confirmation_requests SMALLINT NOT NULL DEFAULT 0"
        )
        await self.pool.execute(
            "ALTER TABLE app_password_reset_tokens "
            "ADD COLUMN IF NOT EXISTS pending_password_hash TEXT"
        )
        await self.pool.execute(
            """
            CREATE INDEX IF NOT EXISTS app_project_admin_download_tokens_expiry_idx
            ON app_project_admin_download_tokens (expires_at)
            """
        )
        await self.pool.execute(
            """
            CREATE INDEX IF NOT EXISTS app_password_reset_tokens_user_created_idx
            ON app_password_reset_tokens (user_id, created_at DESC)
            """
        )
        await self.pool.execute(
            """
            CREATE INDEX IF NOT EXISTS app_password_reset_tokens_expiry_idx
            ON app_password_reset_tokens (expires_at)
            """
        )
        await self.pool.execute(
            "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS device_mac TEXT"
        )
        await self.pool.execute(
            """
            ALTER TABLE app_users
            ADD COLUMN IF NOT EXISTS allow_second_device BOOLEAN NOT NULL DEFAULT FALSE
            """
        )
        await self.pool.execute(
            "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS device_mac_consent_at TIMESTAMPTZ"
        )
        await self.pool.execute(
            "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS subscription_plan TEXT"
        )
        await self.pool.execute(
            "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS subscription_expires_at TIMESTAMPTZ"
        )
        await self.pool.execute(
            "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS profile_image TEXT"
        )
        await self.pool.execute(
            "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS full_name TEXT"
        )
        await self.pool.execute(
            "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS country TEXT"
        )
        await self.pool.execute(
            "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS city TEXT"
        )
        await self.pool.execute(
            """
            ALTER TABLE app_users
            ADD COLUMN IF NOT EXISTS user_agreement_accepted_at TIMESTAMPTZ
            """
        )
        await self.pool.execute(
            """
            WITH promoted AS (
                UPDATE app_users
                SET role = 'project_admin'
                WHERE id = (
                    SELECT id FROM app_users
                    WHERE role = 'admin' AND approved = TRUE AND disabled = FALSE
                    ORDER BY id
                    LIMIT 1
                )
                AND NOT EXISTS (
                    SELECT 1 FROM app_users WHERE role = 'project_admin'
                )
                RETURNING id
            )
            UPDATE app_sessions
            SET revoked_at = now()
            WHERE user_id IN (SELECT id FROM promoted) AND revoked_at IS NULL
            """
        )
        await self.pool.execute(
            "UPDATE app_users SET role = 'user' WHERE role = 'admin'"
        )
        await self.pool.execute(
            """
            ALTER TABLE app_sessions
            ADD COLUMN IF NOT EXISTS client_type TEXT NOT NULL DEFAULT 'legacy'
            """
        )
        await self.pool.execute(
            "ALTER TABLE app_sessions ADD COLUMN IF NOT EXISTS device_mac TEXT"
        )
        await self.pool.execute(
            """
            UPDATE app_sessions
            SET revoked_at = now()
            WHERE client_type = 'legacy' AND revoked_at IS NULL
            """
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS app_ws_tickets (
                ticket_hash TEXT PRIMARY KEY,
                session_id UUID NOT NULL REFERENCES app_sessions(id) ON DELETE CASCADE,
                expires_at TIMESTAMPTZ NOT NULL,
                consumed_at TIMESTAMPTZ
            )
            """
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        await self.pool.execute(
            "CREATE INDEX IF NOT EXISTS app_sessions_user_id_idx ON app_sessions(user_id)"
        )
        await self.pool.execute(
            "CREATE INDEX IF NOT EXISTS app_ws_tickets_session_id_idx ON app_ws_tickets(session_id)"
        )
        await self.pool.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS app_users_username_lower_idx "
            "ON app_users (lower(username))"
        )
        await self.pool.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS app_users_email_lower_idx "
            "ON app_users (lower(email))"
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS app_subscription_requests (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                plan TEXT NOT NULL CHECK (plan IN ('monthly', 'yearly')),
                payment_reference TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected')),
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                reviewed_at TIMESTAMPTZ,
                reviewed_by BIGINT REFERENCES app_users(id) ON DELETE SET NULL
            )
            """
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS app_plan_orders (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                key_count SMALLINT NOT NULL CHECK (key_count BETWEEN 1 AND 3),
                duration_months SMALLINT NOT NULL
                    CHECK (duration_months IN (1, 3, 6, 12)),
                categories TEXT[] NOT NULL,
                amount_usd INTEGER NOT NULL CHECK (amount_usd > 0),
                payment_method TEXT NOT NULL CHECK (payment_method IN ('binance', 'card')),
                payment_reference TEXT NOT NULL,
                payment_proof BYTEA NOT NULL,
                payment_proof_mime TEXT NOT NULL
                    CHECK (payment_proof_mime IN ('image/jpeg', 'image/png', 'image/webp')),
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected')),
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                reviewed_at TIMESTAMPTZ,
                reviewed_by BIGINT REFERENCES app_users(id) ON DELETE SET NULL
            )
            """
        )
        await self.pool.execute(
            """
            ALTER TABLE app_plan_orders
            DROP CONSTRAINT IF EXISTS app_plan_orders_payment_method_check
            """
        )
        await self.pool.execute(
            """
            ALTER TABLE app_plan_orders
            ADD CONSTRAINT app_plan_orders_payment_method_check
            CHECK (payment_method ~ '^[a-z][a-z0-9_-]{0,31}$')
            """
        )
        await self.pool.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS app_plan_orders_pending_user_idx
            ON app_plan_orders (user_id) WHERE status = 'pending'
            """
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS app_service_keys (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                order_id BIGINT REFERENCES app_plan_orders(id) ON DELETE CASCADE,
                category TEXT NOT NULL CHECK (category IN ('delivery', 'wicket', 'batsman')),
                key_hash TEXT NOT NULL UNIQUE,
                encrypted_secret BYTEA NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                expires_at TIMESTAMPTZ,
                revoked_at TIMESTAMPTZ
            )
            """
        )
        await self.pool.execute(
            "ALTER TABLE app_service_keys ALTER COLUMN order_id DROP NOT NULL"
        )
        await self.pool.execute(
            "ALTER TABLE app_service_keys ALTER COLUMN expires_at DROP NOT NULL"
        )
        await self.pool.execute(
            """
            CREATE INDEX IF NOT EXISTS app_service_keys_user_expiry_idx
            ON app_service_keys (user_id, expires_at)
            """
        )
        await self.pool.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS app_subscription_requests_pending_user_idx
            ON app_subscription_requests (user_id) WHERE status = 'pending'
            """
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS app_device_requests (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                device_mac TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected')),
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                reviewed_at TIMESTAMPTZ,
                reviewed_by BIGINT REFERENCES app_users(id) ON DELETE SET NULL
            )
            """
        )
        await self.pool.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS app_device_requests_pending_user_idx
            ON app_device_requests (user_id) WHERE status = 'pending'
            """
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS app_device_claims (
                claim_hash TEXT PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                device_mac TEXT NOT NULL,
                expected_device_mac TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                expires_at TIMESTAMPTZ NOT NULL,
                consumed_at TIMESTAMPTZ
            )
            """
        )
        await self.pool.execute(
            "CREATE INDEX IF NOT EXISTS app_device_claims_user_id_idx "
            "ON app_device_claims (user_id)"
        )

    async def seed_entity_push_token(self, token: str) -> None:
        token = token.strip()
        if not token:
            return
        if len(token) > 4096:
            raise ValueError("EntitySports push token must be 1-4096 characters")
        await self.pool.execute(
            """
            INSERT INTO app_settings (setting_key, setting_value)
            VALUES ($1, $2)
            ON CONFLICT (setting_key) DO NOTHING
            """,
            ENTITY_PUSH_TOKEN_KEY, token,
        )

    async def get_entity_push_token(self) -> str | None:
        return await self.pool.fetchval(
            "SELECT setting_value FROM app_settings WHERE setting_key = $1",
            ENTITY_PUSH_TOKEN_KEY,
        )

    async def set_entity_push_token(self, token: str) -> None:
        token = token.strip()
        if not token or len(token) > 4096:
            raise ValueError("EntitySports push token must be 1-4096 characters")
        await self.pool.execute(
            """
            INSERT INTO app_settings (setting_key, setting_value)
            VALUES ($1, $2)
            ON CONFLICT (setting_key) DO UPDATE
            SET setting_value = EXCLUDED.setting_value, updated_at = now()
            """,
            ENTITY_PUSH_TOKEN_KEY, token,
        )

    async def bootstrap_project_admin(
        self, username: str, email: str, password: str
    ) -> None:
        validate_user_password(password)
        password_hash = await asyncio.to_thread(hash_password, password)
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                existing = await connection.fetchrow(
                    """
                    SELECT id, role FROM app_users
                    WHERE lower(username) = lower($1) OR lower(email) = lower($2)
                    LIMIT 1
                    FOR UPDATE
                    """,
                    username.strip(), email.strip().lower(),
                )
                if existing:
                    if existing["role"] != "project_admin":
                        await connection.execute(
                            "UPDATE app_sessions SET revoked_at = now() "
                            "WHERE user_id = $1 AND revoked_at IS NULL",
                            existing["id"],
                        )
                    await connection.execute(
                        "UPDATE app_users SET role = 'project_admin' WHERE id = $1",
                        existing["id"],
                    )
                    return
                await connection.execute(
                    """
                    INSERT INTO app_users (username, email, password_hash, approved, role)
                    VALUES ($1, $2, $3, TRUE, 'project_admin')
                    ON CONFLICT DO NOTHING
                    """,
                    username.strip(), email.strip().lower(), password_hash,
                )

    async def register_user(
        self,
        username: str,
        email: str,
        password: str,
        full_name: str,
        country: str,
        city: str,
    ) -> dict:
        validate_user_password(password)
        password_hash = await asyncio.to_thread(hash_password, password)
        try:
            row = await self.pool.fetchrow(
                """
                INSERT INTO app_users (
                    username, email, password_hash, approved, role,
                    full_name, country, city, user_agreement_accepted_at
                )
                VALUES ($1, $2, $3, TRUE, 'user', $4, $5, $6, now())
                RETURNING username, email, role, full_name, country, city,
                          user_agreement_accepted_at
                """,
                username.strip(), email.strip().lower(), password_hash,
                full_name.strip(), country.strip(), city.strip(),
            )
        except asyncpg.UniqueViolationError as e:
            raise ValueError("Username or email is already registered") from e
        return dict(row)

    async def create_managed_user(
        self,
        username: str,
        email: str,
        password: str,
        *,
        role: str = "user",
        approved: bool = True,
        disabled: bool = False,
        subscription_plan: str | None = None,
    ) -> dict:
        if role != "user":
            raise ValueError("managed accounts must have the user role")
        if subscription_plan not in (None, *SUBSCRIPTION_PLAN_DAYS):
            raise ValueError("subscription plan must be monthly or yearly")
        validate_user_password(password)
        password_hash = await asyncio.to_thread(hash_password, password)
        subscription_expires_at = (
            datetime.now(timezone.utc)
            + timedelta(days=SUBSCRIPTION_PLAN_DAYS[subscription_plan])
            if subscription_plan else None
        )
        try:
            row = await self.pool.fetchrow(
                """
                INSERT INTO app_users (
                    username, email, password_hash, approved, disabled, role,
                    subscription_plan, subscription_expires_at
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                RETURNING id, username, email, approved, disabled, role, created_at,
                          device_mac, allow_second_device,
                          subscription_plan, subscription_expires_at
                """,
                username.strip(), email.strip().lower(), password_hash,
                approved, disabled, role, subscription_plan, subscription_expires_at,
            )
        except asyncpg.UniqueViolationError as e:
            raise ValueError("Username or email is already registered") from e
        return dict(row)

    async def list_users(self) -> list[dict]:
        rows = await self.pool.fetch(
            """
            SELECT u.id, u.username, u.email, u.approved, u.disabled,
                   u.role, u.created_at, u.device_mac, u.allow_second_device,
                   u.subscription_plan, u.subscription_expires_at,
                   COUNT(s.id) FILTER (
                       WHERE s.revoked_at IS NULL AND s.expires_at > now()
                   ) AS active_sessions
            FROM app_users u
            LEFT JOIN app_sessions s ON s.user_id = u.id
            WHERE u.role <> 'project_admin'
            GROUP BY u.id
            ORDER BY u.created_at DESC, u.id DESC
            """
        )
        return [dict(row) for row in rows]

    async def get_account(self, user_id: int) -> dict | None:
        user = await self.pool.fetchrow(
            """
            SELECT id, username, email, full_name, country, city, role,
                   profile_image, subscription_plan,
                   subscription_expires_at, device_mac, device_mac_consent_at,
                   allow_second_device
            FROM app_users WHERE id = $1
            """,
            user_id,
        )
        if user is None:
            return None
        subscription_request = await self.pool.fetchrow(
            """
            SELECT plan, payment_reference, status, created_at
            FROM app_subscription_requests
            WHERE user_id = $1 ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            user_id,
        )
        device_request = await self.pool.fetchrow(
            """
            SELECT device_mac, status, created_at
            FROM app_device_requests
            WHERE user_id = $1 ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            user_id,
        )
        result = dict(user)
        active_sessions = await self.pool.fetch(
            """
            SELECT device_mac FROM app_sessions
            WHERE user_id = $1 AND client_type = 'desktop'
              AND revoked_at IS NULL AND expires_at > now()
              AND device_mac IS NOT NULL
            """,
            user_id,
        )
        result["active_device_macs"] = list(dict.fromkeys(
            normalize_device_mac(row["device_mac"])
            for row in active_sessions
            if row["device_mac"]
        ))
        result["active_desktop_sessions"] = len(active_sessions)
        result["subscription_request"] = (
            dict(subscription_request) if subscription_request else None
        )
        result["device_request"] = dict(device_request) if device_request else None
        plan_orders = await self.pool.fetch(
            """
            SELECT id, key_count, duration_months, categories, amount_usd,
                   payment_method, payment_reference, status, created_at, reviewed_at
            FROM app_plan_orders
            WHERE user_id = $1
            ORDER BY created_at DESC, id DESC
            LIMIT 20
            """,
            user_id,
        )
        result["plan_orders"] = [dict(row) for row in plan_orders]
        service_keys = await self.pool.fetch(
            """
            SELECT id, order_id, category, encrypted_secret, created_at,
                   expires_at, revoked_at,
                   CASE
                       WHEN revoked_at IS NOT NULL THEN 'revoked'
                       WHEN expires_at IS NULL OR expires_at > now() THEN 'active'
                       ELSE 'expired'
                   END AS status
            FROM app_service_keys
            WHERE user_id = $1
            ORDER BY created_at DESC, id DESC
            """,
            user_id,
        )
        if service_keys and self.service_key_cipher is None:
            raise RuntimeError("SERVICE_KEY_ENCRYPTION_KEY is required to reveal service keys")
        result["service_keys"] = []
        for row in service_keys:
            service_key = dict(row)
            encrypted_secret = service_key.pop("encrypted_secret")
            try:
                service_key["service_key"] = self.service_key_cipher.decrypt(
                    encrypted_secret
                ).decode("ascii")
            except (InvalidToken, UnicodeDecodeError) as error:
                raise RuntimeError("stored service key could not be decrypted") from error
            result["service_keys"].append(service_key)
        return result

    async def get_payment_settings(self) -> dict:
        rows = await self.pool.fetch(
            """
            SELECT setting_key, setting_value
            FROM app_settings
            WHERE setting_key IN (
                'payment_binance_instructions',
                'payment_binance_qr_data_url',
                'payment_card_url',
                'payment_card_instructions'
            )
            """
        )
        settings = {row["setting_key"]: row["setting_value"] for row in rows}
        return {
            "binance_instructions": settings.get("payment_binance_instructions", ""),
            "binance_qr_data_url": settings.get("payment_binance_qr_data_url", ""),
            "card_url": settings.get("payment_card_url", ""),
            "card_instructions": settings.get("payment_card_instructions", ""),
        }

    async def get_landing_content(self) -> dict:
        rows = await self.pool.fetch(
            """
            SELECT setting_key, setting_value
            FROM app_settings
            WHERE setting_key IN (
                'landing_page_content',
                'payment_binance_instructions',
                'payment_binance_qr_data_url',
                'payment_card_url',
                'payment_card_instructions'
            )
            """
        )
        settings = {row["setting_key"]: row["setting_value"] for row in rows}
        stored_content = settings.get(LANDING_CONTENT_SETTING_KEY)
        if stored_content is not None:
            try:
                content = json.loads(stored_content)
            except (TypeError, ValueError) as error:
                raise RuntimeError("stored landing page content is invalid JSON") from error
            if not isinstance(content, dict):
                raise RuntimeError("stored landing page content must be a JSON object")
            for field in (
                "market_guide_title",
                "market_guide_intro",
                "market_guide_risk",
                "market_guide_cards",
            ):
                content.pop(field, None)
            if isinstance(content.get("contacts"), dict):
                old_contacts = content["contacts"]
                content["contacts"] = [
                    {"id": "telegram", "label": "Telegram", "url": old_contacts.get("telegram_url", "")},
                    {"id": "whatsapp", "label": "WhatsApp", "url": ""},
                    {"id": "live-chat", "label": "Live chat", "url": old_contacts.get("live_chat_url", "")},
                    {
                        "id": "email",
                        "label": "Email",
                        "url": (
                            "mailto:" + old_contacts["email"]
                            if old_contacts.get("email") else ""
                        ),
                    },
                ]
            if content.get("contacts") == _LEGACY_DEFAULT_CONTACTS:
                content["contacts"] = copy.deepcopy(DEFAULT_LANDING_CONTENT["contacts"])
            if content.get("payment_methods") == _LEGACY_DEFAULT_PAYMENT_METHODS:
                content["payment_methods"] = copy.deepcopy(
                    DEFAULT_LANDING_CONTENT["payment_methods"]
                )
            if (
                content.get("tutorial_description")
                == _LEGACY_DEFAULT_TUTORIAL_DESCRIPTION
                and content.get("tutorials") == _LEGACY_DEFAULT_LANDING_TUTORIALS
            ):
                content["tutorial_description"] = DEFAULT_LANDING_CONTENT[
                    "tutorial_description"
                ]
                content["tutorials"] = copy.deepcopy(
                    DEFAULT_LANDING_CONTENT["tutorials"]
                )
                if not content.get("demo_video_url"):
                    content["demo_video_url"] = DEFAULT_LANDING_CONTENT[
                        "demo_video_url"
                    ]
                await self.pool.execute(
                    """
                    UPDATE app_settings
                    SET setting_value = $1
                    WHERE setting_key = $2
                    """,
                    json.dumps(content, separators=(",", ":"), ensure_ascii=False),
                    LANDING_CONTENT_SETTING_KEY,
                )
            else:
                added_tutorial_ids = {"fixture-engine-flow", "live-metrics"}
                previous_default_with_screenshots = [
                    tutorial
                    for tutorial in DEFAULT_LANDING_CONTENT["tutorials"]
                    if tutorial["id"] not in added_tutorial_ids
                ]
                previous_default_with_old_screenshots = copy.deepcopy(
                    DEFAULT_LANDING_CONTENT["tutorials"]
                )
                for tutorial in previous_default_with_old_screenshots:
                    old_image = _PREVIOUS_DEFAULT_TUTORIAL_IMAGES.get(
                        tutorial["id"]
                    )
                    if old_image:
                        tutorial["image_url"] = old_image
                previous_default_without_new_tutorials_with_old_screenshots = [
                    tutorial
                    for tutorial in previous_default_with_old_screenshots
                    if tutorial["id"] not in added_tutorial_ids
                ]
                previous_default_without_navigation_with_old_screenshots = [
                    tutorial
                    for tutorial in previous_default_without_new_tutorials_with_old_screenshots
                    if tutorial["id"] != "navigation"
                ]
                default_tutorials_without_screenshots = copy.deepcopy(
                    DEFAULT_LANDING_CONTENT["tutorials"]
                )
                for tutorial in default_tutorials_without_screenshots:
                    tutorial["image_url"] = ""
                previous_default_without_new_tutorials = [
                    tutorial
                    for tutorial in default_tutorials_without_screenshots
                    if tutorial["id"] not in added_tutorial_ids
                ]
                previous_default_without_navigation = [
                    tutorial
                    for tutorial in previous_default_without_new_tutorials
                    if tutorial["id"] != "navigation"
                ]
                previous_default_without_navigation_with_screenshots = [
                    tutorial
                    for tutorial in previous_default_with_screenshots
                    if tutorial["id"] != "navigation"
                ]
                if content.get("tutorials") in (
                    default_tutorials_without_screenshots,
                    previous_default_without_new_tutorials,
                    previous_default_without_navigation,
                    previous_default_with_screenshots,
                    previous_default_without_navigation_with_screenshots,
                    previous_default_with_old_screenshots,
                    previous_default_without_new_tutorials_with_old_screenshots,
                    previous_default_without_navigation_with_old_screenshots,
                ):
                    content["tutorials"] = copy.deepcopy(
                        DEFAULT_LANDING_CONTENT["tutorials"]
                    )
                    if (
                        content.get("tutorial_description")
                        == _SCREENSHOTLESS_DEFAULT_TUTORIAL_DESCRIPTION
                    ):
                        content["tutorial_description"] = DEFAULT_LANDING_CONTENT[
                            "tutorial_description"
                        ]
                    await self.pool.execute(
                        """
                        UPDATE app_settings
                        SET setting_value = $1
                        WHERE setting_key = $2
                        """,
                        json.dumps(
                            content,
                            separators=(",", ":"),
                            ensure_ascii=False,
                        ),
                        LANDING_CONTENT_SETTING_KEY,
                    )
            if (
                content.get("demo_video_url")
                in _PREVIOUS_DEFAULT_DEMO_VIDEO_URLS
            ):
                content["demo_video_url"] = DEFAULT_LANDING_CONTENT[
                    "demo_video_url"
                ]
                await self.pool.execute(
                    """
                    UPDATE app_settings
                    SET setting_value = $1
                    WHERE setting_key = $2
                    """,
                    json.dumps(content, separators=(",", ":"), ensure_ascii=False),
                    LANDING_CONTENT_SETTING_KEY,
                )
            if "home_video_url" not in content:
                content["home_video_url"] = (
                    content.get("demo_video_url")
                    or DEFAULT_LANDING_CONTENT["home_video_url"]
                )
                await self.pool.execute(
                    """
                    UPDATE app_settings
                    SET setting_value = $1
                    WHERE setting_key = $2
                    """,
                    json.dumps(content, separators=(",", ":"), ensure_ascii=False),
                    LANDING_CONTENT_SETTING_KEY,
                )
            merged_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
            merged_content.update(content)
            if merged_content.get("contact_title") == "Need help?":
                merged_content["contact_title"] = DEFAULT_LANDING_CONTENT[
                    "contact_title"
                ]
            for collection_name in ("contacts", "payment_methods"):
                collection = merged_content.get(collection_name)
                if not isinstance(collection, list):
                    continue
                for item in collection:
                    if not isinstance(item, dict):
                        continue
                    brand_logo = LANDING_BRAND_LOGOS.get(item.get("id"))
                    if brand_logo:
                        item["logo_url"] = brand_logo
                    elif "logo_url" not in item or item["logo_url"] == "":
                        item["logo_url"] = ""
            if merged_content.get("footer_text") == "Spider X · Cricket Automation":
                merged_content["footer_text"] = DEFAULT_LANDING_CONTENT["footer_text"]
            return merged_content

        content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        binance = next(
            method for method in content["payment_methods"]
            if method["id"] == "binance"
        )
        binance.update({
            "instructions": settings.get("payment_binance_instructions", ""),
            "qr_url": settings.get("payment_binance_qr_data_url", ""),
        })
        binance["enabled"] = bool(binance["instructions"] or binance["qr_url"])
        legacy_card_instructions = settings.get("payment_card_instructions", "")
        legacy_card_url = settings.get("payment_card_url", "")
        for method in content["payment_methods"]:
            if method["id"] in {"visa", "mastercard"}:
                method["instructions"] = legacy_card_instructions
                method["payment_url"] = legacy_card_url
                method["enabled"] = bool(legacy_card_instructions or legacy_card_url)
        return content

    async def set_landing_content(self, content: dict) -> None:
        await self.pool.execute(
            """
            INSERT INTO app_settings (setting_key, setting_value)
            VALUES ($1, $2)
            ON CONFLICT (setting_key) DO UPDATE
            SET setting_value = EXCLUDED.setting_value, updated_at = now()
            """,
            LANDING_CONTENT_SETTING_KEY,
            json.dumps(content, ensure_ascii=False, separators=(",", ":")),
        )

    async def set_payment_settings(self, settings: dict) -> None:
        setting_keys = {
            "binance_instructions": "payment_binance_instructions",
            "binance_qr_data_url": "payment_binance_qr_data_url",
            "card_url": "payment_card_url",
            "card_instructions": "payment_card_instructions",
        }
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                for field, key in setting_keys.items():
                    await connection.execute(
                        """
                        INSERT INTO app_settings (setting_key, setting_value)
                        VALUES ($1, $2)
                        ON CONFLICT (setting_key) DO UPDATE
                        SET setting_value = EXCLUDED.setting_value, updated_at = now()
                        """,
                        key, settings[field],
                    )

    async def create_plan_order(
        self,
        user_id: int,
        key_count: int,
        duration_months: int,
        categories: list[str],
        payment_method: str,
        payment_reference: str,
        payment_proof: bytes,
        payment_proof_mime: str,
    ) -> dict:
        if key_count not in SERVICE_PLAN_PRICES_USD:
            raise ValueError("key_count must be 1, 2, or 3")
        if duration_months not in SERVICE_PLAN_MONTHS:
            raise ValueError("duration_months must be 1, 3, 6, or 12")
        if (
            not isinstance(categories, list)
            or len(categories) != key_count
            or len(set(categories)) != key_count
            or any(category not in SERVICE_KEY_CATEGORIES for category in categories)
        ):
            raise ValueError("select a different service category for each key")
        if not isinstance(payment_method, str) or not re.fullmatch(
            r"[a-z][a-z0-9_-]{0,31}", payment_method
        ):
            raise ValueError("payment_method must be a valid configured method")
        if not isinstance(payment_reference, str):
            raise ValueError("payment_reference must be 1-128 characters")
        payment_reference = payment_reference.strip()
        if not payment_reference or len(payment_reference) > 128:
            raise ValueError("payment_reference must be 1-128 characters")
        if not payment_proof or payment_proof_mime not in {
            "image/jpeg", "image/png", "image/webp",
        }:
            raise ValueError("a valid payment screenshot is required")
        content = await self.get_landing_content()
        methods = content.get("payment_methods")
        selected_method = next((
            method for method in methods
            if isinstance(method, dict)
            and method.get("id") == payment_method
            and method.get("enabled") is True
        ), None) if isinstance(methods, list) else None
        if selected_method is None:
            raise ValueError("payment method is not enabled")
        if not any(
            selected_method.get(field)
            for field in ("instructions", "payment_url", "qr_url")
        ):
            raise ValueError("payment details are not configured for this method")
        try:
            amount_usd = content["prices_usd"][str(key_count)][str(duration_months)]
        except (KeyError, TypeError) as error:
            raise ValueError("plan price is not configured") from error
        if type(amount_usd) is not int or not 1 <= amount_usd <= 1_000_000:
            raise ValueError("plan price must be a whole USD amount from 1 to 1000000")
        try:
            row = await self.pool.fetchrow(
                """
                INSERT INTO app_plan_orders (
                    user_id, key_count, duration_months, categories, amount_usd,
                    payment_method, payment_reference, payment_proof,
                    payment_proof_mime
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                RETURNING id, key_count, duration_months, categories, amount_usd,
                          payment_method, payment_reference, status, created_at
                """,
                user_id, key_count, duration_months, categories, amount_usd,
                payment_method, payment_reference.strip(), payment_proof,
                payment_proof_mime,
            )
        except asyncpg.UniqueViolationError as error:
            raise ValueError("You already have a payment request waiting for review") from error
        return dict(row)

    async def list_plan_orders(self) -> list[dict]:
        rows = await self.pool.fetch(
            """
            SELECT o.id, o.user_id, u.username, u.email, o.key_count,
                   o.duration_months, o.categories, o.amount_usd,
                   o.payment_method, o.payment_reference, o.status, o.created_at
            FROM app_plan_orders o
            JOIN app_users u ON u.id = o.user_id
            WHERE o.status = 'pending'
            ORDER BY o.created_at, o.id
            """
        )
        return [dict(row) for row in rows]

    async def get_plan_order_proof(self, order_id: int) -> dict | None:
        row = await self.pool.fetchrow(
            """
            SELECT payment_proof, payment_proof_mime
            FROM app_plan_orders WHERE id = $1
            """,
            order_id,
        )
        return dict(row) if row else None

    async def review_plan_order(
        self,
        order_id: int,
        admin_user_id: int,
        *,
        approve: bool,
    ) -> dict | None:
        if approve and self.service_key_cipher is None:
            raise RuntimeError(
                "SERVICE_KEY_ENCRYPTION_KEY must be configured before approvals"
            )
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                order = await connection.fetchrow(
                    """
                    SELECT id, user_id, key_count, duration_months, categories, status
                    FROM app_plan_orders WHERE id = $1 FOR UPDATE
                    """,
                    order_id,
                )
                if order is None:
                    return None
                if order["status"] != "pending":
                    raise ValueError("payment request has already been reviewed")
                if approve:
                    for category in order["categories"]:
                        secret = "sx_" + secrets.token_urlsafe(32)
                        await connection.execute(
                            """
                            INSERT INTO app_service_keys (
                                user_id, order_id, category, key_hash,
                                encrypted_secret, expires_at
                            )
                            VALUES (
                                $1, $2, $3, $4, $5,
                                now() + make_interval(months => $6)
                            )
                            """,
                            order["user_id"], order_id, category,
                            hashlib.sha256(secret.encode("ascii")).hexdigest(),
                            self.service_key_cipher.encrypt(secret.encode("ascii")),
                            order["duration_months"],
                        )
                status = "approved" if approve else "rejected"
                await connection.execute(
                    """
                    UPDATE app_plan_orders
                    SET status = $2, reviewed_at = now(), reviewed_by = $3
                    WHERE id = $1
                    """,
                    order_id, status, admin_user_id,
                )
                return {
                    "id": order_id,
                    "user_id": order["user_id"],
                    "status": status,
                    "key_count": order["key_count"] if approve else 0,
                }

    async def ensure_project_admin_service_keys(self, user_id: int) -> list[dict]:
        if self.service_key_cipher is None:
            raise RuntimeError(
                "SERVICE_KEY_ENCRYPTION_KEY is required for System Admin service keys"
            )

        async with self.pool.acquire() as connection:
            async with connection.transaction():
                owner = await connection.fetchrow(
                    """
                    SELECT id FROM app_users
                    WHERE id = $1 AND role = 'project_admin'
                      AND approved = TRUE AND disabled = FALSE
                    FOR UPDATE
                    """,
                    user_id,
                )
                if owner is None:
                    raise LookupError("active System Admin account not found")

                rows = await connection.fetch(
                    """
                    SELECT category, encrypted_secret
                    FROM app_service_keys
                    WHERE user_id = $1 AND order_id IS NULL
                      AND revoked_at IS NULL AND expires_at IS NULL
                    ORDER BY id
                    FOR UPDATE
                    """,
                    user_id,
                )
                keys_by_category = {row["category"]: row for row in rows}
                keys = []
                for category in SERVICE_KEY_CATEGORIES:
                    row = keys_by_category.get(category)
                    if row is None:
                        secret = "sx_" + secrets.token_urlsafe(32)
                        await connection.execute(
                            """
                            INSERT INTO app_service_keys (
                                user_id, category, key_hash, encrypted_secret,
                                expires_at
                            )
                            VALUES ($1, $2, $3, $4, NULL)
                            """,
                            user_id,
                            category,
                            hashlib.sha256(secret.encode("ascii")).hexdigest(),
                            self.service_key_cipher.encrypt(secret.encode("ascii")),
                        )
                    else:
                        try:
                            secret = self.service_key_cipher.decrypt(
                                row["encrypted_secret"]
                            ).decode("ascii")
                        except (InvalidToken, UnicodeDecodeError) as error:
                            raise RuntimeError(
                                "stored System Admin service key could not be decrypted"
                            ) from error

                    keys.append({
                        "category": category,
                        "service_key": secret,
                        "expires_at": None,
                    })
                return keys

    async def validate_service_key(
        self,
        user_id: int,
        category: str,
        service_key: str,
    ) -> bool:
        digest = hashlib.sha256(service_key.encode("utf-8")).hexdigest()
        return bool(await self.pool.fetchval(
            """
            SELECT EXISTS (
                SELECT 1 FROM app_service_keys
                WHERE user_id = $1 AND category = $2 AND key_hash = $3
                  AND revoked_at IS NULL
                  AND (expires_at IS NULL OR expires_at > now())
            )
            """,
            user_id, category, digest,
        ))

    async def has_active_service_key(self, user_id: int) -> bool:
        return bool(await self.pool.fetchval(
            """
            SELECT EXISTS (
                SELECT 1 FROM app_service_keys
                WHERE user_id = $1 AND revoked_at IS NULL
                  AND (expires_at IS NULL OR expires_at > now())
            )
            """,
            user_id,
        ))

    async def update_profile_image(self, user_id: int, profile_image: str | None) -> bool:
        result = await self.pool.execute(
            "UPDATE app_users SET profile_image = $2 WHERE id = $1",
            user_id, profile_image,
        )
        return result.endswith(" 1")

    async def change_password(
        self,
        user_id: int,
        current_password: str,
        new_password: str,
        current_session_id: str,
    ) -> list[str] | None:
        validate_user_password(new_password)
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                user = await connection.fetchrow(
                    "SELECT password_hash FROM app_users WHERE id = $1 FOR UPDATE",
                    user_id,
                )
                if user is None or not await asyncio.to_thread(
                    verify_password, current_password, user["password_hash"]
                ):
                    return None
                password_hash = await asyncio.to_thread(hash_password, new_password)
                await connection.execute(
                    "UPDATE app_users SET password_hash = $2 WHERE id = $1",
                    user_id, password_hash,
                )
                await connection.execute(
                    """
                    UPDATE app_password_reset_tokens
                    SET consumed_at = now()
                    WHERE user_id = $1 AND consumed_at IS NULL
                    """,
                    user_id,
                )
                sessions = await connection.fetch(
                    """
                    UPDATE app_sessions SET revoked_at = now()
                    WHERE user_id = $1 AND id <> $2::uuid AND revoked_at IS NULL
                    RETURNING id::text AS id
                    """,
                    user_id, current_session_id,
                )
                return [row["id"] for row in sessions]

    async def create_password_reset_challenge(self, email: str) -> dict | None:
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                user = await connection.fetchrow(
                    """
                    SELECT id, email
                    FROM app_users
                    WHERE lower(email) = $1 AND approved = TRUE AND disabled = FALSE
                    FOR UPDATE
                    """,
                    email.strip().lower(),
                )
                if user is None:
                    return None
                recent_requests = await connection.fetchval(
                    """
                    SELECT count(*)
                    FROM app_password_reset_tokens
                    WHERE user_id = $1
                      AND created_at > now() - interval '15 minutes'
                    """,
                    user["id"],
                )
                if recent_requests >= 3:
                    return None
                await connection.execute(
                    """
                    UPDATE app_password_reset_tokens
                    SET consumed_at = now(),
                        confirmation_code_hash = NULL,
                        confirmation_expires_at = NULL,
                        pending_password_hash = NULL
                    WHERE user_id = $1 AND consumed_at IS NULL
                    """,
                    user["id"],
                )
                await connection.execute(
                    "DELETE FROM app_password_reset_tokens WHERE expires_at <= now()"
                )
                token = "prt_" + secrets.token_urlsafe(32)
                code = f"{secrets.randbelow(1_000_000):06d}"
                code_hash = await asyncio.to_thread(hash_password, code)
                expires_at = datetime.now(timezone.utc) + PASSWORD_RESET_TTL
                confirmation_expires_at = (
                    datetime.now(timezone.utc) + PASSWORD_RESET_CONFIRMATION_TTL
                )
                await connection.execute(
                    """
                    INSERT INTO app_password_reset_tokens (
                        token_hash, user_id, expires_at,
                        confirmation_code_hash, confirmation_expires_at,
                        confirmation_requests
                    )
                    VALUES ($1, $2, $3, $4, $5, 1)
                    """,
                    _token_hash(token),
                    user["id"],
                    expires_at,
                    code_hash,
                    confirmation_expires_at,
                )
        return {"email": user["email"], "token": token, "code": code}

    async def resend_password_reset_code(self, token: str) -> dict | None:
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                reset = await connection.fetchrow(
                    """
                    SELECT reset.user_id, users.email, reset.confirmation_requests
                    FROM app_password_reset_tokens AS reset
                    JOIN app_users AS users ON users.id = reset.user_id
                    WHERE reset.token_hash = $1 AND reset.consumed_at IS NULL
                      AND reset.expires_at > now()
                      AND reset.confirmation_code_hash IS NOT NULL
                      AND users.approved = TRUE AND users.disabled = FALSE
                    FOR UPDATE OF reset
                    """,
                    _token_hash(token),
                )
                if (
                    reset is None
                    or reset["confirmation_requests"]
                    >= PASSWORD_RESET_CONFIRMATION_MAX_SENDS
                ):
                    return None
                code = f"{secrets.randbelow(1_000_000):06d}"
                code_hash = await asyncio.to_thread(hash_password, code)
                await connection.execute(
                    """
                    UPDATE app_password_reset_tokens
                    SET confirmation_code_hash = $2,
                        confirmation_expires_at = $3,
                        confirmation_attempts = 0,
                        confirmation_requests = confirmation_requests + 1
                    WHERE token_hash = $1
                    """,
                    _token_hash(token),
                    code_hash,
                    datetime.now(timezone.utc) + PASSWORD_RESET_CONFIRMATION_TTL,
                )
        return {"email": reset["email"], "code": code}

    async def reset_password_with_confirmation_code(
        self, token: str, code: str, new_password: str
    ) -> list[str] | None:
        validate_user_password(new_password)
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                reset = await connection.fetchrow(
                    """
                    SELECT user_id, confirmation_code_hash,
                           confirmation_expires_at, confirmation_attempts
                    FROM app_password_reset_tokens
                    WHERE token_hash = $1 AND consumed_at IS NULL
                      AND expires_at > now()
                    FOR UPDATE
                    """,
                    _token_hash(token),
                )
                if (
                    reset is None
                    or reset["confirmation_code_hash"] is None
                    or reset["confirmation_expires_at"] is None
                    or reset["confirmation_expires_at"] <= datetime.now(timezone.utc)
                    or reset["confirmation_attempts"]
                    >= PASSWORD_RESET_CONFIRMATION_MAX_ATTEMPTS
                ):
                    return None
                if not await asyncio.to_thread(
                    verify_password, code, reset["confirmation_code_hash"]
                ):
                    await connection.execute(
                        """
                        UPDATE app_password_reset_tokens
                        SET confirmation_attempts = confirmation_attempts + 1
                        WHERE token_hash = $1
                        """,
                        _token_hash(token),
                    )
                    return None
                user_id = reset["user_id"]
                user = await connection.fetchrow(
                    """
                    SELECT id FROM app_users
                    WHERE id = $1 AND approved = TRUE AND disabled = FALSE
                    FOR UPDATE
                    """,
                    user_id,
                )
                if user is None:
                    return None
                password_hash = await asyncio.to_thread(hash_password, new_password)
                await connection.execute(
                    "UPDATE app_users SET password_hash = $2 WHERE id = $1",
                    user_id, password_hash,
                )
                await connection.execute(
                    """
                    UPDATE app_password_reset_tokens
                    SET consumed_at = now(),
                        confirmation_code_hash = NULL,
                        confirmation_expires_at = NULL,
                        pending_password_hash = NULL
                    WHERE user_id = $1 AND consumed_at IS NULL
                    """,
                    user_id,
                )
                sessions = await connection.fetch(
                    """
                    UPDATE app_sessions SET revoked_at = now()
                    WHERE user_id = $1 AND revoked_at IS NULL
                    RETURNING id::text AS id
                    """,
                    user_id,
                )
        return [row["id"] for row in sessions]

    async def request_subscription(
        self,
        user_id: int,
        plan: str,
        payment_reference: str,
    ) -> dict:
        if plan not in SUBSCRIPTION_PLAN_DAYS:
            raise ValueError("subscription plan must be monthly or yearly")
        try:
            row = await self.pool.fetchrow(
                """
                INSERT INTO app_subscription_requests (user_id, plan, payment_reference)
                VALUES ($1, $2, $3)
                RETURNING id, plan, payment_reference, status, created_at
                """,
                user_id, plan, payment_reference.strip(),
            )
        except asyncpg.UniqueViolationError as error:
            raise ValueError("A subscription request is already pending") from error
        return dict(row)

    async def set_user_subscription(
        self,
        user_id: int,
        plan: str,
        *,
        extend: bool = True,
    ) -> dict | None:
        if plan not in SUBSCRIPTION_PLAN_DAYS:
            raise ValueError("subscription plan must be monthly or yearly")
        if extend:
            expiry_expression = (
                "GREATEST(COALESCE(subscription_expires_at, now()), now()) "
                "+ make_interval(days => $3)"
            )
        else:
            expiry_expression = "now() + make_interval(days => $3)"
        row = await self.pool.fetchrow(
            f"""
            UPDATE app_users
            SET subscription_plan = $2,
                subscription_expires_at = {expiry_expression}
            WHERE id = $1
            RETURNING id, subscription_plan, subscription_expires_at
            """,
            user_id, plan, SUBSCRIPTION_PLAN_DAYS[plan],
        )
        return dict(row) if row else None

    async def list_subscription_requests(self) -> list[dict]:
        rows = await self.pool.fetch(
            """
            SELECT r.id, r.user_id, u.username, u.email, r.plan,
                   r.payment_reference, r.status, r.created_at
            FROM app_subscription_requests r
            JOIN app_users u ON u.id = r.user_id
            WHERE r.status = 'pending'
            ORDER BY r.created_at, r.id
            """
        )
        return [dict(row) for row in rows]

    async def review_subscription_request(
        self,
        request_id: int,
        admin_user_id: int,
        *,
        approve: bool,
    ) -> dict | None:
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                request = await connection.fetchrow(
                    """
                    SELECT id, user_id, plan, status
                    FROM app_subscription_requests WHERE id = $1 FOR UPDATE
                    """,
                    request_id,
                )
                if request is None:
                    return None
                if request["status"] != "pending":
                    raise ValueError("subscription request has already been reviewed")
                if approve:
                    await connection.execute(
                        """
                        UPDATE app_users
                        SET subscription_plan = $2,
                            subscription_expires_at =
                                GREATEST(COALESCE(subscription_expires_at, now()), now())
                            + make_interval(days => $3)
                        WHERE id = $1
                        """,
                        request["user_id"], request["plan"],
                        SUBSCRIPTION_PLAN_DAYS[request["plan"]],
                    )
                status = "approved" if approve else "rejected"
                await connection.execute(
                    """
                    UPDATE app_subscription_requests
                    SET status = $2, reviewed_at = now(), reviewed_by = $3
                    WHERE id = $1
                    """,
                    request_id, status, admin_user_id,
                )
                return {"id": request_id, "user_id": request["user_id"], "status": status}

    async def list_device_requests(self) -> list[dict]:
        rows = await self.pool.fetch(
            """
            SELECT r.id, r.user_id, u.username, u.email, u.device_mac AS current_device_mac,
                   r.device_mac AS requested_device_mac, r.status, r.created_at
            FROM app_device_requests r
            JOIN app_users u ON u.id = r.user_id
            WHERE r.status = 'pending'
            ORDER BY r.created_at, r.id
            """
        )
        return [dict(row) for row in rows]

    async def _upsert_device_request(self, user_id: int, device_mac: str) -> dict:
        row = await self.pool.fetchrow(
            """
            INSERT INTO app_device_requests (user_id, device_mac)
            VALUES ($1, $2)
            ON CONFLICT (user_id) WHERE status = 'pending'
            DO UPDATE SET device_mac = EXCLUDED.device_mac, created_at = now()
            RETURNING id, device_mac, status, created_at
            """,
            user_id, normalize_device_mac(device_mac),
        )
        return dict(row)

    async def request_device_change(
        self,
        identifier: str,
        password: str,
        device_mac: str,
    ) -> dict | None:
        device_mac = normalize_device_mac(device_mac)
        user = await self.pool.fetchrow(
            """
            SELECT id, password_hash, device_mac
            FROM app_users
            WHERE (lower(username) = lower($1) OR lower(email) = lower($1))
              AND approved = TRUE AND disabled = FALSE
            LIMIT 1
            """,
            identifier.strip(),
        )
        if user is None or not await asyncio.to_thread(
            verify_password, password, user["password_hash"]
        ):
            return None
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                locked_user = await connection.fetchrow(
                    """
                    SELECT id, password_hash, device_mac
                    FROM app_users
                    WHERE id = $1 AND approved = TRUE AND disabled = FALSE
                    FOR UPDATE
                    """,
                    user["id"],
                )
                if (
                    locked_user is None
                    or locked_user["password_hash"] != user["password_hash"]
                ):
                    return None
                if locked_user["device_mac"] == device_mac:
                    return {
                        "status": "already_approved",
                        "device_mac": device_mac,
                        "session_ids": [],
                    }
                sessions = await connection.fetch(
                    """
                    UPDATE app_sessions SET revoked_at = now()
                    WHERE user_id = $1 AND client_type = 'desktop'
                      AND revoked_at IS NULL AND expires_at > now()
                      AND device_mac IS DISTINCT FROM $2
                    RETURNING id::text AS id
                    """,
                    locked_user["id"], device_mac,
                )
                await connection.execute(
                    """
                    UPDATE app_users
                    SET device_mac = $2,
                        device_mac_consent_at = COALESCE(device_mac_consent_at, now())
                    WHERE id = $1
                    """,
                    locked_user["id"], device_mac,
                )
        return {
            "status": "switched",
            "device_mac": device_mac,
            "session_ids": [row["id"] for row in sessions],
        }

    async def review_device_request(
        self,
        request_id: int,
        admin_user_id: int,
        *,
        approve: bool,
    ) -> dict | None:
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                request = await connection.fetchrow(
                    """
                    SELECT id, user_id, device_mac, status
                    FROM app_device_requests WHERE id = $1 FOR UPDATE
                    """,
                    request_id,
                )
                if request is None:
                    return None
                if request["status"] != "pending":
                    raise ValueError("device request has already been reviewed")
                session_ids = []
                if approve:
                    user = await connection.fetchrow(
                        "SELECT id FROM app_users WHERE id = $1 FOR UPDATE",
                        request["user_id"],
                    )
                    if user is None:
                        return None
                    sessions = await connection.fetch(
                        """
                        UPDATE app_sessions SET revoked_at = now()
                        WHERE user_id = $1 AND revoked_at IS NULL
                        RETURNING id::text AS id
                        """,
                        request["user_id"],
                    )
                    session_ids = [row["id"] for row in sessions]
                    await connection.execute(
                        "UPDATE app_users SET device_mac = $2 WHERE id = $1",
                        request["user_id"], request["device_mac"],
                    )
                status = "approved" if approve else "rejected"
                await connection.execute(
                    """
                    UPDATE app_device_requests
                    SET status = $2, reviewed_at = now(), reviewed_by = $3
                    WHERE id = $1
                    """,
                    request_id, status, admin_user_id,
                )
                return {
                    "id": request_id,
                    "user_id": request["user_id"],
                    "status": status,
                    "session_ids": session_ids,
                }

    async def update_user(
        self,
        user_id: int,
        *,
        role: str,
        approved: bool,
        disabled: bool,
        allow_second_device: bool | None = None,
    ) -> dict:
        if role != "user":
            raise ValueError("managed accounts must have the user role")
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                existing = await connection.fetchrow(
                    """
                    SELECT role, approved, disabled, allow_second_device, device_mac
                    FROM app_users
                    WHERE id = $1 FOR UPDATE
                    """,
                    user_id,
                )
                if existing is None:
                    raise LookupError("user not found")
                if existing["role"] == "project_admin":
                    raise ValueError("System Admin accounts cannot be changed here")
                if allow_second_device is None:
                    allow_second_device = existing["allow_second_device"]
                row = await connection.fetchrow(
                    """
                    UPDATE app_users
                    SET role = $2, approved = $3, disabled = $4,
                        allow_second_device = $5
                    WHERE id = $1 AND role <> 'project_admin'
                    RETURNING id, username, email, approved, disabled, role, created_at,
                              device_mac, allow_second_device
                    """,
                    user_id, role, approved, disabled, allow_second_device,
                )
                if row is None:
                    raise LookupError("user not found")
                revoked_session_ids = []
                if existing["allow_second_device"] and not allow_second_device:
                    sessions = await connection.fetch(
                        """
                        UPDATE app_sessions SET revoked_at = now()
                        WHERE user_id = $1 AND client_type = 'desktop'
                          AND revoked_at IS NULL AND expires_at > now()
                          AND device_mac IS DISTINCT FROM $2
                        RETURNING id::text AS id
                        """,
                        user_id, existing["device_mac"],
                    )
                    revoked_session_ids = [session["id"] for session in sessions]
                user = dict(row)
                user["revoked_session_ids"] = revoked_session_ids
                return user

    async def reset_user_password(self, user_id: int, password: str) -> bool:
        validate_user_password(password)
        password_hash = await asyncio.to_thread(hash_password, password)
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                result = await connection.execute(
                    "UPDATE app_users SET password_hash = $2 WHERE id = $1",
                    user_id, password_hash,
                )
                if not result.endswith(" 1"):
                    return False
                await connection.execute(
                    """
                    UPDATE app_password_reset_tokens
                    SET consumed_at = now()
                    WHERE user_id = $1 AND consumed_at IS NULL
                    """,
                    user_id,
                )
        return True

    async def revoke_user_sessions(self, user_id: int) -> int:
        result = await self.pool.execute(
            """
            UPDATE app_sessions
            SET revoked_at = now()
            WHERE user_id = $1 AND revoked_at IS NULL
            """,
            user_id,
        )
        return int(result.rsplit(" ", 1)[-1])

    async def session_ids_for_user(self, user_id: int) -> list[str]:
        rows = await self.pool.fetch(
            "SELECT id::text AS id FROM app_sessions WHERE user_id = $1",
            user_id,
        )
        return [row["id"] for row in rows]

    async def reset_user_device(self, user_id: int) -> list[str] | None:
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                user = await connection.fetchrow(
                    "SELECT id FROM app_users WHERE id = $1 FOR UPDATE",
                    user_id,
                )
                if user is None:
                    return None
                rows = await connection.fetch(
                    """
                    SELECT id::text AS id FROM app_sessions
                    WHERE user_id = $1 AND revoked_at IS NULL
                    """,
                    user_id,
                )
                await connection.execute(
                    "UPDATE app_users SET device_mac = NULL WHERE id = $1",
                    user_id,
                )
                await connection.execute(
                    """
                    UPDATE app_sessions SET revoked_at = now()
                    WHERE user_id = $1 AND revoked_at IS NULL
                    """,
                    user_id,
                )
                return [row["id"] for row in rows]

    async def delete_user(self, user_id: int, actor_user_id: int) -> bool:
        if user_id == actor_user_id:
            raise ValueError("You cannot delete your own admin account")
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                row = await connection.fetchrow(
                    "SELECT role FROM app_users WHERE id = $1 FOR UPDATE",
                    user_id,
                )
                if row is None:
                    return False
                if row["role"] == "project_admin":
                    raise ValueError("System Admin accounts cannot be deleted here")
                result = await connection.execute(
                    "DELETE FROM app_users WHERE id = $1",
                    user_id,
                )
                return result.endswith(" 1")

    async def database_stats(self) -> dict:
        row = await self.pool.fetchrow(
            """
            SELECT current_database() AS database_name,
                   pg_size_pretty(pg_database_size(current_database())) AS database_size,
                   now() AS server_time
            """
        )
        counts = await self.pool.fetchrow(
            """
            SELECT
                (SELECT COUNT(*) FROM app_users
                 WHERE role <> 'project_admin') AS users,
                (SELECT COUNT(*) FROM app_users
                 WHERE role <> 'project_admin' AND approved = TRUE) AS approved_users,
                (SELECT COUNT(*) FROM app_users
                 WHERE role <> 'project_admin' AND disabled = TRUE) AS disabled_users,
                (SELECT COUNT(*) FROM app_users WHERE role = 'admin') AS admins,
                (SELECT COUNT(*) FROM app_users WHERE role = 'project_admin')
                    AS project_admins,
                (SELECT COUNT(*) FROM app_sessions) AS sessions,
                (SELECT COUNT(*) FROM app_sessions
                 WHERE revoked_at IS NULL AND expires_at > now()) AS active_sessions,
                (SELECT COUNT(*) FROM app_ws_tickets) AS ws_tickets
            """
        )
        return {
            "database_name": row["database_name"],
            "database_size": row["database_size"],
            "server_time": row["server_time"].isoformat(),
            **dict(counts),
        }

    async def authenticate(
        self,
        identifier: str,
        password: str,
        *,
        project_admin_only: bool = False,
        client_type: str = "landing",
    ):
        if (
            client_type not in {"project_admin", "landing"}
            or project_admin_only != (client_type == "project_admin")
        ):
            raise ValueError("unsupported authentication client type")
        row = await self.pool.fetchrow(
            """
            SELECT id, username, email, password_hash, role
            FROM app_users
            WHERE (lower(username) = lower($1) OR lower(email) = lower($1))
              AND approved = TRUE AND disabled = FALSE
              AND ($2::boolean OR role <> 'project_admin')
            LIMIT 1
            """,
            identifier.strip(), project_admin_only,
        )
        if row is None or (
            (row["role"] == "project_admin") != project_admin_only
        ):
            return None
        if not await asyncio.to_thread(verify_password, password, row["password_hash"]):
            return None

        session_uuid = uuid.uuid4()
        access_token = "ses_" + secrets.token_urlsafe(32)
        expires_at = datetime.now(timezone.utc) + SESSION_TTL
        await self.pool.execute(
            """
            INSERT INTO app_sessions (
                id, user_id, token_hash, expires_at, client_type
            )
            VALUES ($1, $2, $3, $4, $5)
            """,
            session_uuid, row["id"], _token_hash(access_token), expires_at,
            client_type,
        )
        return {
            "access_token": access_token,
            "session_id": str(session_uuid),
            "expires_at": expires_at.isoformat(),
            "user": {
                "username": row["username"],
                "email": row["email"],
                "role": row["role"],
            },
        }

    async def create_project_admin_download_token(
        self, identifier: str, password: str
    ) -> dict | None:
        row = await self.pool.fetchrow(
            """
            SELECT id, username, password_hash
            FROM app_users
            WHERE (lower(username) = lower($1) OR lower(email) = lower($1))
              AND approved = TRUE AND disabled = FALSE
              AND role = 'project_admin'
            LIMIT 1
            """,
            identifier.strip(),
        )
        if row is None or not await asyncio.to_thread(
            verify_password, password, row["password_hash"]
        ):
            return None

        await self.pool.execute(
            "DELETE FROM app_project_admin_download_tokens WHERE expires_at <= now()"
        )
        download_token = "dld_" + secrets.token_urlsafe(32)
        expires_at = datetime.now(timezone.utc) + PROJECT_ADMIN_DOWNLOAD_TTL
        await self.pool.execute(
            """
            INSERT INTO app_project_admin_download_tokens (
                token_hash, user_id, expires_at
            )
            VALUES ($1, $2, $3)
            """,
            _token_hash(download_token), row["id"], expires_at,
        )
        return {
            "download_token": download_token,
            "expires_at": expires_at.isoformat(),
            "username": row["username"],
        }

    async def consume_project_admin_download_token(
        self, download_token: str
    ) -> bool:
        row = await self.pool.fetchrow(
            """
            UPDATE app_project_admin_download_tokens AS token
            SET consumed_at = now()
            FROM app_users AS user_account
            WHERE token.token_hash = $1
              AND token.user_id = user_account.id
              AND token.consumed_at IS NULL
              AND token.expires_at > now()
              AND user_account.role = 'project_admin'
              AND user_account.approved = TRUE
              AND user_account.disabled = FALSE
            RETURNING token.user_id
            """,
            _token_hash(download_token),
        )
        return row is not None

    async def authenticate_desktop(
        self,
        identifier: str,
        password: str,
        device_mac: str,
    ) -> dict | None:
        device_mac = normalize_device_mac(device_mac)
        row = await self.pool.fetchrow(
            """
            SELECT id, username, email, password_hash, role
            FROM app_users
            WHERE (lower(username) = lower($1) OR lower(email) = lower($1))
              AND approved = TRUE AND disabled = FALSE
              AND role IN ('user', 'project_admin')
            LIMIT 1
            """,
            identifier.strip(),
        )
        if row is None:
            return None
        if not await asyncio.to_thread(verify_password, password, row["password_hash"]):
            return None

        async with self.pool.acquire() as connection:
            async with connection.transaction():
                user = await connection.fetchrow(
                    """
                    SELECT id, username, email, password_hash, role, device_mac,
                           allow_second_device
                    FROM app_users
                    WHERE id = $1 AND approved = TRUE AND disabled = FALSE
                      AND role IN ('user', 'project_admin')
                    FOR UPDATE
                    """,
                    row["id"],
                )
                if user is None:
                    return None
                if user["password_hash"] != row["password_hash"]:
                    return None

                registered_mac = user["device_mac"]
                active_sessions = await connection.fetch(
                    """
                    SELECT id::text AS id, device_mac
                    FROM app_sessions
                    WHERE user_id = $1 AND client_type = 'desktop'
                      AND revoked_at IS NULL AND expires_at > now()
                    """,
                    user["id"],
                )
                active_device_macs = {
                    normalize_device_mac(session["device_mac"])
                    for session in active_sessions
                    if session["device_mac"]
                }
                revoked_session_ids = []
                await connection.execute(
                    """
                    UPDATE app_users
                    SET device_mac_consent_at = COALESCE(device_mac_consent_at, now())
                    WHERE id = $1
                    """,
                    user["id"],
                )
                if user["allow_second_device"]:
                    if (
                        device_mac not in active_device_macs
                        and len(active_device_macs) >= 3
                    ):
                        raise DeviceLimitExceededError()
                    if not active_device_macs and (
                        registered_mac is None
                        or normalize_device_mac(registered_mac) != device_mac
                    ):
                        await connection.execute(
                            "UPDATE app_users SET device_mac = $2 WHERE id = $1",
                            user["id"], device_mac,
                        )
                    if registered_mac is None and active_device_macs:
                        await connection.execute(
                            "UPDATE app_users SET device_mac = $2 WHERE id = $1",
                            user["id"], device_mac,
                        )
                else:
                    sessions = await connection.fetch(
                        """
                        UPDATE app_sessions SET revoked_at = now()
                        WHERE user_id = $1 AND client_type = 'desktop'
                          AND revoked_at IS NULL AND expires_at > now()
                          AND device_mac IS DISTINCT FROM $2
                        RETURNING id::text AS id
                        """,
                        user["id"], device_mac,
                    )
                    revoked_session_ids = [session["id"] for session in sessions]
                    if (
                        registered_mac is None
                        or normalize_device_mac(registered_mac) != device_mac
                    ):
                        await connection.execute(
                            "UPDATE app_users SET device_mac = $2 WHERE id = $1",
                            user["id"], device_mac,
                        )

                session_uuid = uuid.uuid4()
                access_token = "ses_" + secrets.token_urlsafe(32)
                expires_at = datetime.now(timezone.utc) + SESSION_TTL
                await connection.execute(
                    """
                    INSERT INTO app_sessions (
                        id, user_id, token_hash, expires_at, client_type, device_mac
                    )
                    VALUES ($1, $2, $3, $4, 'desktop', $5)
                    """,
                    session_uuid, user["id"], _token_hash(access_token),
                    expires_at, device_mac,
                )

        return {
            "access_token": access_token,
            "session_id": str(session_uuid),
            "expires_at": expires_at.isoformat(),
            "revoked_session_ids": revoked_session_ids,
            "user": {
                "username": user["username"],
                "email": user["email"],
                "role": user["role"],
            },
        }

    async def create_device_claim(
        self,
        user_id: int,
        device_mac: str,
        expected_device_mac: str,
    ) -> dict:
        device_mac = normalize_device_mac(device_mac)
        expected_device_mac = normalize_device_mac(expected_device_mac)
        token = "dvc_" + secrets.token_urlsafe(32)
        expires_at = datetime.now(timezone.utc) + DEVICE_CLAIM_TTL
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                user = await connection.fetchrow(
                    """
                    SELECT device_mac FROM app_users
                    WHERE id = $1 AND approved = TRUE AND disabled = FALSE
                    FOR UPDATE
                    """,
                    user_id,
                )
                if user is None or not user["device_mac"]:
                    raise ValueError("registered device changed; sign in again")
                if normalize_device_mac(user["device_mac"]) != expected_device_mac:
                    raise ValueError("registered device changed; sign in again")
                if expected_device_mac == device_mac:
                    raise ValueError("this device is already registered")
                await connection.execute(
                    "DELETE FROM app_device_claims WHERE user_id = $1",
                    user_id,
                )
                await connection.execute(
                    """
                    UPDATE app_users
                    SET device_mac_consent_at = COALESCE(device_mac_consent_at, now())
                    WHERE id = $1
                    """,
                    user_id,
                )
                await connection.execute(
                    """
                    INSERT INTO app_device_claims (
                        claim_hash, user_id, device_mac, expected_device_mac, expires_at
                    )
                    VALUES ($1, $2, $3, $4, $5)
                    """,
                    _token_hash(token), user_id, device_mac, expected_device_mac,
                    expires_at,
                )
        return {"token": token, "device_mac": device_mac, "expires_at": expires_at}

    async def get_device_claim(self, user_id: int, token: str) -> dict | None:
        row = await self.pool.fetchrow(
            """
            SELECT device_mac, expected_device_mac, expires_at
            FROM app_device_claims
            WHERE claim_hash = $1 AND user_id = $2
              AND consumed_at IS NULL AND expires_at > now()
            """,
            _token_hash(token), user_id,
        )
        return dict(row) if row else None

    async def consume_device_claim(self, user_id: int, token: str) -> dict | None:
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                claim = await connection.fetchrow(
                    """
                    SELECT device_mac, expected_device_mac
                    FROM app_device_claims
                    WHERE claim_hash = $1 AND user_id = $2
                      AND consumed_at IS NULL AND expires_at > now()
                    FOR UPDATE
                    """,
                    _token_hash(token), user_id,
                )
                if claim is None:
                    return None
                user = await connection.fetchrow(
                    "SELECT device_mac FROM app_users WHERE id = $1 FOR UPDATE",
                    user_id,
                )
                if (
                    user is None
                    or not user["device_mac"]
                    or normalize_device_mac(user["device_mac"])
                    != claim["expected_device_mac"]
                ):
                    return None
                sessions = await connection.fetch(
                    """
                    UPDATE app_sessions SET revoked_at = now()
                    WHERE user_id = $1 AND client_type = 'desktop'
                      AND revoked_at IS NULL AND device_mac IS DISTINCT FROM $2
                    RETURNING id::text AS id
                    """,
                    user_id, claim["device_mac"],
                )
                await connection.execute(
                    """
                    UPDATE app_users SET device_mac = $2
                    WHERE id = $1
                    """,
                    user_id, claim["device_mac"],
                )
                await connection.execute(
                    "UPDATE app_device_claims SET consumed_at = now() WHERE claim_hash = $1",
                    _token_hash(token),
                )
        return {
            "device_mac": claim["device_mac"],
            "session_ids": [row["id"] for row in sessions],
        }

    async def delete_account_device(self, user_id: int) -> list[str] | None:
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                user = await connection.fetchrow(
                    "SELECT id FROM app_users WHERE id = $1 FOR UPDATE",
                    user_id,
                )
                if user is None:
                    return None
                active_key = await connection.fetchval(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM app_service_keys
                        WHERE user_id = $1
                          AND revoked_at IS NULL
                          AND (expires_at IS NULL OR expires_at > now())
                    )
                    """,
                    user_id,
                )
                active_plan = await connection.fetchval(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM app_plan_orders
                        WHERE user_id = $1
                          AND status = 'approved'
                          AND created_at + (duration_months * interval '1 month') > now()
                    )
                    """,
                    user_id,
                )
                if active_key or active_plan:
                    raise ActivePlanDeviceRequiredError()
                sessions = await connection.fetch(
                    """
                    UPDATE app_sessions SET revoked_at = now()
                    WHERE user_id = $1 AND client_type = 'desktop'
                      AND revoked_at IS NULL
                    RETURNING id::text AS id
                    """,
                    user_id,
                )
                await connection.execute(
                    "UPDATE app_users SET device_mac = NULL WHERE id = $1",
                    user_id,
                )
        return [row["id"] for row in sessions]

    async def set_user_device_mac(self, user_id: int, device_mac: str) -> dict | None:
        device_mac = normalize_device_mac(device_mac)
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                user = await connection.fetchrow(
                    "SELECT id FROM app_users WHERE id = $1 FOR UPDATE",
                    user_id,
                )
                if user is None:
                    return None
                sessions = await connection.fetch(
                    """
                    UPDATE app_sessions SET revoked_at = now()
                    WHERE user_id = $1 AND client_type = 'desktop'
                      AND revoked_at IS NULL AND device_mac IS DISTINCT FROM $2
                    RETURNING id::text AS id
                    """,
                    user_id, device_mac,
                )
                await connection.execute(
                    "UPDATE app_users SET device_mac = $2 WHERE id = $1",
                    user_id, device_mac,
                )
        return {
            "device_mac": device_mac,
            "session_ids": [row["id"] for row in sessions],
        }

    async def find_session(self, access_token: str):
        return await self.pool.fetchrow(
            """
            SELECT s.id, s.user_id, u.username, u.email, u.role,
                   s.client_type, s.device_mac,
                   u.device_mac AS registered_device_mac
            FROM app_sessions s
            JOIN app_users u ON u.id = s.user_id
            WHERE s.token_hash = $1 AND s.revoked_at IS NULL
              AND s.expires_at > now() AND u.approved = TRUE AND u.disabled = FALSE
            """,
            _token_hash(access_token),
        )

    async def create_ticket(self, access_token: str):
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                session = await connection.fetchrow(
                    """
                    SELECT s.id
                    FROM app_sessions s
                    JOIN app_users u ON u.id = s.user_id
                    WHERE s.token_hash = $1 AND s.revoked_at IS NULL
                      AND s.expires_at > now() AND u.approved = TRUE AND u.disabled = FALSE
                    FOR UPDATE OF s
                    """,
                    _token_hash(access_token),
                )
                if session is None:
                    return None
                ticket = "wst_" + secrets.token_urlsafe(32)
                await connection.execute(
                    """
                    INSERT INTO app_ws_tickets (ticket_hash, session_id, expires_at)
                    VALUES ($1, $2, $3)
                    """,
                    _token_hash(ticket), session["id"],
                    datetime.now(timezone.utc) + TICKET_TTL,
                )
                return ticket

    async def consume_ticket(self, ticket: str):
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                row = await connection.fetchrow(
                    """
                    UPDATE app_ws_tickets t
                    SET consumed_at = now()
                    FROM app_sessions s
                    JOIN app_users u ON u.id = s.user_id
                    WHERE t.ticket_hash = $1 AND t.session_id = s.id
                      AND t.consumed_at IS NULL AND t.expires_at > now()
                      AND s.revoked_at IS NULL AND s.expires_at > now()
                      AND u.approved = TRUE AND u.disabled = FALSE
                    RETURNING s.id, u.username
                    """,
                    _token_hash(ticket),
                )
                if row is None:
                    return None
                return {"session_id": str(row["id"]), "username": row["username"]}

    async def revoke_session(self, access_token: str):
        return await self.pool.fetchrow(
            """
            UPDATE app_sessions
            SET revoked_at = now()
            WHERE token_hash = $1 AND revoked_at IS NULL
            RETURNING id
            """,
            _token_hash(access_token),
        )

    async def close(self) -> None:
        await self.pool.close()
