import asyncio
import json
import os
import queue
import threading
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import main
from clickers import _common as clicker_common
from entity_stream import normalize_upstream


class EntityStreamTests(unittest.TestCase):
    def test_normalizes_ball_events_for_local_consumers(self):
        raw = json.dumps({
            "response": {
                "match_id": "42",
                "ball_event": "wicket",
                "code": "w",
                "data": {
                    "over": 7,
                    "ball": 3,
                    "xball": 45,
                    "inn_num": 1,
                    "batsman_out": "Player A",
                },
            },
        })

        update = normalize_upstream(raw)

        self.assertEqual(update["kind"], "event")
        self.assertEqual(update["payload"]["t"], "ev")
        self.assertEqual(update["payload"]["id"], "42")
        self.assertEqual(update["payload"]["xball"], 45)
        self.assertEqual(update["payload"]["batsman_out"], "Player A")

    def test_normalizes_live_match_messages(self):
        raw = json.dumps({
            "timestamp": 1_800_000_000_000,
            "response": {
                "match_id": "42",
                "match_info": {
                    "match_id": "42",
                    "status": 3,
                    "format_str": "T20",
                    "teama": {"team_id": 1, "name": "A"},
                    "teamb": {"team_id": 2, "name": "B"},
                },
                "live": {
                    "live_inning_number": 1,
                    "live_inning": {"batting_team_id": 1, "max_over": 20},
                    "live_score": {"runs": 51, "wickets": 2, "overs": "6.3"},
                    "commentaries": [],
                },
            },
        })

        update = normalize_upstream(raw)

        self.assertEqual(update["kind"], "match")
        self.assertEqual(update["payload"]["t"], "match")
        self.assertEqual(update["payload"]["id"], "42")
        self.assertEqual(update["payload"]["score"]["runs"], 51)

    def test_ignores_invalid_match_keys(self):
        self.assertIsNone(normalize_upstream('{"response":{"match_id":"../bad"}}'))


class LocalFanoutTests(unittest.TestCase):
    def setUp(self):
        self.previous_clients = main._LOCAL_WS_CLIENTS.copy()
        self.previous_paused = main.CLICKERS_PAUSED
        main._LOCAL_WS_CLIENTS.clear()

    def tearDown(self):
        main._LOCAL_WS_CLIENTS.clear()
        main._LOCAL_WS_CLIENTS.update(self.previous_clients)
        main.CLICKERS_PAUSED = self.previous_paused

    def _add_client(self, role):
        client = object()
        state = {
            "role": role,
            "match_key": "",
            "queue": asyncio.Queue(),
            "closed": False,
        }
        main._LOCAL_WS_CLIENTS[client] = state
        return state["queue"]

    def test_match_updates_only_go_to_panel(self):
        panel_queue = self._add_client("panel")
        clicker_queue = self._add_client("clicker")
        update = json.dumps({"t": "match", "id": "42"})

        main._fanout_local(update)

        self.assertEqual(json.loads(panel_queue.get_nowait()), json.loads(update))
        self.assertTrue(clicker_queue.empty())

    def test_clickers_receive_events_and_resets(self):
        clicker_queue = self._add_client("clicker")
        event = json.dumps({"t": "ev", "id": "42"})
        reset = json.dumps({"t": "reset", "from": "42", "to": "43"})

        main._fanout_local(event)
        main._fanout_local(reset)

        self.assertEqual(json.loads(clicker_queue.get_nowait()), json.loads(event))
        self.assertEqual(json.loads(clicker_queue.get_nowait()), json.loads(reset))

    def test_pause_controls_are_sent_only_to_clickers(self):
        panel_queue = self._add_client("panel")
        clicker_queue = self._add_client("clicker")

        main._set_clickers_paused(True)

        self.assertTrue(panel_queue.empty())
        self.assertEqual(
            json.loads(clicker_queue.get_nowait()),
            {"t": "control", "action": "pause"},
        )

    def test_paused_clickers_drop_events_until_resumed(self):
        clicker_queue = self._add_client("clicker")

        main._set_clickers_paused(True)
        clicker_queue.get_nowait()
        main._fanout_local(json.dumps({"t": "ev", "id": "42"}))
        self.assertTrue(clicker_queue.empty())

        main._set_clickers_paused(False)
        self.assertEqual(
            json.loads(clicker_queue.get_nowait()),
            {"t": "control", "action": "resume"},
        )
        event = json.dumps({"t": "ev", "id": "42"})
        main._fanout_local(event)
        self.assertEqual(json.loads(clicker_queue.get_nowait()), json.loads(event))


class ClickerPauseTests(unittest.TestCase):
    def tearDown(self):
        clicker_common.set_clicker_paused(False)

    def test_click_action_waits_until_resumed(self):
        stop_event = threading.Event()
        action_done = threading.Event()
        clicker_common.set_clicker_paused(True)
        worker = threading.Thread(
            target=clicker_common.click_when_resumed,
            args=(stop_event, action_done.set),
        )

        worker.start()
        self.assertFalse(action_done.wait(0.05))
        clicker_common.set_clicker_paused(False)
        self.assertTrue(action_done.wait(1))
        worker.join(timeout=1)
        self.assertFalse(worker.is_alive())


class ClickerPauseApiTests(unittest.IsolatedAsyncioTestCase):
    class FakeRequest:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    async def test_pause_endpoint_changes_state_and_rejects_non_boolean(self):
        previous_paused = main.CLICKERS_PAUSED
        try:
            with patch.object(main, "_require_local_auth"):
                result = await main.api_clicker_pause(
                    self.FakeRequest({"paused": True})
                )
                self.assertEqual(result, {"status": "ok", "paused": True})
                with self.assertRaises(main.HTTPException) as raised:
                    await main.api_clicker_pause(
                        self.FakeRequest({"paused": "true"})
                    )
                self.assertEqual(raised.exception.status_code, 400)
        finally:
            main._set_clickers_paused(previous_paused)


class GuardObservationTests(unittest.IsolatedAsyncioTestCase):
    class FakeRequest:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    async def test_observer_counts_clicks_and_reports_limit_without_blocking(self):
        previous_limit = main.GUARD_MAX_BETS_PER_MATCH
        previous_counts = main.GUARD_OBSERVED_BY_MATCH.copy()
        previous_match_keys = main.CLICKER_MATCH_KEYS.copy()
        main.GUARD_MAX_BETS_PER_MATCH = 1
        main.GUARD_OBSERVED_BY_MATCH.clear()
        main.CLICKER_MATCH_KEYS["delivery"] = "match-42"
        request = self.FakeRequest({
            "type": "delivery",
            "match_key": "match-42",
        })
        try:
            with patch.object(main, "_require_local_auth"):
                first = await main.api_guard_observe(request)
                second = await main.api_guard_observe(request)
        finally:
            main.GUARD_MAX_BETS_PER_MATCH = previous_limit
            main.GUARD_OBSERVED_BY_MATCH.clear()
            main.GUARD_OBSERVED_BY_MATCH.update(previous_counts)
            main.CLICKER_MATCH_KEYS.clear()
            main.CLICKER_MATCH_KEYS.update(previous_match_keys)

        self.assertEqual(first["observed"], True)
        self.assertEqual(first["used"], 1)
        self.assertEqual(first["warning"], "limit_reached")
        self.assertEqual(second["observed"], True)
        self.assertEqual(second["used"], 2)
        self.assertEqual(second["warning"], "limit_exceeded")

    def test_click_observation_only_queues_background_request(self):
        class ExistingWorker:
            @staticmethod
            def is_alive():
                return True

        guard_queue = queue.Queue()
        with patch.dict(os.environ, {
            "CLICKER_GUARD_URL": "http://127.0.0.1:5000/api/guard/observe",
            "CLICKER_MATCH_ID": "match-42",
            "CLICKER_AUTH_TOKEN": "local-test-token",
        }), patch.object(clicker_common, "_GUARD_QUEUE", guard_queue), \
                patch.object(clicker_common, "_GUARD_THREAD", ExistingWorker()), \
                patch.object(clicker_common.urllib.request, "urlopen") as urlopen:
            clicker_common.observe_click("delivery")

        urlopen.assert_not_called()
        url, payload, _headers = guard_queue.get_nowait()
        self.assertEqual(url, "http://127.0.0.1:5000/api/guard/observe")
        self.assertEqual(payload, {"type": "delivery", "match_key": "match-42"})


class DirectEntityPushTests(unittest.IsolatedAsyncioTestCase):
    async def test_login_requires_device_mac_consent_before_contacting_relay(self):
        class FakeRequest:
            async def json(self):
                return {"identifier": "test-user", "password": "test-password"}

        with patch.object(main, "RELAY_HTTP", "http://relay.test"), \
                patch.object(main._http, "post", new_callable=AsyncMock) as relay_post:
            with self.assertRaises(main.HTTPException) as raised:
                await main.api_auth_login(FakeRequest())

        self.assertEqual(raised.exception.status_code, 428)
        relay_post.assert_not_awaited()

    async def test_login_rejects_password_shorter_than_eight_before_contacting_relay(self):
        class FakeRequest:
            async def json(self):
                return {
                    "identifier": "test-user",
                    "password": "pass123",
                    "device_mac_consent": True,
                }

        with patch.object(main, "RELAY_HTTP", "http://relay.test"), \
                patch.object(main._http, "post", new_callable=AsyncMock) as relay_post:
            with self.assertRaises(main.HTTPException) as raised:
                await main.api_auth_login(FakeRequest())

        self.assertEqual(raised.exception.status_code, 400)
        relay_post.assert_not_awaited()

    async def test_login_preserves_device_claim_from_relay_mismatch(self):
        class FakeRequest:
            async def json(self):
                return {
                    "identifier": "test-user",
                    "password": "test-password",
                    "device_mac_consent": True,
                }

        class FakeResponse:
            status_code = 403

            def json(self):
                return {
                    "detail": "This device is not registered.",
                    "device_claim": "dvc-one-time",
                }

        with patch.object(main, "RELAY_HTTP", "http://relay.test"), \
                patch.object(main._http, "post", new_callable=AsyncMock) as relay_post, \
                patch.object(main.uuid, "getnode", return_value=0x001122334455):
            relay_post.return_value = FakeResponse()
            result = await main.api_auth_login(FakeRequest())

        self.assertEqual(result.status_code, 403)
        self.assertEqual(
            json.loads(result.body)["device_claim"],
            "dvc-one-time",
        )

    async def test_login_stores_es_token_and_returns_only_local_token(self):
        class FakeRequest:
            async def json(self):
                return {
                    "identifier": "test-user",
                    "password": "test-password",
                    "device_mac_consent": True,
                }

        class FakeResponse:
            status_code = 200

            def json(self):
                return {
                    "access_token": "session-token",
                    "user": {"username": "test-user"},
                }

        class FakeTokenResponse:
            status_code = 200

            def json(self):
                return {"es_token": "entity-push-token"}

        previous_values = (
            main.AUTH_SESSION_TOKEN, main.AUTH_USER, main.LOCAL_WS_TOKEN,
            main.ES_TOKEN, main._UPSTREAM_SOCKET, main._ENTITY_TOKEN_READY.is_set(),
        )
        main._UPSTREAM_SOCKET = None
        main._ENTITY_TOKEN_READY.clear()
        try:
            with patch.object(main, "RELAY_HTTP", "http://relay.test"), \
                    patch.object(main._http, "post", new_callable=AsyncMock) as relay_post, \
                    patch.object(main._http, "get", new_callable=AsyncMock) as relay_get, \
                    patch.object(main.uuid, "getnode", return_value=0x001122334455):
                relay_post.return_value = FakeResponse()
                relay_get.return_value = FakeTokenResponse()
                result = await main.api_auth_login(FakeRequest())
                relay_post.assert_awaited_once_with(
                    "http://relay.test/api/auth/desktop-login",
                    json={
                        "identifier": "test-user",
                        "password": "test-password",
                        "device_mac": "00:11:22:33:44:55",
                        "device_mac_consent": True,
                    },
                )
                relay_get.assert_awaited_once_with(
                    "http://relay.test/api/auth/entity-push-token",
                    headers={"Authorization": "Bearer session-token"},
                )

            self.assertEqual(result["status"], "ok")
            self.assertTrue(result["local_token"])
            self.assertNotIn("es_token", result)
            self.assertEqual(main.ES_TOKEN, "entity-push-token")
            self.assertTrue(main._ENTITY_TOKEN_READY.is_set())
        finally:
            (main.AUTH_SESSION_TOKEN, main.AUTH_USER, main.LOCAL_WS_TOKEN,
             main.ES_TOKEN, main._UPSTREAM_SOCKET, token_ready) = previous_values
            if token_ready:
                main._ENTITY_TOKEN_READY.set()
            else:
                main._ENTITY_TOKEN_READY.clear()

    async def test_revoked_relay_session_logs_the_local_app_out(self):
        class RevokedResponse:
            status_code = 401
            is_success = False

        previous_values = (
            main.AUTH_SESSION_TOKEN,
            main.AUTH_USER,
            main.LOCAL_WS_TOKEN,
            main.ES_TOKEN,
            main._UPSTREAM_SOCKET,
            main._ES_SESSION_GEN,
            main._ENTITY_TOKEN_READY.is_set(),
        )
        previous_clients = main._LOCAL_WS_CLIENTS.copy()
        main.AUTH_SESSION_TOKEN = "revoked-session"
        main.AUTH_USER = {"username": "member"}
        main.LOCAL_WS_TOKEN = "local-session"
        main.ES_TOKEN = "push-token"
        main._UPSTREAM_SOCKET = None
        main._LOCAL_WS_CLIENTS.clear()
        main._ENTITY_TOKEN_READY.set()
        try:
            with patch.object(main, "RELAY_HTTP", "http://relay.test"), \
                    patch.object(
                        main._http, "get", new_callable=AsyncMock,
                        return_value=RevokedResponse(),
                    ), patch.object(main, "_stop_all_clickers") as stop_clickers:
                result = await main.api_auth_status()

            self.assertFalse(result["authenticated"])
            self.assertIn("another device", result["reason"])
            self.assertIsNone(main.AUTH_SESSION_TOKEN)
            self.assertIsNone(main.LOCAL_WS_TOKEN)
            self.assertIsNone(main.ES_TOKEN)
            self.assertFalse(main._ENTITY_TOKEN_READY.is_set())
            stop_clickers.assert_called_once()
        finally:
            (
                main.AUTH_SESSION_TOKEN,
                main.AUTH_USER,
                main.LOCAL_WS_TOKEN,
                main.ES_TOKEN,
                main._UPSTREAM_SOCKET,
                main._ES_SESSION_GEN,
                token_ready,
            ) = previous_values
            main._LOCAL_WS_CLIENTS.clear()
            main._LOCAL_WS_CLIENTS.update(previous_clients)
            if token_ready:
                main._ENTITY_TOKEN_READY.set()
            else:
                main._ENTITY_TOKEN_READY.clear()

    def test_device_mac_rejects_random_fallback_values(self):
        with patch.object(main.uuid, "getnode", return_value=0x011122334455):
            with self.assertRaises(main.HTTPException) as raised:
                main._device_mac_address()

        self.assertEqual(raised.exception.status_code, 503)

    def test_builds_push_url_without_duplicate_token_parameters(self):
        with patch.object(main, "ENTITY_PUSH_URL", "wss://feed.example/connect?mode=live&token=old"):
            parsed = urlsplit(main._entity_ws_url("test-token"))

        self.assertEqual(parsed.scheme, "wss")
        self.assertEqual(parsed.netloc, "feed.example")
        self.assertEqual(parse_qs(parsed.query), {"mode": ["live"], "token": ["test-token"]})

    def test_scrubs_entity_token_from_connection_errors(self):
        message = main._scrub_entity_error(
            RuntimeError("failed at wss://feed.test/connect?token=secret-token"),
            "secret-token",
        )

        self.assertNotIn("secret-token", message)
        self.assertIn("token=<redacted>", message)

    async def test_push_loop_normalizes_and_fans_out_entity_messages(self):
        event = json.dumps({
            "response": {
                "match_id": "42",
                "ball_event": "ball",
                "data": {"over": 1, "ball": 1, "inn_num": 1},
            },
        })
        sent = []

        class FakeSocket:
            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc_value, _traceback):
                return False

            def __aiter__(self):
                async def messages():
                    yield event
                    raise asyncio.CancelledError

                return messages()

        previous_token = main.ES_TOKEN
        main.ES_TOKEN = "test-token"
        main._ENTITY_TOKEN_READY.set()
        try:
            with patch("main.websockets.connect", return_value=FakeSocket()), \
                    patch("main._fanout_local_obj", side_effect=sent.append):
                with self.assertRaises(asyncio.CancelledError):
                    await main._entity_push_loop()
        finally:
            main.ES_TOKEN = previous_token
            main._ENTITY_TOKEN_READY.clear()

        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["t"], "ev")
        self.assertIsNone(main._UPSTREAM_SOCKET)


if __name__ == "__main__":
    unittest.main()
