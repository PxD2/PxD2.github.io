# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2
"""squawk.handheld: nothing of the flashing computer goes on the device; firmware is hash-checked."""
from __future__ import annotations

import io
import threading
import unittest
import zipfile
from http.server import ThreadingHTTPServer
from unittest import mock

from squawk import handheld as H
from squawk.hub import Hub, make_handler


class HandheldTests(unittest.TestCase):
    def test_setup_is_the_owners_own_wifi(self):
        s = H.setup_steps("192.168.50.7")
        self.assertIn("http://192.168.50.7:8650/xiaozhi/ota/", s)
        self.assertIn("YOUR Wi-Fi", s)
        self.assertNotIn("netsh", s)
        self.assertNotIn("put_wifi", dir(H))          # no code path copies this computer's Wi-Fi

    def test_wrong_firmware_is_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("merged-binary.bin", b"not the release")
        with mock.patch("pathlib.Path.read_bytes", return_value=buf.getvalue()):
            with self.assertRaises(SystemExit):
                H.firmware_bytes("fake.zip")

    def test_hub_check_sees_the_ota_endpoint(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Hub({"nodes": []})))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            ok, url = H.hub_reachable("127.0.0.1", srv.server_address[1])
            self.assertTrue(ok)
            self.assertTrue(url.startswith("ws://127.0.0.1:"))
        finally:
            srv.shutdown(); srv.server_close()
        self.assertFalse(H.hub_reachable("127.0.0.1", 9, timeout=0.5)[0])


if __name__ == "__main__":
    unittest.main()
