import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

import server as relay_server
from auth_store import (
    AuthStore,
    DeviceLimitExceededError,
    ENTITY_PUSH_TOKEN_KEY,
    normalize_device_mac,
)


class FakeSettingsPool:
    def __init__(self):
        self.value = None

    async def execute(self, query, key, value):
        if key != ENTITY_PUSH_TOKEN_KEY:
            raise AssertionError("unexpected settings key")
        if "DO NOTHING" in query:
            if self.value is None:
                self.value = value
        else:
            self.value = value

    async def fetchval(self, query, key):
        if "SELECT setting_value" not in query or key != ENTITY_PUSH_TOKEN_KEY:
            raise AssertionError("unexpected settings lookup")
        return self.value


class FakeProjectAdminDownloadPool:
    def __init__(self):
        self.executions = []
        self.consume_query = ""
        self.consume_hash = ""

    async def fetchrow(self, query, value):
        if "SELECT id, username, password_hash" in query:
            if "role = 'project_admin'" not in query:
                raise AssertionError("download credential lookup must require System Admin")
            return {
                "id": 41,
                "username": "owner",
                "password_hash": "hashed-password",
            }
        if "UPDATE app_project_admin_download_tokens" in query:
            self.consume_query = query
            self.consume_hash = value
            return {"user_id": 41}
        raise AssertionError("unexpected System Admin download-token query")

    async def execute(self, query, *args):
        self.executions.append((query, args))


class FakeAsyncContext:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, _exc_type, _exc_value, _traceback):
        return False


class FakeDeviceConnection:
    def __init__(self, pool):
        self.pool = pool

    def transaction(self):
        return FakeAsyncContext(None)

    async def fetchrow(self, query, *args):
        if query.lstrip().startswith("UPDATE app_users"):
            user_id, role, approved, disabled, allow_second_device = args
            if user_id != self.pool.user["id"]:
                return None
            self.pool.user.update({
                "role": role,
                "approved": approved,
                "disabled": disabled,
                "allow_second_device": allow_second_device,
            })
            return {
                "id": user_id,
                "username": self.pool.user["username"],
                "email": self.pool.user["email"],
                "approved": approved,
                "disabled": disabled,
                "role": role,
                "created_at": None,
                "device_mac": self.pool.user["device_mac"],
                "allow_second_device": allow_second_device,
            }
        user_id = args[0]
        if "FOR UPDATE" not in query or user_id != self.pool.user["id"]:
            return None
        if not self.pool.user["approved"] or self.pool.user["disabled"]:
            return None
        return dict(self.pool.user)

    async def fetch(self, query, user_id, *rest):
        if "app_sessions" not in query:
            raise AssertionError("unexpected session query")
        if query.lstrip().startswith("UPDATE app_sessions"):
            target_mac = rest[0] if rest else None
            revoked = []
            for row in self.pool.sessions:
                if row["user_id"] != user_id or row["revoked"]:
                    continue
                if (
                    "device_mac IS DISTINCT FROM $2" in query
                    and row["device_mac"] == target_mac
                ):
                    continue
                row["revoked"] = True
                revoked.append({"id": row["id"]})
            return revoked
        return [
            {"id": row["id"], "device_mac": row["device_mac"]}
            for row in self.pool.sessions
            if row["user_id"] == user_id and not row["revoked"]
        ]

    async def execute(self, query, *args):
        if query.startswith("UPDATE app_users SET device_mac = NULL"):
            self.pool.user["device_mac"] = None
        elif "SET device_mac = $2" in query:
            self.pool.user["device_mac"] = args[1]
        elif "SET device_mac_consent_at" in query:
            pass
        elif "INSERT INTO app_sessions" in query:
            self.pool.sessions.append({
                "id": str(args[0]),
                "user_id": args[1],
                "client_type": "desktop",
                "device_mac": args[4],
                "revoked": False,
            })
        elif "UPDATE app_sessions SET revoked_at" in query:
            for row in self.pool.sessions:
                if row["user_id"] == args[0]:
                    row["revoked"] = True
        else:
            raise AssertionError("unexpected database update")
        return "UPDATE 1"


class FakeDevicePool:
    def __init__(self):
        self.user = {
            "id": 1,
            "username": "device-user",
            "email": "device@example.test",
            "password_hash": "unused-by-test",
            "role": "user",
            "approved": True,
            "disabled": False,
            "device_mac": None,
            "allow_second_device": False,
        }
        self.sessions = []
        self.connection = FakeDeviceConnection(self)

    async def fetchrow(self, query, identifier):
        if "password_hash" not in query:
            raise AssertionError("unexpected credential query")
        if identifier.lower() not in {
            self.user["username"].lower(),
            self.user["email"].lower(),
        }:
            return None
        if not self.user["approved"] or self.user["disabled"]:
            return None
        return dict(self.user)

    def acquire(self):
        return FakeAsyncContext(self.connection)


class FakeAuthStore:
    def __init__(self):
        self.push_token: str | None = "secret-push-token"
        self.bound_mac: str | None = None
        self.allow_second_device = False
        self.active_device_macs: set[str] = set()
        self.session_device_mac: str | None = None
        self.revoked_session_ids = []
        self.authentication_client_type = None
        self.authentication_project_admin_only = None

    async def authenticate(
        self, _identifier, _password, *, project_admin_only=False,
        client_type="landing"
    ):
        self.authentication_client_type = client_type
        self.authentication_project_admin_only = project_admin_only
        if not _identifier or not _password:
            return None
        role = "user" if _identifier == "regular-user" else "project_admin"
        if project_admin_only and role != "project_admin":
            return None
        if client_type == "landing" and role == "project_admin":
            return None
        return {
            "access_token": "session-token",
            "user": {"username": _identifier, "role": role},
        }

    async def create_project_admin_download_token(self, identifier, password):
        if identifier != "project-admin" or password != "valid-password":
            return None
        return {
            "download_token": "dld-one-time",
            "expires_at": "2026-12-13T13:40:00+00:00",
            "username": "project-admin",
        }

    async def authenticate_desktop(self, identifier, password, device_mac):
        if not identifier or not password:
            return None
        revoked_session_ids = []
        if device_mac not in self.active_device_macs and self.active_device_macs:
            if not self.allow_second_device:
                revoked_session_ids = ["old-desktop-session"]
                self.active_device_macs.clear()
            elif len(self.active_device_macs) >= 3:
                raise DeviceLimitExceededError()
        self.active_device_macs.add(device_mac)
        self.bound_mac = device_mac
        return {
            "access_token": "desktop-session-token",
            "revoked_session_ids": revoked_session_ids,
            "user": {"username": identifier, "role": "user"},
        }

    async def create_device_claim(self, user_id, device_mac, expected_device_mac):
        return {
            "token": "dvc-one-time",
            "device_mac": device_mac,
            "expected_device_mac": expected_device_mac,
        }

    async def revoke_session(self, _token):
        return {"id": "session-id"}

    async def find_session(self, token):
        if token not in {
            "session-token", "desktop-session-token", "admin-token", "user-token",
            "app-admin-token",
        }:
            return None
        role = (
            "user"
            if token in {"user-token", "desktop-session-token"}
            else "admin" if token == "app-admin-token"
            else "project_admin"
        )
        client_type = "desktop" if token == "desktop-session-token" else "admin"
        device_mac = (
            self.session_device_mac or self.bound_mac
            if client_type == "desktop"
            else None
        )
        return {
            "id": token,
            "user_id": 1,
            "username": "admin",
            "email": "admin@example.test",
            "role": role,
            "client_type": client_type,
            "device_mac": device_mac,
            "registered_device_mac": self.bound_mac,
        }

    async def get_entity_push_token(self) -> str | None:
        return self.push_token

    async def set_entity_push_token(self, token):
        self.push_token = token.strip()

    async def reset_user_device(self, user_id):
        if user_id != 1:
            return None
        self.bound_mac = None
        self.revoked_session_ids = ["active-session"]
        return self.revoked_session_ids

class FakeRequest:
    def __init__(self, body):
        self.body = body

    async def json(self):
        return self.body


class AuthStorePushTokenTests(unittest.IsolatedAsyncioTestCase):
    async def test_seed_does_not_replace_admin_managed_token(self):
        pool = FakeSettingsPool()
        store = AuthStore(pool)

        await store.seed_entity_push_token("initial-token")
        await store.seed_entity_push_token("later-environment-token")
        self.assertEqual(await store.get_entity_push_token(), "initial-token")

        await store.set_entity_push_token(" replacement-token ")
        self.assertEqual(await store.get_entity_push_token(), "replacement-token")
        self.assertEqual(ENTITY_PUSH_TOKEN_KEY, "entitysports_push_token")

    async def test_project_admin_download_token_is_hashed_and_single_use(self):
        pool = FakeProjectAdminDownloadPool()
        store = AuthStore(pool)
        with patch("auth_store.verify_password", return_value=True):
            access = await store.create_project_admin_download_token(
                "owner", "valid-password"
            )

        self.assertTrue(access["download_token"].startswith("dld_"))
        self.assertNotEqual(pool.executions[-1][1][0], access["download_token"])
        self.assertEqual(pool.executions[-1][1][1], 41)
        self.assertTrue(await store.consume_project_admin_download_token(
            access["download_token"]
        ))
        self.assertNotEqual(pool.consume_hash, access["download_token"])
        self.assertIn("consumed_at IS NULL", pool.consume_query)
        self.assertIn("expires_at > now()", pool.consume_query)
        self.assertIn("role = 'project_admin'", pool.consume_query)

    async def test_desktop_auth_switches_devices_and_revokes_previous_sessions(self):
        pool = FakeDevicePool()
        store = AuthStore(pool)
        with patch("auth_store.verify_password", return_value=True):
            first = await store.authenticate_desktop(
                "device-user", "valid-password", "00:11:22:33:44:55"
            )
            second = await store.authenticate_desktop(
                "device-user", "valid-password", "00:11:22:33:44:55"
            )
            switched = await store.authenticate_desktop(
                "device-user", "valid-password", "AA:BB:CC:DD:EE:FF"
            )

        self.assertEqual(pool.user["device_mac"], "AA:BB:CC:DD:EE:FF")
        self.assertEqual(len(pool.sessions), 3)
        self.assertEqual(
            switched["revoked_session_ids"],
            [pool.sessions[0]["id"], pool.sessions[1]["id"]],
        )
        self.assertTrue(pool.sessions[0]["revoked"])
        self.assertTrue(pool.sessions[1]["revoked"])
        self.assertFalse(pool.sessions[2]["revoked"])
        self.assertEqual(first["user"]["username"], "device-user")
        self.assertEqual(second["user"]["username"], "device-user")

    async def test_admin_approved_three_devices_are_allowed_but_fourth_is_rejected(self):
        pool = FakeDevicePool()
        pool.user["allow_second_device"] = True
        store = AuthStore(pool)
        with patch("auth_store.verify_password", return_value=True):
            first = await store.authenticate_desktop(
                "device-user", "valid-password", "00:11:22:33:44:55"
            )
            second = await store.authenticate_desktop(
                "device-user", "valid-password", "AA:BB:CC:DD:EE:FF"
            )
            third = await store.authenticate_desktop(
                "device-user", "valid-password", "11:22:33:44:55:66"
            )
            with self.assertRaises(DeviceLimitExceededError):
                await store.authenticate_desktop(
                    "device-user", "valid-password", "22:33:44:55:66:77"
                )

        self.assertEqual(first["revoked_session_ids"], [])
        self.assertEqual(second["revoked_session_ids"], [])
        self.assertEqual(third["revoked_session_ids"], [])
        self.assertEqual(len(pool.sessions), 3)
        self.assertTrue(all(not session["revoked"] for session in pool.sessions))

    async def test_device_change_request_switches_without_admin_review(self):
        pool = FakeDevicePool()
        pool.user["device_mac"] = "00:11:22:33:44:55"
        store = AuthStore(pool)
        with patch("auth_store.verify_password", return_value=True):
            await store.authenticate_desktop(
                "device-user", "valid-password", "00:11:22:33:44:55"
            )
            result = await store.request_device_change(
                "device-user", "valid-password", "AA:BB:CC:DD:EE:FF"
            )

        self.assertEqual(result["status"], "switched")
        self.assertEqual(pool.user["device_mac"], "AA:BB:CC:DD:EE:FF")
        self.assertTrue(pool.sessions[0]["revoked"])
        self.assertEqual(result["session_ids"], [pool.sessions[0]["id"]])

    async def test_removing_second_device_approval_revokes_non_primary_sessions(self):
        pool = FakeDevicePool()
        pool.user["device_mac"] = "00:11:22:33:44:55"
        pool.user["allow_second_device"] = True
        pool.sessions = [
            {
                "id": "primary-session",
                "user_id": 1,
                "client_type": "desktop",
                "device_mac": "00:11:22:33:44:55",
                "revoked": False,
            },
            {
                "id": "second-device-session",
                "user_id": 1,
                "client_type": "desktop",
                "device_mac": "AA:BB:CC:DD:EE:FF",
                "revoked": False,
            },
        ]
        result = await AuthStore(pool).update_user(
            1,
            role="user",
            approved=True,
            disabled=False,
            allow_second_device=False,
        )

        self.assertFalse(pool.user["allow_second_device"])
        self.assertFalse(pool.sessions[0]["revoked"])
        self.assertTrue(pool.sessions[1]["revoked"])
        self.assertEqual(result["revoked_session_ids"], ["second-device-session"])

    async def test_failed_password_does_not_bind_device(self):
        pool = FakeDevicePool()
        store = AuthStore(pool)
        with patch("auth_store.verify_password", return_value=False):
            result = await store.authenticate_desktop(
                "device-user", "wrong-password", "00:11:22:33:44:55"
            )
        self.assertIsNone(result)
        self.assertIsNone(pool.user["device_mac"])
        self.assertEqual(pool.sessions, [])

    async def test_project_admin_can_sign_in_to_the_desktop_app(self):
        pool = FakeDevicePool()
        pool.user["role"] = "project_admin"
        store = AuthStore(pool)

        with patch("auth_store.verify_password", return_value=True):
            result = await store.authenticate_desktop(
                "device-user", "valid-password", "00:11:22:33:44:55"
            )

        self.assertEqual(result["user"]["role"], "project_admin")
        self.assertEqual(pool.user["device_mac"], "00:11:22:33:44:55")
        self.assertEqual(len(pool.sessions), 1)

    async def test_password_reset_during_login_prevents_session_creation(self):
        pool = FakeDevicePool()
        store = AuthStore(pool)

        def verify_then_reset(_password, _password_hash):
            pool.user["password_hash"] = "new-password-hash"
            return True

        with patch("auth_store.verify_password", side_effect=verify_then_reset):
            result = await store.authenticate_desktop(
                "device-user", "old-password", "00:11:22:33:44:55"
            )

        self.assertIsNone(result)
        self.assertIsNone(pool.user["device_mac"])
        self.assertEqual(pool.sessions, [])

    async def test_device_reset_unbinds_mac_and_revokes_sessions(self):
        pool = FakeDevicePool()
        store = AuthStore(pool)
        with patch("auth_store.verify_password", return_value=True):
            await store.authenticate_desktop(
                "device-user", "valid-password", "00:11:22:33:44:55"
            )

        revoked = await store.reset_user_device(1)

        self.assertEqual(revoked, [pool.sessions[0]["id"]])
        self.assertIsNone(pool.user["device_mac"])
        self.assertTrue(pool.sessions[0]["revoked"])

    def test_device_mac_normalizes_and_validates(self):
        self.assertEqual(
            normalize_device_mac("00-11-22-33-44-aa"),
            "00:11:22:33:44:AA",
        )
        with self.assertRaises(ValueError):
            normalize_device_mac("not-a-mac")


class RelayPushTokenApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = FakeAuthStore()
        self.store_patch = patch.object(relay_server, "AUTH_STORE", self.store)
        self.store_patch.start()
        self.addCleanup(self.store_patch.stop)

    async def test_login_does_not_include_global_push_token(self):
        self.store.push_token = None
        result = await relay_server.api_auth_login(
            FakeRequest({"identifier": "admin", "password": "valid-password"})
        )

        self.assertNotIn("es_token", result)
        self.assertEqual(result["access_token"], "session-token")
        self.assertEqual(self.store.authentication_client_type, "project_admin")
        self.assertTrue(self.store.authentication_project_admin_only)

    async def test_non_admin_cannot_use_browser_login_to_bypass_device_binding(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_auth_login(
                FakeRequest({
                    "identifier": "regular-user",
                    "password": "valid-password",
                })
            )
        self.assertEqual(raised.exception.status_code, 401)

    async def test_landing_login_supports_regular_accounts(self):
        result = await relay_server.api_auth_landing_login(
            FakeRequest({
                "identifier": "regular-user",
                "password": "valid-password",
            })
        )

        self.assertEqual(result["access_token"], "session-token")
        self.assertEqual(self.store.authentication_client_type, "landing")

    async def test_landing_login_detects_project_admin_and_returns_download_token(self):
        with patch.object(relay_server, "APP_INSTALLER_FILE", Path(__file__)):
            result = await relay_server.api_auth_landing_login(
                FakeRequest({
                    "identifier": "project-admin",
                    "password": "valid-password",
                })
            )

        body = json.loads(result.body)
        self.assertEqual(body["login_type"], "project_admin_download")
        self.assertEqual(body["download_token"], "dld-one-time")
        self.assertNotIn("access_token", body)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(self.store.authentication_client_type, "landing")

    async def test_desktop_login_switches_devices_without_admin_approval(self):
        request = FakeRequest({
            "identifier": "test-user",
            "password": "valid-password",
            "device_mac": "00:11:22:33:44:55",
            "device_mac_consent": True,
        })
        with patch.object(
            relay_server, "_close_auth_session_sockets", new_callable=AsyncMock
        ) as close_sessions:
            result = await relay_server.api_auth_desktop_login(request)
            self.assertEqual(result["access_token"], "desktop-session-token")
            switched = await relay_server.api_auth_desktop_login(
                FakeRequest({
                    "identifier": "test-user",
                    "password": "valid-password",
                    "device_mac": "AA:BB:CC:DD:EE:FF",
                    "device_mac_consent": True,
                })
            )

        self.assertEqual(switched["access_token"], "desktop-session-token")
        self.assertEqual(self.store.bound_mac, "AA:BB:CC:DD:EE:FF")
        close_sessions.assert_any_await(["old-desktop-session"])

    async def test_approved_three_devices_can_reuse_the_same_service_session(self):
        self.store.allow_second_device = True
        first = await relay_server.api_auth_desktop_login(
            FakeRequest({
                "identifier": "test-user",
                "password": "valid-password",
                "device_mac": "00:11:22:33:44:55",
                "device_mac_consent": True,
            })
        )
        second = await relay_server.api_auth_desktop_login(
            FakeRequest({
                "identifier": "test-user",
                "password": "valid-password",
                "device_mac": "AA:BB:CC:DD:EE:FF",
                "device_mac_consent": True,
            })
        )
        third = await relay_server.api_auth_desktop_login(
            FakeRequest({
                "identifier": "test-user",
                "password": "valid-password",
                "device_mac": "11:22:33:44:55:66",
                "device_mac_consent": True,
            })
        )
        self.assertEqual(first["access_token"], "desktop-session-token")
        self.assertEqual(second["access_token"], "desktop-session-token")
        self.assertEqual(third["access_token"], "desktop-session-token")
        self.assertEqual(len(self.store.active_device_macs), 3)
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_auth_desktop_login(
                FakeRequest({
                    "identifier": "test-user",
                    "password": "valid-password",
                    "device_mac": "22:33:44:55:66:77",
                    "device_mac_consent": True,
                })
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_desktop_login_requires_explicit_device_mac_consent(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_auth_desktop_login(
                FakeRequest({
                    "identifier": "test-user",
                    "password": "valid-password",
                    "device_mac": "00:11:22:33:44:55",
                })
            )

        self.assertEqual(raised.exception.status_code, 428)

    async def test_desktop_login_rejects_password_shorter_than_eight(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_auth_desktop_login(FakeRequest({
                "identifier": "test-user",
                "password": "pass123",
                "device_mac": "00:11:22:33:44:55",
                "device_mac_consent": True,
            }))

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(self.store.active_device_macs, set())
        self.assertIsNone(self.store.bound_mac)

    async def test_push_token_requires_a_valid_session(self):
        self.store.bound_mac = "00:11:22:33:44:55"
        result = await relay_server.api_auth_entity_push_token(
            "Bearer desktop-session-token"
        )
        self.assertEqual(json.loads(result.body), {"es_token": "secret-push-token"})
        self.assertEqual(result.headers["cache-control"], "no-store")

    async def test_push_token_accepts_an_admin_approved_second_device(self):
        self.store.bound_mac = "00:11:22:33:44:55"
        self.store.session_device_mac = "AA:BB:CC:DD:EE:FF"
        result = await relay_server.api_auth_entity_push_token(
            "Bearer desktop-session-token"
        )
        self.assertEqual(json.loads(result.body), {"es_token": "secret-push-token"})

        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_auth_entity_push_token("Bearer invalid-token")
        self.assertEqual(raised.exception.status_code, 401)

        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_auth_entity_push_token("Bearer admin-token")
        self.assertEqual(raised.exception.status_code, 403)

    async def test_push_token_endpoint_reports_missing_configuration(self):
        self.store.push_token = None
        self.store.bound_mac = "00:11:22:33:44:55"
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_auth_entity_push_token(
                "Bearer desktop-session-token"
            )
        self.assertEqual(raised.exception.status_code, 503)

    async def test_admin_status_only_reports_configuration_and_user_can_not_read_it(self):
        result = await relay_server.api_admin_get_entity_push_token("Bearer admin-token")

        self.assertEqual(result, {"status": "ok", "configured": True})
        self.assertNotIn("secret-push-token", str(result))
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_get_entity_push_token("Bearer user-token")
        self.assertEqual(raised.exception.status_code, 403)
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_get_entity_push_token(
                "Bearer app-admin-token"
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_admin_can_replace_token_without_receiving_it_back(self):
        result = await relay_server.api_admin_set_entity_push_token(
            FakeRequest({"token": "new-secret-token"}),
            "Bearer admin-token",
        )

        self.assertEqual(result, {"status": "ok", "configured": True})
        self.assertEqual(self.store.push_token, "new-secret-token")
        self.assertNotIn("new-secret-token", str(result))

    async def test_project_admin_can_read_limited_relay_output(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_file = Path(temp_dir) / "relay.log"
            log_file.write_text("first\nsecond\nthird\n", encoding="utf-8")
            with patch.object(relay_server, "RELAY_LOG_FILE", log_file):
                result = await relay_server.api_admin_logs(
                    limit=2,
                    authorization="Bearer admin-token",
                )

        self.assertEqual(json.loads(result.body), {"lines": ["second", "third"]})
        self.assertEqual(result.headers["cache-control"], "no-store")

    async def test_app_admin_cannot_read_project_admin_relay_output(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_logs(
                limit=2,
                authorization="Bearer app-admin-token",
            )

        self.assertEqual(raised.exception.status_code, 403)

    async def test_project_admin_can_reveal_token_only_on_explicit_request(self):
        result = await relay_server.api_admin_reveal_entity_push_token(
            "Bearer admin-token"
        )

        self.assertEqual(json.loads(result.body), {
            "token": "secret-push-token",
        })
        self.assertEqual(result.headers["cache-control"], "no-store")

        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_reveal_entity_push_token(
                "Bearer app-admin-token"
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_admin_device_reset_clears_binding_and_revokes_sessions(self):
        self.store.bound_mac = "00:11:22:33:44:55"
        result = await relay_server.api_admin_reset_user_device(
            1, "Bearer admin-token"
        )

        self.assertEqual(result, {
            "status": "ok",
            "device_mac": None,
            "revoked": 1,
        })
        self.assertIsNone(self.store.bound_mac)


class RelayProductionConfigTests(unittest.TestCase):
    def test_accepts_production_database_and_smtp_configuration(self):
        with patch.object(relay_server, "APP_ENV", "production"), \
                patch.object(relay_server, "ALLOWED_ORIGINS", ["https://example.test"]), \
                patch.object(relay_server, "SMTP_HOST", "smtp.example.test"), \
                patch.object(relay_server, "SMTP_PORT", 587), \
                patch.object(relay_server, "SMTP_SECURITY", "starttls"), \
                patch.object(relay_server, "SMTP_USERNAME", "sender@example.test"), \
                patch.object(relay_server, "SMTP_PASSWORD", "smtp-secret"), \
                patch.object(relay_server, "SMTP_FROM", "sender@example.test"), \
                patch.dict("os.environ", {"SERVICE_KEY_ENCRYPTION_KEY": "test-key"}):
            relay_server._validate_deployment_config("postgresql://db")

    def test_rejects_unknown_application_environment(self):
        with patch.object(relay_server, "APP_ENV", "prod"):
            with self.assertRaisesRegex(RuntimeError, "APP_ENV"):
                relay_server._validate_deployment_config("postgresql://db")

    def test_production_requires_database_url(self):
        with patch.object(relay_server, "APP_ENV", "production"), \
                patch.object(relay_server, "ALLOWED_ORIGINS", ["https://example.test"]), \
                patch.dict("os.environ", {"SERVICE_KEY_ENCRYPTION_KEY": "test-key"}):
            with self.assertRaisesRegex(RuntimeError, "DATABASE_URL"):
                relay_server._validate_deployment_config("")

    def test_production_rejects_wildcard_cors_origin(self):
        with patch.object(relay_server, "APP_ENV", "production"), \
                patch.object(relay_server, "ALLOWED_ORIGINS", ["*"]), \
                patch.dict("os.environ", {"SERVICE_KEY_ENCRYPTION_KEY": "test-key"}):
            with self.assertRaisesRegex(RuntimeError, "ALLOWED_ORIGINS"):
                relay_server._validate_deployment_config("postgresql://db")

    def test_production_requires_service_key_encryption_key(self):
        with patch.object(relay_server, "APP_ENV", "production"), \
                patch.object(relay_server, "ALLOWED_ORIGINS", ["https://example.test"]), \
                patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "SERVICE_KEY_ENCRYPTION_KEY"):
                relay_server._validate_deployment_config("postgresql://db")

    def test_production_requires_smtp_password_reset_configuration(self):
        with patch.object(relay_server, "APP_ENV", "production"), \
                patch.object(relay_server, "ALLOWED_ORIGINS", ["https://example.test"]), \
                patch.object(relay_server, "SMTP_HOST", ""), \
                patch.object(relay_server, "SMTP_FROM", ""), \
                patch.dict("os.environ", {"SERVICE_KEY_ENCRYPTION_KEY": "test-key"}):
            with self.assertRaisesRegex(RuntimeError, "SMTP_HOST"):
                relay_server._validate_deployment_config("postgresql://db")


if __name__ == "__main__":
    unittest.main()
