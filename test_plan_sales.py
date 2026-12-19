import base64
import copy
import hashlib
import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

from cryptography.fernet import Fernet
from fastapi import HTTPException

import server as relay_server
from auth_store import (
    AuthStore,
    DEFAULT_LANDING_CONTENT,
    LANDING_BRAND_LOGOS,
    SERVICE_PLAN_PRICES_USD,
    _LEGACY_DEFAULT_CONTACTS,
    _LEGACY_DEFAULT_LANDING_TUTORIALS,
    _LEGACY_DEFAULT_PAYMENT_METHODS,
    _LEGACY_DEFAULT_TUTORIAL_DESCRIPTION,
    _PREVIOUS_DEFAULT_DEMO_VIDEO_URLS,
    _PREVIOUS_DEFAULT_TUTORIAL_IMAGES,
    _SCREENSHOTLESS_DEFAULT_TUTORIAL_DESCRIPTION,
)


PNG_DATA = b"\x89PNG\r\n\x1a\nvalid-test-image"


class FakeRequest:
    def __init__(self, body, authorization=""):
        self.body = body
        self.headers = {"content-length": str(len(json.dumps(body).encode()))}
        self.authorization = authorization

    async def stream(self):
        yield json.dumps(self.body).encode()

    async def json(self):
        return self.body


class FakePlanStore:
    def __init__(self):
        self.create_plan_order = AsyncMock(return_value={
            "id": 31,
            "key_count": 1,
            "duration_months": 3,
            "categories": ["delivery"],
            "amount_usd": 300,
            "payment_method": "binance",
            "payment_reference": "TX-31",
            "status": "pending",
        })
        self.get_payment_settings = AsyncMock(return_value={
            "binance_instructions": "Pay using Binance Pay",
            "binance_qr_data_url": "",
            "card_url": "https://pay.example.test",
            "card_instructions": "Pay by card",
        })
        landing_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        methods = {
            method["id"]: method for method in landing_content["payment_methods"]
        }
        methods["binance"]["enabled"] = True
        methods["binance"]["instructions"] = "Pay using Binance Pay"
        methods["visa"]["enabled"] = True
        methods["visa"]["instructions"] = "Pay by card"
        self.get_landing_content = AsyncMock(return_value=landing_content)
        self.set_landing_content = AsyncMock()
        self.set_payment_settings = AsyncMock()
        self.list_plan_orders = AsyncMock(return_value=[])
        self.get_plan_order_proof = AsyncMock(return_value=None)
        self.has_active_service_key = AsyncMock(return_value=False)
        self.authenticate = AsyncMock(return_value=None)
        self.create_project_admin_download_token = AsyncMock(return_value={
            "download_token": "admin-download-token",
            "expires_at": "2026-12-13T13:25:00+00:00",
            "username": "owner",
        })
        self.consume_project_admin_download_token = AsyncMock(return_value=True)
        self.review_plan_order = AsyncMock(return_value={
            "id": 31,
            "user_id": 7,
            "status": "approved",
            "key_count": 1,
        })
        self.validate_service_key = AsyncMock(return_value=False)
        self.ensure_project_admin_service_keys = AsyncMock(return_value=[
            {
                "category": "delivery",
                "service_key": "sx_owner_delivery",
                "expires_at": None,
            },
        ])

    async def find_session(self, token):
        if token not in {
            "member-token",
            "other-member-token",
            "project-token",
            "project-web-token",
        }:
            return None
        return {
            "id": "session",
            "user_id": 8 if token == "other-member-token" else 7,
            "role": (
                "project_admin"
                if token in {"project-token", "project-web-token"}
                else "user"
            ),
            "client_type": (
                "project_admin"
                if token == "project-web-token"
                else "desktop" if token == "project-token" else "landing"
            ),
            "username": "member",
            "email": "member@example.test",
        }


class FakeKeyConnection:
    def __init__(self, key_count=2, categories=None):
        self.calls = []
        self.key_count = key_count
        self.categories = categories or ["delivery", "wicket"]

    async def fetchrow(self, _query, *_args):
        return {
            "id": 31,
            "user_id": 7,
            "key_count": self.key_count,
            "duration_months": 3,
            "categories": self.categories,
            "status": "pending",
        }

    async def execute(self, query, *args):
        self.calls.append((query, args))

    @asynccontextmanager
    async def transaction(self):
        yield


class FakeKeyPool:
    def __init__(self, key_count=2, categories=None):
        self.connection = FakeKeyConnection(key_count, categories)

    @asynccontextmanager
    async def acquire(self):
        yield self.connection


class FakeOwnerServiceKeyPool:
    def __init__(self):
        self.records = []
        self.insert_count = 0

    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, query, *args):
        if "SELECT id FROM app_users" in query:
            return {"id": args[0]}
        raise AssertionError("unexpected owner service-key row query")

    async def execute(self, query, *args):
        if "INSERT INTO app_service_keys" in query:
            self.insert_count += 1
            self.records.append({
                "user_id": args[0],
                "category": args[1],
                "key_hash": args[2],
                "encrypted_secret": args[3],
                "expires_at": None,
                "revoked_at": None,
            })
            return "INSERT 0 1"
        raise AssertionError("unexpected owner service-key update")

    async def fetch(self, query, user_id):
        if "order_id IS NULL" not in query or user_id != 7:
            raise AssertionError("unexpected owner service-key lookup")
        return [
            row for row in self.records
            if row["user_id"] == user_id
            and row["revoked_at"] is None
            and row["expires_at"] is None
        ]


class FakeOrderInsertPool:
    def __init__(self, content=None):
        self.args = None
        self.content = copy.deepcopy(content or DEFAULT_LANDING_CONTENT)
        self.content["payment_methods"][0]["enabled"] = True
        self.content["payment_methods"][1]["enabled"] = True
        self.content["payment_methods"][0]["instructions"] = "Binance payment instructions"
        self.content["payment_methods"][1]["instructions"] = "Card payment instructions"

    async def fetch(self, _query, *_args):
        return [{
            "setting_key": "landing_page_content",
            "setting_value": json.dumps(self.content),
        }]

    async def fetchrow(self, _query, *args):
        self.args = args
        return {
            "id": 31,
            "key_count": args[1],
            "duration_months": args[2],
            "categories": args[3],
            "amount_usd": args[4],
            "payment_method": args[5],
            "payment_reference": args[6],
            "status": "pending",
        }


class PlanSalesApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = FakePlanStore()
        self.store_patch = patch.object(relay_server, "AUTH_STORE", self.store)
        self.store_patch.start()
        self.addCleanup(self.store_patch.stop)

    async def test_public_plan_catalog_matches_fixed_prices(self):
        result = await relay_server.api_service_plans()

        self.assertEqual(result["months"], [1, 3, 6, 12])
        self.assertEqual(result["prices_usd"]["1"]["3"], 300)
        self.assertEqual(result["prices_usd"]["3"]["12"], 2800)

    async def test_public_payment_settings_include_enabled_method_logos(self):
        content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        visa = next(
            method for method in content["payment_methods"]
            if method["id"] == "visa"
        )
        visa.update({
            "enabled": True,
            "instructions": "Manual payment",
            "logo_url": LANDING_BRAND_LOGOS["visa"],
        })
        self.store.get_landing_content.return_value = content

        result = await relay_server.api_public_payment_settings()

        body = json.loads(result.body)
        self.assertEqual(
            body["settings"]["payment_methods"],
            [visa],
        )

    async def test_default_landing_content_has_preloaded_brand_logos(self):
        contacts = {
            contact["id"]: contact["logo_url"]
            for contact in DEFAULT_LANDING_CONTENT["contacts"]
        }
        methods = {
            method["id"]: method["logo_url"]
            for method in DEFAULT_LANDING_CONTENT["payment_methods"]
        }

        self.assertEqual(contacts["telegram"], LANDING_BRAND_LOGOS["telegram"])
        self.assertEqual(contacts["email"], LANDING_BRAND_LOGOS["email"])
        self.assertEqual(methods["visa"], LANDING_BRAND_LOGOS["visa"])
        self.assertEqual(methods["mastercard"], LANDING_BRAND_LOGOS["mastercard"])
        self.assertEqual(methods["binance"], LANDING_BRAND_LOGOS["binance"])

    async def test_brand_asset_route_serves_only_bundled_assets(self):
        result = await relay_server.api_brand_asset("visa.svg")

        self.assertEqual(result.media_type, "image/svg+xml")
        self.assertTrue(Path(result.path).is_file())
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_brand_asset("../server.py")
        self.assertEqual(raised.exception.status_code, 404)

    async def test_download_info_requires_an_active_key_and_account_session(self):
        self.store.has_active_service_key.return_value = False
        with patch.object(relay_server, "APP_INSTALLER_FILE", Path(__file__)):
            result = await relay_server.app_download_info("Bearer member-token")

        body = json.loads(result.body)
        self.assertFalse(body["available"])
        self.assertFalse(body["has_active_service_key"])
        self.assertTrue(body["installer_available"])
        self.store.has_active_service_key.assert_awaited_once_with(7)
        self.assertEqual(result.headers["cache-control"], "no-store")

        with self.assertRaises(HTTPException) as raised:
            await relay_server.app_download_info(None)
        self.assertEqual(raised.exception.status_code, 401)

    async def test_project_admin_session_cannot_bypass_download_token_flow(self):
        with patch.object(relay_server, "APP_INSTALLER_FILE", Path(__file__)):
            with self.assertRaises(HTTPException) as info_error:
                await relay_server.app_download_info("Bearer project-token")
            with self.assertRaises(HTTPException) as download_error:
                await relay_server.app_download("Bearer project-token")

        self.assertEqual(info_error.exception.status_code, 403)
        self.assertEqual(download_error.exception.status_code, 403)
        self.store.has_active_service_key.assert_not_awaited()

    async def test_project_admin_can_retrieve_permanent_owner_service_keys(self):
        result = await relay_server.api_admin_owner_service_keys(
            "Bearer project-token"
        )

        body = json.loads(result.body)
        self.assertEqual(body["keys"][0]["category"], "delivery")
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.store.ensure_project_admin_service_keys.assert_awaited_once_with(7)
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_owner_service_keys("Bearer member-token")
        self.assertEqual(raised.exception.status_code, 403)

    async def test_landing_login_detects_project_admin_and_issues_download_only_token(self):
        with patch.object(relay_server, "APP_INSTALLER_FILE", Path(__file__)):
            result = await relay_server.api_auth_landing_login(
                FakeRequest({
                    "identifier": "owner",
                    "password": "valid-password",
                })
            )

        body = json.loads(result.body)
        self.assertEqual(body["download_token"], "admin-download-token")
        self.assertEqual(body["login_type"], "project_admin_download")
        self.assertEqual(body["user"]["username"], "owner")
        self.assertNotIn("access_token", body)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.store.create_project_admin_download_token.assert_awaited_once_with(
            "owner", "valid-password"
        )

    async def test_short_lived_admin_download_token_downloads_once(self):
        with patch.object(relay_server, "APP_INSTALLER_FILE", Path(__file__)):
            result = await relay_server.app_download(
                "Bearer admin-download-token"
            )

        self.assertEqual(Path(result.path), Path(__file__))
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.store.consume_project_admin_download_token.assert_awaited_once_with(
            "admin-download-token"
        )

    async def test_download_requires_an_active_service_key(self):
        self.store.has_active_service_key.return_value = False
        with patch.object(relay_server, "APP_INSTALLER_FILE", Path(__file__)):
            with self.assertRaises(HTTPException) as raised:
                await relay_server.app_download("Bearer member-token")

        self.assertEqual(raised.exception.status_code, 403)
        self.store.has_active_service_key.assert_awaited_once_with(7)

    async def test_account_with_active_key_can_download_installer(self):
        self.store.has_active_service_key.return_value = True
        with patch.object(relay_server, "APP_INSTALLER_FILE", Path(__file__)):
            result = await relay_server.app_download("Bearer member-token")

        self.assertEqual(Path(result.path), Path(__file__))
        self.assertEqual(
            result.media_type,
            "application/vnd.microsoft.portable-executable",
        )

    async def test_plan_order_uses_authenticated_user_and_image_proof(self):
        screenshot = "data:image/png;base64," + base64.b64encode(PNG_DATA).decode()
        result = await relay_server.api_account_create_plan_order(
            FakeRequest({
                "key_count": 1,
                "duration_months": 3,
                "categories": ["delivery"],
                "payment_method": "binance",
                "payment_reference": " TX-31 ",
                "payment_proof": screenshot,
            }),
            "Bearer member-token",
        )

        self.assertEqual(result.status_code, 201)
        self.store.create_plan_order.assert_awaited_once_with(
            7, 1, 3, ["delivery"], "binance", "TX-31", PNG_DATA, "image/png"
        )

    async def test_plan_order_accepts_three_distinct_categories_for_three_keys(self):
        screenshot = "data:image/png;base64," + base64.b64encode(PNG_DATA).decode()
        categories = ["delivery", "wicket", "batsman"]

        result = await relay_server.api_account_create_plan_order(
            FakeRequest({
                "key_count": 3,
                "duration_months": 3,
                "categories": categories,
                "payment_method": "binance",
                "payment_reference": "TX-33",
                "payment_proof": screenshot,
            }),
            "Bearer member-token",
        )

        self.assertEqual(result.status_code, 201)
        self.store.create_plan_order.assert_awaited_once_with(
            7, 3, 3, categories, "binance", "TX-33", PNG_DATA, "image/png"
        )

    async def test_plan_order_rejects_more_than_three_keys(self):
        screenshot = "data:image/png;base64," + base64.b64encode(PNG_DATA).decode()
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_account_create_plan_order(
                FakeRequest({
                    "key_count": 4,
                    "duration_months": 3,
                    "categories": ["delivery", "wicket", "batsman"],
                    "payment_method": "binance",
                    "payment_reference": "TX-34",
                    "payment_proof": screenshot,
                }),
                "Bearer member-token",
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.store.create_plan_order.assert_not_awaited()

    async def test_plan_order_rejects_mismatched_category_count(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_account_create_plan_order(
                FakeRequest({
                    "key_count": 2,
                    "duration_months": 3,
                    "categories": ["delivery"],
                    "payment_method": "binance",
                    "payment_reference": "TX-31",
                    "payment_proof": "data:image/png;base64,"
                    + base64.b64encode(PNG_DATA).decode(),
                }),
                "Bearer member-token",
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.store.create_plan_order.assert_not_awaited()

    async def test_plan_order_requires_configured_payment_details(self):
        content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        content["payment_methods"][0]["instructions"] = ""
        content["payment_methods"][0]["qr_url"] = ""
        self.store.get_landing_content.return_value = content
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_account_create_plan_order(
                FakeRequest({
                    "key_count": 1,
                    "duration_months": 1,
                    "categories": ["delivery"],
                    "payment_method": "binance",
                    "payment_reference": "TX-31",
                    "payment_proof": "data:image/png;base64,"
                    + base64.b64encode(PNG_DATA).decode(),
                }),
                "Bearer member-token",
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.store.create_plan_order.assert_not_awaited()

    async def test_custom_enabled_payment_method_can_create_order(self):
        content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        content["payment_methods"] = [{
            "id": "bank-transfer",
            "label": "Bank transfer",
            "enabled": True,
            "instructions": "Send payment to the configured account.",
            "payment_url": "",
            "qr_url": "",
        }]
        self.store.get_landing_content.return_value = content
        screenshot = "data:image/png;base64," + base64.b64encode(PNG_DATA).decode()

        result = await relay_server.api_account_create_plan_order(
            FakeRequest({
                "key_count": 1,
                "duration_months": 1,
                "categories": ["delivery"],
                "payment_method": "bank-transfer",
                "payment_reference": "BANK-31",
                "payment_proof": screenshot,
            }),
            "Bearer member-token",
        )

        self.assertEqual(result.status_code, 201)
        self.store.create_plan_order.assert_awaited_once_with(
            7, 1, 1, ["delivery"], "bank-transfer", "BANK-31", PNG_DATA, "image/png"
        )

    async def test_landing_content_can_only_be_changed_by_project_admin(self):
        body = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        result = await relay_server.api_admin_set_landing_content(
            FakeRequest(body), "Bearer project-token"
        )

        self.assertEqual(result.status_code, 200)
        self.store.set_landing_content.assert_awaited_once_with(body)
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_set_landing_content(
                FakeRequest(body), "Bearer member-token"
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_removed_market_guide_content_is_not_accepted(self):
        body = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        body["market_guide_cards"] = []

        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_set_landing_content(
                FakeRequest(body), "Bearer project-token"
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.store.set_landing_content.assert_not_awaited()

    async def test_landing_policy_text_is_saved_and_required(self):
        body = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        body["terms_of_use_text"] = "Updated terms for testing."

        result = await relay_server.api_admin_set_landing_content(
            FakeRequest(body), "Bearer project-token"
        )

        self.assertEqual(result.status_code, 200)
        saved = self.store.set_landing_content.await_args.args[0]
        self.assertEqual(saved["terms_of_use_text"], "Updated terms for testing.")

        body["privacy_policy_text"] = ""
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_set_landing_content(
                FakeRequest(body), "Bearer project-token"
            )
        self.assertEqual(raised.exception.status_code, 400)

    async def test_home_and_demo_video_urls_are_saved_independently(self):
        body = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        body["home_video_url"] = (
            "/landing-media/0123456789abcdef0123456789abcdef.mp4"
        )
        body["demo_video_url"] = "/landing-media/demo_video.mp4"

        result = await relay_server.api_admin_set_landing_content(
            FakeRequest(body), "Bearer project-token"
        )

        self.assertEqual(result.status_code, 200)
        saved = self.store.set_landing_content.await_args.args[0]
        self.assertEqual(saved["home_video_url"], body["home_video_url"])
        self.assertEqual(saved["demo_video_url"], body["demo_video_url"])

    async def test_user_management_landing_copy_is_saved(self):
        body = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        body["user_management_title"] = "Account and user management"
        body["user_management_description"] = (
            "Create an account or sign in to manage plans and service keys."
        )

        result = await relay_server.api_admin_set_landing_content(
            FakeRequest(body), "Bearer project-token"
        )

        self.assertEqual(result.status_code, 200)
        saved = self.store.set_landing_content.await_args.args[0]
        self.assertEqual(
            saved["user_management_title"],
            body["user_management_title"],
        )
        self.assertEqual(
            saved["user_management_description"],
            body["user_management_description"],
        )

    async def test_landing_content_rejects_non_https_payment_links(self):
        body = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        body["payment_methods"][0]["payment_url"] = "http://pay.example.test"
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_set_landing_content(
                FakeRequest(body), "Bearer project-token"
            )
        self.assertEqual(raised.exception.status_code, 400)
        self.store.set_landing_content.assert_not_awaited()

    async def test_landing_content_accepts_custom_contact_methods(self):
        body = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        body["contacts"].append({
            "id": "support-phone",
            "label": "Phone support",
            "url": "tel:+15551234567",
        })

        result = await relay_server.api_admin_set_landing_content(
            FakeRequest(body), "Bearer project-token"
        )

        self.assertEqual(result.status_code, 200)
        saved = self.store.set_landing_content.await_args.args[0]
        self.assertEqual(saved["contacts"][-1]["label"], "Phone support")
        self.assertEqual(saved["contacts"][-1]["logo_url"], "")

    async def test_landing_content_sets_known_brand_logos_automatically(self):
        body = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        body["contacts"][0]["logo_url"] = "https://untrusted.example/logo.png"
        body["payment_methods"][0]["logo_url"] = "/brand-assets/untrusted.svg"

        result = await relay_server.api_admin_set_landing_content(
            FakeRequest(body), "Bearer project-token"
        )

        self.assertEqual(result.status_code, 200)
        saved = self.store.set_landing_content.await_args.args[0]
        self.assertEqual(
            saved["contacts"][0]["logo_url"],
            LANDING_BRAND_LOGOS["telegram"],
        )
        self.assertEqual(
            saved["payment_methods"][0]["logo_url"],
            LANDING_BRAND_LOGOS["visa"],
        )

    async def test_landing_content_rejects_unsafe_contact_links(self):
        body = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        body["contacts"][0]["url"] = "javascript:alert(1)"

        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_set_landing_content(
                FakeRequest(body), "Bearer project-token"
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.store.set_landing_content.assert_not_awaited()

    async def test_landing_media_upload_validates_type_and_stores_generated_name(self):
        class UploadRequest:
            headers = {
                "content-length": str(len(PNG_DATA)),
                "content-type": "image/png",
            }

            async def stream(self):
                yield PNG_DATA

        with tempfile.TemporaryDirectory() as media_dir:
            with patch.object(relay_server, "LANDING_MEDIA_DIR", Path(media_dir)):
                result = await relay_server.api_admin_upload_landing_media(
                    UploadRequest(), "image", "Bearer project-token"
                )
                self.assertEqual(result["status"], "ok")
                filename = result["url"].rsplit("/", 1)[-1]
                self.assertRegex(filename, r"^[a-f0-9]{32}\.png$")
                self.assertEqual((Path(media_dir) / filename).read_bytes(), PNG_DATA)

    async def test_named_default_demo_video_is_served_without_opening_other_names(self):
        self.assertEqual(
            DEFAULT_LANDING_CONTENT["demo_video_url"],
            "/landing-media/demo_video.mp4",
        )
        with tempfile.TemporaryDirectory() as media_dir:
            video_path = Path(media_dir) / "demo_video.mp4"
            video_path.write_bytes(b"test video")
            with patch.object(relay_server, "LANDING_MEDIA_DIR", Path(media_dir)):
                response = await relay_server.api_landing_media("demo_video.mp4")
                self.assertEqual(Path(response.path), video_path)
                self.assertEqual(response.media_type, "video/mp4")

                with self.assertRaises(HTTPException) as raised:
                    await relay_server.api_landing_media("other.mp4")
                self.assertEqual(raised.exception.status_code, 404)

    async def test_public_plan_catalog_uses_admin_configured_prices(self):
        content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        content["prices_usd"]["1"]["3"] = 345
        self.store.get_landing_content.return_value = content

        result = await relay_server.api_service_plans()

        self.assertEqual(result["prices_usd"]["1"]["3"], 345)

    async def test_only_project_admin_can_review_a_plan_order(self):
        await relay_server.api_admin_review_plan_order(
            31, FakeRequest({"approve": True}), "Bearer project-token"
        )
        self.store.review_plan_order.assert_awaited_once_with(
            31, 7, approve=True
        )

        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_review_plan_order(
                31, FakeRequest({"approve": True}), "Bearer member-token"
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_only_project_admin_can_configure_payment_details(self):
        body = {
            "binance_instructions": "Pay by Binance Pay",
            "binance_qr_data_url": "",
            "card_url": "https://pay.example.test/checkout",
            "card_instructions": "Pay by card",
        }
        result = await relay_server.api_admin_set_payment_settings(
            FakeRequest(body), "Bearer project-token"
        )

        self.assertEqual(result["status"], "ok")
        self.store.set_payment_settings.assert_awaited_once_with(body)
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_set_payment_settings(
                FakeRequest(body), "Bearer member-token"
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_card_payment_link_must_use_https(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_admin_set_payment_settings(
                FakeRequest({
                    "binance_instructions": "",
                    "binance_qr_data_url": "",
                    "card_url": "http://pay.example.test",
                    "card_instructions": "",
                }),
                "Bearer project-token",
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.store.set_payment_settings.assert_not_awaited()

    async def test_purchased_key_is_rejected_for_a_different_account(self):
        self.store.validate_service_key.return_value = False
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_validate_service_key(
                FakeRequest({
                    "category": "delivery",
                    "service_key": "sx_example",
                }),
                "Bearer other-member-token",
            )

        self.assertEqual(raised.exception.status_code, 403)
        self.store.validate_service_key.assert_awaited_once_with(
            8, "delivery", "sx_example"
        )

    async def test_service_key_validation_rejects_legacy_user_auth(self):
        with patch.object(relay_server, "check_user_key", return_value=True):
            with self.assertRaises(HTTPException) as raised:
                await relay_server.api_validate_service_key(
                    FakeRequest({
                        "category": "delivery",
                        "service_key": "sx_example",
                    }),
                    "Bearer legacy-user-key",
                )

        self.assertEqual(raised.exception.status_code, 401)
        self.store.validate_service_key.assert_not_awaited()

    async def test_project_admin_desktop_can_validate_its_owner_key(self):
        self.store.validate_service_key.return_value = True
        result = await relay_server.api_validate_service_key(
            FakeRequest({
                "category": "delivery",
                "service_key": "sx_owner_delivery",
            }),
            "Bearer project-token",
        )

        self.assertEqual(result, {"status": "ok", "valid": True})
        self.store.validate_service_key.assert_awaited_once_with(
            7, "delivery", "sx_owner_delivery"
        )

    async def test_project_admin_web_session_cannot_validate_owner_keys(self):
        with self.assertRaises(HTTPException) as raised:
            await relay_server.api_validate_service_key(
                FakeRequest({
                    "category": "delivery",
                    "service_key": "sx_owner_delivery",
                }),
                "Bearer project-web-token",
            )

        self.assertEqual(raised.exception.status_code, 403)
        self.store.validate_service_key.assert_not_awaited()


class PlanSalesStoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_company_logo_mark_is_served_as_svg(self):
        response = await relay_server.company_logo_mark()

        self.assertEqual(response.media_type, "image/svg+xml")
        self.assertEqual(response.path, relay_server.COMPANY_LOGO_MARK)

    async def test_stored_default_contact_title_is_updated(self):
        stored_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        stored_content["contact_title"] = "Need help?"

        class Pool:
            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(stored_content),
                }]

        content = await AuthStore(Pool()).get_landing_content()

        self.assertEqual(content["contact_title"], "Contact us")

    async def test_stored_legacy_contacts_are_migrated_to_editable_methods(self):
        legacy_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        legacy_content["contacts"] = {
            "telegram_url": "https://t.me/support",
            "live_chat_url": "",
            "email": "help@example.test",
        }
        legacy_content["footer_text"] = "Spider X · Cricket Automation"
        for field in (
            "footer_description",
            "risk_notice",
            "terms_of_use_text",
            "privacy_policy_text",
            "refund_policy_text",
        ):
            legacy_content.pop(field)
        legacy_content.update({
            "market_guide_title": "How to Read the Market Labels",
            "market_guide_intro": "Legacy introduction",
            "market_guide_risk": "Legacy risk notice",
            "market_guide_cards": [{"id": "legacy"}],
        })

        class Pool:
            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(legacy_content),
                }]

        content = await AuthStore(Pool()).get_landing_content()

        contacts = {contact["id"]: contact for contact in content["contacts"]}
        self.assertEqual(contacts["telegram"]["url"], "https://t.me/support")
        self.assertEqual(contacts["email"]["url"], "mailto:help@example.test")
        self.assertEqual(
            contacts["telegram"]["logo_url"],
            LANDING_BRAND_LOGOS["telegram"],
        )
        self.assertIn("whatsapp", [contact["id"] for contact in content["contacts"]])
        self.assertEqual(content["footer_text"], "© 2026 Spider X. All rights reserved.")
        for field in (
            "market_guide_title",
            "market_guide_intro",
            "market_guide_risk",
            "market_guide_cards",
        ):
            self.assertNotIn(field, content)
        self.assertIn("automated AI tool", content["terms_of_use_text"])
        self.assertIn("payment proof", content["refund_policy_text"])

    async def test_default_payment_and_contact_methods_gain_brand_options(self):
        stored_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        stored_content["contacts"] = copy.deepcopy(_LEGACY_DEFAULT_CONTACTS)
        stored_content["payment_methods"] = copy.deepcopy(
            _LEGACY_DEFAULT_PAYMENT_METHODS
        )

        class Pool:
            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(stored_content),
                }]

        content = await AuthStore(Pool()).get_landing_content()

        self.assertEqual(
            [contact["id"] for contact in content["contacts"]],
            ["telegram", "whatsapp", "email", "live-chat"],
        )
        self.assertEqual(
            [method["id"] for method in content["payment_methods"]],
            ["visa", "mastercard", "binance"],
        )

    async def test_saved_blank_default_logos_are_filled_from_brand_assets(self):
        stored_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        for contact in stored_content["contacts"]:
            contact["logo_url"] = ""
        for method in stored_content["payment_methods"]:
            method["logo_url"] = ""

        class Pool:
            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(stored_content),
                }]

        content = await AuthStore(Pool()).get_landing_content()

        contacts = {item["id"]: item["logo_url"] for item in content["contacts"]}
        methods = {
            item["id"]: item["logo_url"] for item in content["payment_methods"]
        }
        self.assertEqual(contacts["telegram"], LANDING_BRAND_LOGOS["telegram"])
        self.assertEqual(contacts["email"], LANDING_BRAND_LOGOS["email"])
        self.assertEqual(methods["visa"], LANDING_BRAND_LOGOS["visa"])
        self.assertEqual(methods["binance"], LANDING_BRAND_LOGOS["binance"])

    async def test_legacy_default_tutorials_migrate_to_walkthrough_content(self):
        stored_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        stored_content["tutorial_description"] = _LEGACY_DEFAULT_TUTORIAL_DESCRIPTION
        stored_content["tutorials"] = copy.deepcopy(
            _LEGACY_DEFAULT_LANDING_TUTORIALS
        )
        stored_content["demo_video_url"] = ""
        stored_content["hero_title"] = "Custom landing headline"

        class Pool:
            saved_value = None

            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(stored_content),
                }]

            async def execute(self, _query, value, _setting_key):
                self.saved_value = value

        pool = Pool()
        content = await AuthStore(pool).get_landing_content()

        self.assertEqual(
            content["demo_video_url"],
            DEFAULT_LANDING_CONTENT["demo_video_url"],
        )
        self.assertEqual(content["hero_title"], "Custom landing headline")
        self.assertEqual(content["tutorials"], DEFAULT_LANDING_CONTENT["tutorials"])
        self.assertIsNotNone(pool.saved_value)
        self.assertEqual(
            json.loads(pool.saved_value)["demo_video_url"],
            DEFAULT_LANDING_CONTENT["demo_video_url"],
        )

    async def test_default_demo_video_migrates_and_custom_video_is_preserved(self):
        class Pool:
            def __init__(self, content):
                self.content = content
                self.saved_value = None

            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(self.content),
                }]

            async def execute(self, _query, value, _setting_key):
                self.saved_value = value

        for previous_url in _PREVIOUS_DEFAULT_DEMO_VIDEO_URLS:
            with self.subTest(previous_url=previous_url):
                stored_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
                stored_content["demo_video_url"] = previous_url
                pool = Pool(stored_content)
                content = await AuthStore(pool).get_landing_content()

                self.assertEqual(
                    content["demo_video_url"],
                    DEFAULT_LANDING_CONTENT["demo_video_url"],
                )
                self.assertEqual(
                    json.loads(pool.saved_value)["demo_video_url"],
                    DEFAULT_LANDING_CONTENT["demo_video_url"],
                )

        custom_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        custom_content["demo_video_url"] = (
            "/landing-media/0123456789abcdef0123456789abcdef.mp4"
        )
        custom_pool = Pool(custom_content)
        custom_result = await AuthStore(custom_pool).get_landing_content()

        self.assertEqual(
            custom_result["demo_video_url"],
            custom_content["demo_video_url"],
        )
        self.assertIsNone(custom_pool.saved_value)

    async def test_existing_home_video_is_migrated_from_previous_demo_video(self):
        stored_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        stored_content.pop("home_video_url")
        stored_content["demo_video_url"] = (
            "/landing-media/0123456789abcdef0123456789abcdef.mp4"
        )

        class Pool:
            saved_value = None

            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(stored_content),
                }]

            async def execute(self, _query, value, _setting_key):
                self.saved_value = value

        pool = Pool()
        content = await AuthStore(pool).get_landing_content()

        self.assertEqual(
            content["home_video_url"],
            stored_content["demo_video_url"],
        )
        self.assertEqual(
            content["demo_video_url"],
            stored_content["demo_video_url"],
        )
        self.assertEqual(
            json.loads(pool.saved_value)["home_video_url"],
            stored_content["demo_video_url"],
        )

    async def test_default_tutorial_screenshots_migrate_without_overwriting_other_content(
        self,
    ):
        stored_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        stored_content["tutorial_description"] = (
            _SCREENSHOTLESS_DEFAULT_TUTORIAL_DESCRIPTION
        )
        for tutorial in stored_content["tutorials"]:
            tutorial["image_url"] = ""
        stored_content["hero_title"] = "Custom landing headline"

        class Pool:
            saved_value = None

            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(stored_content),
                }]

            async def execute(self, _query, value, _setting_key):
                self.saved_value = value

        pool = Pool()
        content = await AuthStore(pool).get_landing_content()

        self.assertEqual(content["hero_title"], "Custom landing headline")
        self.assertEqual(
            content["tutorial_description"],
            DEFAULT_LANDING_CONTENT["tutorial_description"],
        )
        self.assertEqual(content["tutorials"], DEFAULT_LANDING_CONTENT["tutorials"])
        self.assertIsNotNone(pool.saved_value)
        for tutorial in content["tutorials"]:
            self.assertTrue(
                relay_server.LANDING_IMAGE_URL_RE.fullmatch(tutorial["image_url"])
            )
            image_path = Path(__file__).resolve().parents[1] / "landing_media" / (
                tutorial["image_url"].rsplit("/", 1)[-1]
            )
            self.assertTrue(image_path.is_file(), tutorial["image_url"])

    async def test_previous_default_tutorial_screenshots_migrate_to_section_guides(
        self,
    ):
        stored_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        for tutorial in stored_content["tutorials"]:
            tutorial["image_url"] = _PREVIOUS_DEFAULT_TUTORIAL_IMAGES[
                tutorial["id"]
            ]
        stored_content["hero_title"] = "Custom landing headline"

        class Pool:
            saved_value = None

            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(stored_content),
                }]

            async def execute(self, _query, value, _setting_key):
                self.saved_value = value

        pool = Pool()
        content = await AuthStore(pool).get_landing_content()

        self.assertEqual(content["hero_title"], "Custom landing headline")
        self.assertEqual(content["tutorials"], DEFAULT_LANDING_CONTENT["tutorials"])
        self.assertIsNotNone(pool.saved_value)

    async def test_pre_navigation_tutorial_defaults_gain_navigation_guide(self):
        stored_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        stored_content["tutorial_description"] = (
            _SCREENSHOTLESS_DEFAULT_TUTORIAL_DESCRIPTION
        )
        stored_content["tutorials"] = [
            tutorial
            for tutorial in stored_content["tutorials"]
            if tutorial["id"] not in {
                "navigation",
                "fixture-engine-flow",
                "live-metrics",
            }
        ]
        for tutorial in stored_content["tutorials"]:
            tutorial["image_url"] = ""

        class Pool:
            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(stored_content),
                }]

            async def execute(self, _query, _value, _setting_key):
                pass

        content = await AuthStore(Pool()).get_landing_content()

        self.assertEqual(content["tutorials"], DEFAULT_LANDING_CONTENT["tutorials"])

    async def test_previous_screenshot_tutorial_defaults_gain_metric_guides(self):
        stored_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        for tutorial in stored_content["tutorials"]:
            tutorial["image_url"] = _PREVIOUS_DEFAULT_TUTORIAL_IMAGES[
                tutorial["id"]
            ]
        stored_content["tutorials"] = [
            tutorial
            for tutorial in stored_content["tutorials"]
            if tutorial["id"] not in {"fixture-engine-flow", "live-metrics"}
        ]

        class Pool:
            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(stored_content),
                }]

            async def execute(self, _query, _value, _setting_key):
                pass

        content = await AuthStore(Pool()).get_landing_content()

        self.assertEqual(content["tutorials"], DEFAULT_LANDING_CONTENT["tutorials"])

    async def test_custom_tutorials_are_not_overwritten_by_default_migration(self):
        stored_content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        stored_content["tutorial_description"] = _LEGACY_DEFAULT_TUTORIAL_DESCRIPTION
        stored_content["tutorials"] = copy.deepcopy(
            _LEGACY_DEFAULT_LANDING_TUTORIALS
        )
        stored_content["tutorials"][0]["title"] = "My custom install guide"
        stored_content["demo_video_url"] = ""

        class Pool:
            async def fetch(self, _query):
                return [{
                    "setting_key": "landing_page_content",
                    "setting_value": json.dumps(stored_content),
                }]

        content = await AuthStore(Pool()).get_landing_content()

        self.assertEqual(content["tutorials"][0]["title"], "My custom install guide")
        self.assertEqual(content["demo_video_url"], "")

    async def test_legacy_payment_settings_enable_only_configured_methods(self):
        class Pool:
            async def fetch(self, _query):
                return [
                    {"setting_key": "payment_binance_instructions", "setting_value": "Pay by Binance"},
                    {"setting_key": "payment_card_instructions", "setting_value": ""},
                    {"setting_key": "payment_card_url", "setting_value": ""},
                    {"setting_key": "payment_binance_qr_data_url", "setting_value": ""},
                ]

        content = await AuthStore(Pool()).get_landing_content()

        methods = {
            method["id"]: method for method in content["payment_methods"]
        }
        self.assertTrue(methods["binance"]["enabled"])
        self.assertFalse(methods["visa"]["enabled"])
        self.assertFalse(methods["mastercard"]["enabled"])

    async def test_legacy_card_settings_are_available_for_both_card_brands(self):
        class Pool:
            async def fetch(self, _query):
                return [
                    {"setting_key": "payment_card_instructions", "setting_value": "Pay by card"},
                    {"setting_key": "payment_card_url", "setting_value": "https://pay.example.test"},
                ]

        content = await AuthStore(Pool()).get_landing_content()
        methods = {
            method["id"]: method for method in content["payment_methods"]
        }

        for brand in ("visa", "mastercard"):
            self.assertTrue(methods[brand]["enabled"])
            self.assertEqual(methods[brand]["instructions"], "Pay by card")
            self.assertEqual(
                methods[brand]["payment_url"],
                "https://pay.example.test",
            )

    async def test_fixed_matrix_values_are_not_derived_from_monthly_price(self):
        self.assertEqual(SERVICE_PLAN_PRICES_USD[1][3], 300)
        self.assertEqual(SERVICE_PLAN_PRICES_USD[2][6], 1300)
        self.assertEqual(SERVICE_PLAN_PRICES_USD[3][12], 2800)

    async def test_active_key_check_is_limited_to_unrevoked_unexpired_keys(self):
        class Pool:
            async def fetchval(self, query, user_id):
                self.query = query
                self.user_id = user_id
                return True

        pool = Pool()
        store = AuthStore(pool)

        self.assertTrue(await store.has_active_service_key(17))
        self.assertEqual(pool.user_id, 17)
        self.assertIn("revoked_at IS NULL", pool.query)
        self.assertIn("expires_at IS NULL OR expires_at > now()", pool.query)

    async def test_project_admin_owner_keys_are_permanent_and_reused(self):
        pool = FakeOwnerServiceKeyPool()
        store = AuthStore(pool)
        store.service_key_cipher = Fernet(Fernet.generate_key())

        first = await store.ensure_project_admin_service_keys(7)
        second = await store.ensure_project_admin_service_keys(7)

        self.assertEqual(
            [key["category"] for key in first],
            ["delivery", "wicket", "batsman"],
        )
        self.assertTrue(all(key["expires_at"] is None for key in first))
        self.assertEqual(
            [key["service_key"] for key in first],
            [key["service_key"] for key in second],
        )
        self.assertEqual(pool.insert_count, 3)

    async def test_project_admin_owner_keys_require_encryption_configuration(self):
        store = AuthStore(FakeOwnerServiceKeyPool())

        with self.assertRaisesRegex(RuntimeError, "SERVICE_KEY_ENCRYPTION_KEY"):
            await store.ensure_project_admin_service_keys(7)

    async def test_approval_creates_encrypted_category_specific_keys(self):
        pool = FakeKeyPool()
        store = AuthStore(pool)
        store.service_key_cipher = Fernet(Fernet.generate_key())

        result = await store.review_plan_order(31, 99, approve=True)

        inserts = [
            args for query, args in pool.connection.calls
            if "INSERT INTO app_service_keys" in query
        ]
        self.assertEqual(result["status"], "approved")
        self.assertEqual(len(inserts), 2)
        self.assertEqual([args[2] for args in inserts], ["delivery", "wicket"])
        for args in inserts:
            secret = store.service_key_cipher.decrypt(args[4]).decode()
            self.assertTrue(secret.startswith("sx_"))
            self.assertEqual(args[3], hashlib.sha256(secret.encode()).hexdigest())
            self.assertEqual(args[5], 3)

    async def test_three_key_approval_creates_a_key_for_each_category(self):
        categories = ["delivery", "wicket", "batsman"]
        pool = FakeKeyPool(key_count=3, categories=categories)
        store = AuthStore(pool)
        store.service_key_cipher = Fernet(Fernet.generate_key())

        result = await store.review_plan_order(31, 99, approve=True)

        inserts = [
            args for query, args in pool.connection.calls
            if "INSERT INTO app_service_keys" in query
        ]
        self.assertEqual(result["status"], "approved")
        self.assertEqual([args[2] for args in inserts], categories)

    async def test_plan_order_amount_is_calculated_by_the_server(self):
        content = copy.deepcopy(DEFAULT_LANDING_CONTENT)
        content["prices_usd"]["2"]["6"] = 1475
        pool = FakeOrderInsertPool(content)
        store = AuthStore(pool)

        order = await store.create_plan_order(
            7, 2, 6, ["delivery", "wicket"], "visa", "VISA-6",
            PNG_DATA, "image/png",
        )

        self.assertEqual(order["amount_usd"], 1475)
        self.assertEqual(pool.args[4], 1475)

    async def test_approval_fails_without_a_persistent_encryption_key(self):
        pool = FakeKeyPool()
        store = AuthStore(pool)

        with self.assertRaisesRegex(RuntimeError, "SERVICE_KEY_ENCRYPTION_KEY"):
            await store.review_plan_order(31, 99, approve=True)

        self.assertEqual(pool.connection.calls, [])
