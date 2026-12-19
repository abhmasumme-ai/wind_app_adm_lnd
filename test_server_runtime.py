import unittest
from types import SimpleNamespace
from unittest.mock import patch

import server as relay_server


class WindowsProactorResetTests(unittest.TestCase):
    def test_only_ignores_peer_reset_from_proactor_connection_cleanup(self):
        def connection_lost_callback():
            pass

        connection_lost_callback.__name__ = "_call_connection_lost"
        connection_lost_callback.__module__ = "asyncio.proactor_events"
        handle = SimpleNamespace(_callback=connection_lost_callback)
        reset = OSError(None, "peer reset", None, 10054)

        with patch.object(relay_server.os, "name", "nt"):
            self.assertTrue(relay_server._is_windows_proactor_peer_reset({
                "exception": reset,
                "handle": handle,
            }))
            self.assertFalse(relay_server._is_windows_proactor_peer_reset({
                "exception": ConnectionResetError("other reset"),
                "handle": handle,
            }))

            other_callback = SimpleNamespace(
                __name__="_call_connection_lost",
                __module__="some_other_module",
            )
            self.assertFalse(relay_server._is_windows_proactor_peer_reset({
                "exception": reset,
                "handle": SimpleNamespace(_callback=other_callback),
            }))

        with patch.object(relay_server.os, "name", "posix"):
            self.assertFalse(relay_server._is_windows_proactor_peer_reset({
                "exception": reset,
                "handle": handle,
            }))


if __name__ == "__main__":
    unittest.main()
