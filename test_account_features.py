import base64
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

import main
import server as relay_server
from auth_store import AuthStore


class FakeRequest:
    def __init__(self, body):
        self.body = body

    async def json(self):
        return self.body


class FakeAccountStore:
    def __init__(self):
        self.get_account = AsyncMock(return_value={
            "id": 7,
            "username": "member",
            "role": "user",
            "subscription_plan": "monthly",
        })
        self.update_profile_image = AsyncMock(return_value=True)
        self.change_password = AsyncMock(return_value=[])
        self.request_subscription = AsyncMock(return_value={
            "id": 4,
            "plan": "monthly",
            "status": "pending",
        })
        self.request_device_change = AsyncMock(return_value={
            "status": "switched",
            "device_mac": "AA:BB:CC:DD:EE:FF",
            "session_ids": [],
        })
        self.update_user = AsyncMock(return_value={
            "id": 8,
            "username": "member",
            "email": "member@example.test",
            "approved": True,
            "disabled": False,
            "role": "user",
            "device_mac": None,
            "allow_second_device": True,
            "revoked_session_ids": [],
        })
        self.review_subscription_request = AsyncMock(return_value={
            "id": 4,
            "user_id": 7,
            "status": "approved",
        })
        self.authenticate = AsyncMock(return_value={
            "access_token": "landing-token",
            "user": {"username": "member", "role": "user"},
        })
        self.register_user = AsyncMock(return_value={
            "username": "member",
            "email": "member@example.test",
            "role": "user",
        })
        self.get_device_claim = AsyncMock(return_value={
            "device_mac": "AA:BB:CC:DD:EE:FF",
            "expected_device_mac": "00:11:22:33:44:55",
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
        })
        self.consume_device_claim = AsyncMock(return_value={
            "device_mac": "AA:BB:CC:DD:EE:FF",
            "session_ids": ["desktop-session"],
        })
        self.delete_account_device = AsyncMock(return_value=["desktop-session"])
        self.set_user_device_mac = AsyncMock(return_value={
            "device_mac": "AA:BB:CC:DD:EE:FF",
            "session_ids": ["desktop-session"],
        })
        self.find_session = AsyncMock(side_effect=self._find_session)

    @staticmethod
    async def _find_session(token):
        if token not in {"member-token", "admin-token", "app-admin-token"}:
            return None
        role = (
            "project_admin" if token == "admin-token"
            else "admin" if token == "app-admin-token"
            else "user"
        )
        return {
            "id": "00000000-0000-0000-0000-000000000001",
            "user_id": 7,
            "username": "member",
            "email": "member@example.test",
            "role": role,
        }


class FakeManagedUserPool:
    def __init__(self):
        self.args = None
        self.query = ""

    async def fetchrow(self, query, *args):
        self.query = query
        self.args = args
        if "INSERT INTO app_users" in query:
            return {
                "id": 8,
                "subscription_plan": args[6],
                "subscription_expires_at": args[7],
            }
        return {
            "id": args[0],
            "subscription_plan": args[1],
            "subscription_expires_at": datetime.now(timezone.utc),
        }


class FakeRegisterUserPool:
    def __init__(self):
        self.args = None
        self.query = ""

    async def fetchrow(self, query, *args):
        self.query = query
        self.args = args
        return {
            "username": args[0],
            "email": args[1],
            "role": "user",
            "full_name": args[3],
            "country": args[4],
            "city": args[5],
            "user_agreement_accepted_at": datetime.now(timezone.utc),
        }


class FakeSchemaPool:
    def __init__(self):
        self.statements = []

    async def execute(self, query, *_args):
        self.statements.append(query)


class AccountApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = FakeAccountStore()
        self.store_patch = patch.object(relay_server, "AUTH_STORE", self.store)
        self.store_patch.start()
        self.addCleanup(self.store_patch.stop)

    async def test_project_admin_desktop_session_can_use_app_endpoints(self):
        self.store.find_session = AsyncMock(return_value={
            "id": "desktop-session",
            "role": "project_admin",
            "client_type": "desktop",
        })
        with patch.object(relay_server, "check_user_key", return_value=False):
            user_key = await relay_server._auth_header(
                "Bearer project-admin-desktop-token"
            )

        self.assertEqual(user_key, "app:desktop-session")

    async def test_project_admin_web_session_cannot_use_app_endpoints(self):
        self.store.find_session = AsyncMock(return_value={
            "id": "project-admin-session",
            "role": "project_admin",
            "client_type": "project_admin",
        })
        with patch.object(relay_server, "check_user_key", return_value=False):
            with self.assertRaises(HTTPException) as raised:
                await relay_server._auth_header("Bearer project-admin-token")

        self.assertEqual(raised.exception.status_code, 401)

    async def test_account_details_are_returned_for_the_authenticated_user(self):
        result = await relay_server.api_account("Bearer member-token")

        body = json.loads(result.body)
        self.assertEqual(body["account"]["subscription_plan"], "monthly")
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.store.get_account.assert_awaited_once_with(7)

    async def test_project_admin_can_view_user_plan_and_service_key_details(self):
        account = {
            "id": 8,
            "username": "member",
            "email": "member@example.test",
            "role": "user",
            "plan_orders": [{"id": 12, "status": "approved"}],
            "service_keys": [{"category": "delivery", "service_key": "user-bound-key"}],
        }
        self.store.get_account.return_value = account

        result = await relay_server.api_admin_user_details(8, "Bearer admin-token")

        self.assertEqual(result["account"], account)
        self.store.get_account.assert_awaited_once_with(8)

    async def test_regular_user_cannot_view_another_users_admin_details(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_user_details(8, "Bearer member-token")

        self.assertEqual(raised.exception.status_code, 403)
        self.store.get_account.assert_not_awaited()

    async def test_system_admin_account_is_not_returned_as_a_managed_user(self):
        self.store.get_account.return_value = {
            "id": 8,
            "username": "system-admin",
            "role": "project_admin",
        }

        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_user_details(8, "Bearer admin-token")

        self.assertEqual(raised.exception.status_code, 404)

    async def test_landing_login_creates_a_landing_session_for_regular_users(self):
        result = await relay_server.api_auth_landing_login(
            FakeRequest({"identifier": "member", "password": "pass1234"})
        )

        self.assertEqual(result["access_token"], "landing-token")
        self.store.authenticate.assert_awaited_once_with(
            "member", "pass1234", client_type="landing"
        )

    async def test_landing_login_rejects_password_shorter_than_eight(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_auth_landing_login(
                FakeRequest({"identifier": "member", "password": "pass123"})
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.store.authenticate.assert_not_awaited()

    async def test_signup_requires_agreement_and_persists_profile_fields(self):
        body = {
            "full_name": "Member Name",
            "country": "Bangladesh",
            "city": "Dhaka",
            "username": "member",
            "email": "member@example.test",
            "password": "pass1234",
            "user_agreement": True,
        }
        result = await relay_server.api_auth_signup(FakeRequest(body))

        self.assertEqual(result["status"], "ok")
        self.store.register_user.assert_awaited_once_with(
            "member",
            "member@example.test",
            "pass1234",
            "Member Name",
            "Bangladesh",
            "Dhaka",
        )

        for field in ("full_name", "country", "city"):
            original_value = body[field]
            body[field] = " "
            with self.subTest(field=field):
                with self.assertRaises(HTTPException) as raised:
                    await relay_server.api_auth_signup(FakeRequest(body))
                self.assertEqual(raised.exception.status_code, 400)
            body[field] = original_value

        body["user_agreement"] = False
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_auth_signup(FakeRequest(body))
        self.assertEqual(raised.exception.status_code, 400)
        self.store.register_user.assert_awaited_once()

    async def test_signup_accepts_unicode_username_at_five_character_minimum(self):
        body = {
            "full_name": "Member Name",
            "country": "Bangladesh",
            "city": "Dhaka",
            "username": "বাংলা",
            "email": "member@example.test",
            "password": "pass1234",
            "user_agreement": True,
        }

        result = await relay_server.api_auth_signup(FakeRequest(body))

        self.assertEqual(result["status"], "ok")
        self.store.register_user.assert_awaited_once_with(
            "বাংলা",
            "member@example.test",
            "pass1234",
            "Member Name",
            "Bangladesh",
            "Dhaka",
        )

    async def test_signup_rejects_usernames_outside_five_to_thirty_two_characters(self):
        body = {
            "full_name": "Member Name",
            "country": "Bangladesh",
            "city": "Dhaka",
            "username": "abcd",
            "email": "member@example.test",
            "password": "pass1234",
            "user_agreement": True,
        }

        for username in ("abcd", "x" * 33):
            body["username"] = username
            with self.subTest(username=username), self.assertRaises(HTTPException) as raised:
                await relay_server.api_auth_signup(FakeRequest(body))
            self.assertEqual(raised.exception.status_code, 400)

        self.store.register_user.assert_not_awaited()

    async def test_signup_rejects_password_shorter_than_eight(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_auth_signup(FakeRequest({
                "full_name": "Member Name",
                "country": "Bangladesh",
                "city": "Dhaka",
                "username": "member",
                "email": "member@example.test",
                "password": "pass123",
                "user_agreement": True,
            }))

        self.assertEqual(raised.exception.status_code, 400)
        self.store.register_user.assert_not_awaited()

    async def test_device_claim_preview_is_bound_to_the_logged_in_account(self):
        result = await relay_server.api_account_device_claim_preview(
            FakeRequest({"claim_token": "dvc_one-time"}),
            "Bearer member-token",
        )

        self.assertEqual(result["device_mac"], "AA:BB:CC:DD:EE:FF")
        self.store.get_device_claim.assert_awaited_once_with(7, "dvc_one-time")

    async def test_device_claim_replaces_the_registered_device(self):
        result = await relay_server.api_account_device_claim_consume(
            FakeRequest({"claim_token": "dvc_one-time"}),
            "Bearer member-token",
        )

        self.assertEqual(result["device_mac"], "AA:BB:CC:DD:EE:FF")
        self.assertEqual(result["revoked"], 1)
        self.store.consume_device_claim.assert_awaited_once_with(7, "dvc_one-time")

    async def test_account_can_delete_its_registered_device(self):
        result = await relay_server.api_account_delete_device("Bearer member-token")

        self.assertIsNone(result["device_mac"])
        self.assertEqual(result["revoked"], 1)
        self.store.delete_account_device.assert_awaited_once_with(7)

    async def test_admin_can_add_or_replace_a_user_device_mac(self):
        result = await relay_server.api_admin_set_user_device(
            7,
            FakeRequest({"device_mac": "aa-bb-cc-dd-ee-ff"}),
            "Bearer admin-token",
        )

        self.assertEqual(result["device_mac"], "AA:BB:CC:DD:EE:FF")
        self.store.set_user_device_mac.assert_awaited_once_with(
            7, "AA:BB:CC:DD:EE:FF"
        )

    async def test_profile_image_accepts_small_png_data_and_rejects_svg(self):
        png = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")
        result = await relay_server.api_account_profile_image(
            FakeRequest({"image": f"data:image/png;base64,{png}"}),
            "Bearer member-token",
        )

        self.assertEqual(result, {"status": "ok"})
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_account_profile_image(
                FakeRequest({"image": "data:image/svg+xml;base64,PHN2Zz4="}),
                "Bearer member-token",
            )
        self.assertEqual(raised.exception.status_code, 400)
        self.store.update_profile_image.assert_awaited_once()

    async def test_subscription_extension_only_accepts_fixed_plans(self):
        result = await relay_server.api_account_subscription_request(
            FakeRequest({
                "plan": "monthly",
                "payment_reference": "TX-123",
            }),
            "Bearer member-token",
        )

        self.assertEqual(result["request"]["status"], "pending")
        self.store.request_subscription.assert_awaited_once_with(7, "monthly", "TX-123")
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_account_subscription_request(
                FakeRequest({"plan": "custom"}),
                "Bearer member-token",
            )
        self.assertEqual(raised.exception.status_code, 400)

    async def test_device_permission_request_uses_normalized_device_mac(self):
        result = await relay_server.api_auth_device_request(
            FakeRequest({
                "identifier": "member",
                "password": "valid-password",
                "device_mac": "aa-bb-cc-dd-ee-ff",
            })
        )

        self.assertEqual(result["request_status"], "switched")
        self.store.request_device_change.assert_awaited_once_with(
            "member", "valid-password", "AA:BB:CC:DD:EE:FF"
        )

    async def test_system_admin_can_approve_two_simultaneous_devices(self):
        result = await relay_server.api_admin_update_user(
            8,
            FakeRequest({
                "role": "user",
                "approved": True,
                "disabled": False,
                "allow_second_device": True,
            }),
            "Bearer admin-token",
        )

        self.assertTrue(result["user"]["allow_second_device"])
        self.store.update_user.assert_awaited_once_with(
            8,
            role="user",
            approved=True,
            disabled=False,
            allow_second_device=True,
        )

    async def test_admin_subscription_approval_requires_admin_role(self):
        result = await relay_server.api_admin_review_subscription_request(
            4,
            FakeRequest({"approve": True}),
            "Bearer admin-token",
        )

        self.assertEqual(result["request"]["status"], "approved")
        self.store.review_subscription_request.assert_awaited_once_with(
            4, 7, approve=True
        )
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_review_subscription_request(
                4,
                FakeRequest({"approve": True}),
                "Bearer member-token",
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_user_management_rejects_app_admin_role(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_create_user(
                FakeRequest({
                    "username": "member",
                    "email": "member@example.test",
                    "password": "valid-password",
                    "role": "admin",
                }),
                "Bearer admin-token",
            )

        self.assertEqual(raised.exception.status_code, 400)

    async def test_admin_can_create_user_with_unicode_username(self):
        self.store.create_managed_user = AsyncMock(return_value={"id": 8})
        with patch.object(
            relay_server, "_admin_user_json", return_value={"username": "বাংলা"}
        ):
            result = await relay_server.api_admin_create_user(
                FakeRequest({
                    "username": "বাংলা",
                    "email": "member@example.test",
                    "password": "valid-password",
                }),
                "Bearer admin-token",
            )

        self.assertEqual(result["user"]["username"], "বাংলা")
        self.store.create_managed_user.assert_awaited_once_with(
            "বাংলা",
            "member@example.test",
            "valid-password",
            role="user",
            approved=True,
            disabled=False,
            subscription_plan=None,
        )

    async def test_app_admin_cannot_access_project_admin_database_controls(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_status("Bearer app-admin-token")

        self.assertEqual(raised.exception.status_code, 403)


class SubscriptionStoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_password_reset_table_is_created_before_its_migrations(self):
        pool = FakeSchemaPool()

        await AuthStore(pool).initialize()

        statements = [
            " ".join(statement.split()) for statement in pool.statements
        ]
        create_index = next(
            index for index, statement in enumerate(statements)
            if statement.startswith(
                "CREATE TABLE IF NOT EXISTS app_password_reset_tokens"
            )
        )
        alter_indices = [
            index for index, statement in enumerate(statements)
            if statement.startswith("ALTER TABLE app_password_reset_tokens")
        ]

        self.assertTrue(alter_indices)
        self.assertLess(create_index, min(alter_indices))

    async def test_startup_migration_creates_account_and_request_fields(self):
        pool = FakeSchemaPool()

        await AuthStore(pool).initialize()

        migration = "\n".join(pool.statements)
        for expected in (
            "ADD COLUMN IF NOT EXISTS subscription_plan",
            "ADD COLUMN IF NOT EXISTS subscription_expires_at",
            "ADD COLUMN IF NOT EXISTS profile_image",
            "ADD COLUMN IF NOT EXISTS full_name",
            "ADD COLUMN IF NOT EXISTS country",
            "ADD COLUMN IF NOT EXISTS city",
            "ADD COLUMN IF NOT EXISTS user_agreement_accepted_at",
            "ADD COLUMN IF NOT EXISTS device_mac_consent_at",
            "ADD COLUMN IF NOT EXISTS allow_second_device",
            "SET role = 'project_admin'",
            "UPDATE app_users SET role = 'user' WHERE role = 'admin'",
            "CREATE TABLE IF NOT EXISTS app_subscription_requests",
            "CREATE TABLE IF NOT EXISTS app_plan_orders",
            "CREATE TABLE IF NOT EXISTS app_service_keys",
            "ALTER TABLE app_service_keys ALTER COLUMN order_id DROP NOT NULL",
            "ALTER TABLE app_service_keys ALTER COLUMN expires_at DROP NOT NULL",
            "CREATE TABLE IF NOT EXISTS app_device_requests",
            "CREATE TABLE IF NOT EXISTS app_device_claims",
        ):
            self.assertIn(expected, migration)

    async def test_signup_stores_profile_and_agreement_acceptance_timestamp(self):
        pool = FakeRegisterUserPool()
        store = AuthStore(pool)
        with patch("auth_store.hash_password", return_value="password-hash"):
            result = await store.register_user(
                "member",
                "member@example.test",
                "valid-password",
                "Member Name",
                "Bangladesh",
                "Dhaka",
            )

        self.assertIn("user_agreement_accepted_at", pool.query)
        self.assertIn("now()", pool.query)
        self.assertEqual(pool.args[3:], ("Member Name", "Bangladesh", "Dhaka"))
        self.assertEqual(result["full_name"], "Member Name")

    async def test_managed_user_gets_fixed_plan_expiry(self):
        pool = FakeManagedUserPool()
        store = AuthStore(pool)
        before = datetime.now(timezone.utc)
        with patch("auth_store.hash_password", return_value="password-hash"):
            result = await store.create_managed_user(
                "member", "member@example.test", "valid-password",
                subscription_plan="monthly",
            )

        expiry = result["subscription_expires_at"]
        self.assertEqual(pool.args[5], "user")
        self.assertGreaterEqual(expiry - before, timedelta(days=30))
        self.assertLess(expiry - before, timedelta(days=30, seconds=2))

    async def test_managed_user_cannot_be_created_as_an_app_admin(self):
        store = AuthStore(FakeManagedUserPool())

        with self.assertRaisesRegex(ValueError, "must have the user role"):
            await store.create_managed_user(
                "member",
                "member@example.test",
                "valid-password",
                role="admin",
            )

    async def test_admin_subscription_uses_the_fixed_duration_and_safe_interval(self):
        pool = FakeManagedUserPool()
        store = AuthStore(pool)

        await store.set_user_subscription(7, "yearly", extend=True)

        self.assertIn("make_interval(days => $3)", pool.query)
        self.assertEqual(pool.args, (7, "yearly", 365))


class DesktopAccountProxyTests(unittest.IsolatedAsyncioTestCase):
    async def test_account_endpoint_forwards_to_authenticated_relay_account_api(self):
        response = {"status": "ok", "account": {"username": "member"}}
        with patch.object(main, "_require_local_auth") as require_local_auth, \
                patch.object(
                    main, "_relay_auth_request", new=AsyncMock(return_value=response)
                ) as relay_request:
            result = await main.api_account(object())

        self.assertEqual(result, response)
        require_local_auth.assert_called_once()
        relay_request.assert_awaited_once_with("GET", "/api/account")

    async def test_plan_order_proxy_forwards_authenticated_purchase(self):
        body = {"key_count": 1, "duration_months": 3, "categories": ["delivery"]}
        response = {"status": "ok", "order": {"id": 31}}
        with patch.object(main, "_require_local_auth") as require_local_auth, \
                patch.object(
                    main, "_relay_auth_request", new=AsyncMock(return_value=response)
                ) as relay_request:
            result = await main.api_account_create_plan_order(FakeRequest(body))

        self.assertEqual(result, response)
        require_local_auth.assert_called_once()
        relay_request.assert_awaited_once_with(
            "POST", "/api/account/plan-orders", body
        )

    async def test_device_request_forwards_credentials_and_local_device_mac(self):
        class FakeResponse:
            status_code = 200
            is_success = True

            @staticmethod
            def json():
                return {"status": "ok", "request_status": "switched"}

        with patch.object(main, "RELAY_HTTP", "https://relay.example.test"), \
                patch.object(
                    main, "_device_mac_address", return_value="00:11:22:33:44:55"
                ), patch.object(
                    main._http, "post", new=AsyncMock(return_value=FakeResponse())
                ) as relay_post:
            result = await main.api_auth_device_request(FakeRequest({
                "identifier": "member",
                "password": "valid-password",
            }))

        self.assertEqual(result["request_status"], "switched")
        self.assertEqual(
            relay_post.await_args.kwargs["json"],
            {
                "identifier": "member",
                "password": "valid-password",
                "device_mac": "00:11:22:33:44:55",
            },
        )


class DesktopServiceKeyAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_account_session_configures_service_key_relay(self):
        with patch.object(main, "RELAY_HTTP", "https://relay.example.test"), \
                patch.object(main, "USER_KEY", ""), \
                patch.object(main, "AUTH_SESSION_TOKEN", "account-session"):
            result = await main.health()

        self.assertTrue(result["relay_configured"])
        self.assertFalse(result["user_key_set"])


if __name__ == "__main__":
    unittest.main()
