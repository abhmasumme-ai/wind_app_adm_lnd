import json
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch

from fastapi import HTTPException

import server as relay_server
from auth_store import AuthStore, _token_hash, hash_password, verify_password


class FakeRequest:
    def __init__(self, body):
        self.body = body

    async def json(self):
        return self.body


class FakeAsyncContext:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, _exc_type, _exc_value, _traceback):
        return False


class FakePasswordResetConnection:
    def __init__(self, pool):
        self.pool = pool

    def transaction(self):
        return FakeAsyncContext(None)

    async def fetchrow(self, query, value):
        if "lower(email)" in query:
            user = self.pool.user
            if (
                user["email"].lower() == value
                and user["approved"]
                and not user["disabled"]
            ):
                return {"id": user["id"], "email": user["email"]}
            return None
        if "FROM app_password_reset_tokens" in query:
            reset = self.pool.tokens.get(value)
            if (
                reset
                and not reset["consumed"]
                and reset["expires_at"] > datetime.now(timezone.utc)
            ):
                return {
                    "user_id": reset["user_id"],
                    "email": self.pool.user["email"],
                    "confirmation_requests": reset["confirmation_requests"],
                    "confirmation_code_hash": reset["confirmation_code_hash"],
                    "confirmation_expires_at": reset["confirmation_expires_at"],
                    "confirmation_attempts": reset["confirmation_attempts"],
                    "pending_password_hash": reset["pending_password_hash"],
                }
            return None
        if "FROM app_users" in query and "WHERE id = $1" in query:
            user = self.pool.user
            if (
                user["id"] == value
                and user["approved"]
                and not user["disabled"]
            ):
                return {"id": user["id"]}
            return None
        raise AssertionError("unexpected password reset lookup")

    async def fetchval(self, query, user_id):
        if "count(*)" not in query or "app_password_reset_tokens" not in query:
            raise AssertionError("unexpected password reset count")
        return sum(
            reset["user_id"] == user_id for reset in self.pool.tokens.values()
        )

    async def execute(self, query, *args):
        if "UPDATE app_password_reset_tokens" in query:
            if "confirmation_attempts = confirmation_attempts + 1" in query:
                reset = self.pool.tokens[args[0]]
                reset["confirmation_attempts"] += 1
            elif "confirmation_code_hash = $2" in query:
                reset = self.pool.tokens[args[0]]
                reset["confirmation_code_hash"] = args[1]
                reset["confirmation_expires_at"] = args[2]
                reset["confirmation_attempts"] = 0
                reset["confirmation_requests"] += 1
                if "pending_password_hash = $4" in query:
                    reset["pending_password_hash"] = args[3]
            elif "consumed_at = now()" in query:
                user_id = args[0]
                for reset in self.pool.tokens.values():
                    if reset["user_id"] == user_id:
                        reset["consumed"] = True
                        reset["confirmation_code_hash"] = None
                        reset["confirmation_expires_at"] = None
                        reset["pending_password_hash"] = None
            return "UPDATE 1"
        if "DELETE FROM app_password_reset_tokens" in query:
            return "DELETE 0"
        if "INSERT INTO app_password_reset_tokens" in query:
            token_hash, user_id, expires_at, code_hash, code_expires_at = args
            self.pool.tokens[token_hash] = {
                "user_id": user_id,
                "expires_at": expires_at,
                "consumed": False,
                "confirmation_code_hash": code_hash,
                "confirmation_expires_at": code_expires_at,
                "confirmation_attempts": 0,
                "confirmation_requests": 1,
                "pending_password_hash": None,
            }
            return "INSERT 0 1"
        if "UPDATE app_users SET password_hash" in query:
            user_id, password_hash = args
            if self.pool.user["id"] != user_id:
                return "UPDATE 0"
            self.pool.user["password_hash"] = password_hash
            return "UPDATE 1"
        raise AssertionError("unexpected password reset update")

    async def fetch(self, query, user_id):
        if "UPDATE app_sessions SET revoked_at" not in query:
            raise AssertionError("unexpected password reset session update")
        revoked = []
        for session in self.pool.sessions:
            if session["user_id"] == user_id and not session["revoked"]:
                session["revoked"] = True
                revoked.append({"id": session["id"]})
        return revoked


class FakePasswordResetPool:
    def __init__(self):
        self.user = {
            "id": 9,
            "email": "member@example.test",
            "password_hash": hash_password("old-password"),
            "approved": True,
            "disabled": False,
        }
        self.tokens = {}
        self.sessions = [
            {"id": "session-a", "user_id": 9, "revoked": False},
            {"id": "session-b", "user_id": 9, "revoked": False},
        ]
        self.connection = FakePasswordResetConnection(self)

    def acquire(self):
        return FakeAsyncContext(self.connection)


class PasswordResetStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool = FakePasswordResetPool()
        self.store = AuthStore(self.pool)

    async def test_reset_codes_are_hashed_rate_limited_and_single_use(self):
        first = await self.store.create_password_reset_challenge(
            " MEMBER@example.test "
        )
        self.assertEqual(first["email"], "member@example.test")
        self.assertTrue(first["token"].startswith("prt_"))
        self.assertIn(_token_hash(first["token"]), self.pool.tokens)
        self.assertNotIn(first["token"], self.pool.tokens)

        second = await self.store.create_password_reset_challenge(
            "member@example.test"
        )
        self.assertTrue(self.pool.tokens[_token_hash(first["token"])]["consumed"])
        self.assertFalse(self.pool.tokens[_token_hash(second["token"])]["consumed"])
        third = await self.store.create_password_reset_challenge(
            "member@example.test"
        )
        self.assertIsNotNone(third)
        self.assertTrue(self.pool.tokens[_token_hash(second["token"])]["consumed"])
        self.assertFalse(self.pool.tokens[_token_hash(third["token"])]["consumed"])
        self.assertIsNone(
            await self.store.create_password_reset_challenge("member@example.test")
        )

        self.assertIsNone(
            await self.store.reset_password_with_confirmation_code(
                first["token"], first["code"], "new-password-123"
            )
        )
        self.assertRegex(third["code"], r"^[0-9]{6}$")
        token_row = self.pool.tokens[_token_hash(third["token"])]
        self.assertTrue(
            verify_password(
                third["code"], token_row["confirmation_code_hash"]
            )
        )
        self.assertTrue(verify_password("old-password", self.pool.user["password_hash"]))
        resend = await self.store.resend_password_reset_code(third["token"])
        self.assertNotEqual(resend["code"], third["code"])
        self.assertFalse(
            verify_password(
                third["code"], token_row["confirmation_code_hash"]
            )
        )
        wrong_code = "000000" if resend["code"] != "000000" else "000001"
        for _ in range(5):
            self.assertIsNone(
                await self.store.reset_password_with_confirmation_code(
                    third["token"], wrong_code, "new-password-123"
                )
            )
        self.assertIsNone(
            await self.store.reset_password_with_confirmation_code(
                third["token"], resend["code"], "new-password-123"
            )
        )
        final_code = await self.store.resend_password_reset_code(
            third["token"]
        )
        self.assertIsNone(
            await self.store.resend_password_reset_code(third["token"])
        )
        sessions = await self.store.reset_password_with_confirmation_code(
            third["token"], final_code["code"], "new-password-123"
        )
        self.assertEqual(sessions, ["session-a", "session-b"])
        self.assertTrue(verify_password("new-password-123", self.pool.user["password_hash"]))
        self.assertTrue(all(session["revoked"] for session in self.pool.sessions))
        self.assertIsNone(
            await self.store.reset_password_with_confirmation_code(
                third["token"], final_code["code"], "another-password-123"
            )
        )

    async def test_reset_request_returns_none_for_unknown_or_disabled_email(self):
        self.assertIsNone(
            await self.store.create_password_reset_challenge("unknown@example.test")
        )
        self.pool.user["disabled"] = True
        self.assertIsNone(
            await self.store.create_password_reset_challenge("member@example.test")
        )


class FakePasswordResetApiStore:
    def __init__(self, issued=None, reset_sessions=None):
        self.issued = issued
        self.reset_sessions = reset_sessions
        self.requested_emails = []
        self.reset_arguments = None
        self.confirmation_arguments = None

    async def create_password_reset_challenge(self, email):
        self.requested_emails.append(email)
        return self.issued

    async def resend_password_reset_code(self, token):
        self.confirmation_arguments = (token,)
        return {"email": "member@example.test", "code": "829104"}

    async def reset_password_with_confirmation_code(self, token, code, new_password):
        self.reset_arguments = (token, code, new_password)
        return self.reset_sessions


class PasswordResetApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = FakePasswordResetApiStore({
            "email": "member@example.test",
            "token": "prt-test-token",
            "code": "829104",
        })
        self.store_patch = patch.object(relay_server, "AUTH_STORE", self.store)
        self.store_patch.start()
        self.addCleanup(self.store_patch.stop)

    async def test_request_sends_code_and_returns_generic_response(self):
        sender = Mock()
        with patch.object(
            relay_server, "_password_reset_email_config_error", return_value=None
        ), patch.object(
            relay_server, "_send_password_reset_code_email", sender
        ):
            result = await relay_server.api_auth_password_reset_request(
                FakeRequest({"email": "member@example.test"})
            )

        body = json.loads(result.body)
        self.assertEqual(result.status_code, 202)
        self.assertIn("If an active account", body["message"])
        self.assertEqual(body["challenge_token"], "prt-test-token")
        self.assertNotIn("829104", result.body.decode())
        sender.assert_called_once_with("member@example.test", "829104")

    async def test_unknown_email_gets_same_generic_response_without_sending(self):
        self.store.issued = None
        sender = Mock()
        with patch.object(
            relay_server, "_password_reset_email_config_error", return_value=None
        ), patch.object(relay_server, "_send_password_reset_code_email", sender):
            result = await relay_server.api_auth_password_reset_request(
                FakeRequest({"email": "unknown@example.test"})
            )

        self.assertEqual(result.status_code, 202)
        self.assertIn("If an active account", json.loads(result.body)["message"])
        self.assertTrue(json.loads(result.body)["challenge_token"].startswith("prt_"))
        sender.assert_not_called()

    async def test_missing_email_configuration_is_reported(self):
        with patch.object(
            relay_server,
            "_password_reset_email_config_error",
            return_value="password reset SMTP settings are missing",
        ):
            with self.assertRaises(HTTPException) as raised:
                await relay_server.api_auth_password_reset_request(
                    FakeRequest({"email": "member@example.test"})
                )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(self.store.requested_emails, [])

    async def test_mail_delivery_failure_keeps_generic_response_and_logs_error(self):
        sender = Mock(side_effect=OSError("smtp connection failed"))
        with patch.object(
            relay_server, "_password_reset_email_config_error", return_value=None
        ), patch.object(
            relay_server, "_send_password_reset_code_email", sender
        ), self.assertLogs("relay", level="ERROR") as captured:
            result = await relay_server.api_auth_password_reset_request(
                FakeRequest({"email": "member@example.test"})
            )

        self.assertEqual(result.status_code, 202)
        self.assertIn("If an active account", json.loads(result.body)["message"])
        self.assertIn("password reset code email delivery failed", captured.output[0])

    async def test_complete_revokes_active_sessions(self):
        self.store.reset_sessions = ["session-a", "session-b"]
        close_sessions = AsyncMock()
        with patch.object(relay_server, "_close_auth_session_sockets", close_sessions):
            result = await relay_server.api_auth_password_reset_complete(
                FakeRequest({
                    "challenge_token": "prt-test-token",
                    "confirmation_code": "829104",
                    "new_password": "new-password-123",
                })
            )

        self.assertEqual(json.loads(result.body), {"status": "ok"})
        self.assertEqual(
            self.store.reset_arguments,
            ("prt-test-token", "829104", "new-password-123"),
        )
        close_sessions.assert_awaited_once_with(["session-a", "session-b"])

    async def test_resend_code_sends_only_to_registered_email(self):
        sender = Mock()
        with patch.object(
            relay_server, "_password_reset_email_config_error", return_value=None
        ), patch.object(
            relay_server, "_send_password_reset_code_email", sender
        ):
            result = await relay_server.api_auth_password_reset_resend_code(
                FakeRequest({"challenge_token": "prt-test-token"})
            )

        self.assertEqual(result.status_code, 202)
        self.assertNotIn("829104", result.body.decode())
        self.assertEqual(
            self.store.confirmation_arguments,
            ("prt-test-token",),
        )
        sender.assert_called_once_with("member@example.test", "829104")

    async def test_complete_rejects_invalid_code_format_and_expired_code(self):
        self.store.reset_sessions = None
        with self.assertRaises(HTTPException) as malformed:
            await relay_server.api_auth_password_reset_complete(
                FakeRequest({
                    "challenge_token": "prt-token",
                    "confirmation_code": "123",
                    "new_password": "new-password-123",
                })
            )
        self.assertEqual(malformed.exception.status_code, 400)

        with self.assertRaises(HTTPException) as expired:
            await relay_server.api_auth_password_reset_complete(
                FakeRequest({
                    "challenge_token": "prt-expired",
                    "confirmation_code": "123456",
                    "new_password": "new-password-123",
                })
            )
        self.assertEqual(expired.exception.status_code, 400)


class PasswordResetEmailTests(unittest.TestCase):
    def test_smtp_delivery_uses_starttls_and_contains_reset_code(self):
        client = MagicMock()
        client.__enter__.return_value = client
        with patch.object(relay_server, "SMTP_HOST", "smtp.example.test"), \
                patch.object(relay_server, "SMTP_PORT", 587), \
                patch.object(relay_server, "SMTP_SECURITY", "starttls"), \
                patch.object(relay_server, "SMTP_USERNAME", "sender@example.test"), \
                patch.object(relay_server, "SMTP_PASSWORD", "smtp-password"), \
                patch.object(relay_server, "SMTP_FROM", "sender@example.test"), \
                patch.object(relay_server.smtplib, "SMTP", return_value=client) as smtp:
            relay_server._send_password_reset_code_email(
                "member@example.test", "829104"
            )

        smtp.assert_called_once_with("smtp.example.test", 587, timeout=15)
        client.ehlo.assert_has_calls([call(), call()])
        client.starttls.assert_called_once()
        client.login.assert_called_once_with("sender@example.test", "smtp-password")
        message = client.send_message.call_args.args[0]
        self.assertEqual(message["To"], "member@example.test")
        self.assertIn("829104", message.get_content())
        self.assertIn("10 minutes", message.get_content())


if __name__ == "__main__":
    unittest.main()
