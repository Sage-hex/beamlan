"""Automated unit & integration tests for BeamLAN."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from beamlan import qr
from beamlan.network import list_local_ips
from beamlan.server import BeamState, create_server, sanitize_filename, unique_dest_path


class TestQR(unittest.TestCase):
    def test_format_bits_ec_m_mask_0(self):
        # ISO/IEC 18004 Table C.1: EC level M (00), mask 000 -> 0x5412
        self.assertEqual(qr._format_bits(0), 0x5412)

    def test_format_bits_ec_m_mask_1(self):
        # ISO/IEC 18004 Table C.1: EC level M (00), mask 001 -> 0x5125
        self.assertEqual(qr._format_bits(1), 0x5125)

    def test_format_bits_ec_m_mask_2(self):
        # ISO/IEC 18004 Table C.1: EC level M (00), mask 010 -> 0x5E7C
        self.assertEqual(qr._format_bits(2), 0x5E7C)

    def test_svg_generation_and_finder_patterns(self):
        url = "http://172.18.88.137:8080/abc123"
        mat = qr.encode_qr(url)
        size = len(mat)
        self.assertIn(size, (21, 25, 29, 33, 37, 41))
        # Check top-left 7x7 finder corners and center
        self.assertEqual(mat[0][0], 1)
        self.assertEqual(mat[0][6], 1)
        self.assertEqual(mat[6][0], 1)
        self.assertEqual(mat[6][6], 1)
        self.assertEqual(mat[3][3], 1)
        self.assertEqual(mat[1][1], 0)
        # Check SVG output
        svg = qr.qr_to_svg(url)
        self.assertTrue(svg.startswith("<svg"))
        self.assertTrue(svg.endswith("</svg>"))

    def test_payload_too_long(self):
        with self.assertRaises(ValueError):
            qr.encode_qr("x" * 120)


class TestHelpers(unittest.TestCase):
    def test_sanitize_filename(self):
        self.assertEqual(sanitize_filename("../../evil/secret:file?.mp4"), "secret_file_.mp4")
        self.assertEqual(sanitize_filename("CON.txt"), "_CON.txt")
        self.assertEqual(sanitize_filename("my video 1080p.mp4"), "my video 1080p.mp4")

    def test_unique_dest_path(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p1 = d / "clip.mp4"
            p1.write_bytes(b"a")
            self.assertEqual(unique_dest_path(d, "clip.mp4").name, "clip (1).mp4")

    def test_list_local_ips(self):
        ips = list_local_ips()
        self.assertGreaterEqual(len(ips), 1)
        self.assertIn("ip", ips[0])


class TestServerIntegration(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.sample_file = self.root / "sample_video.mp4"
        self.sample_data = b"0123456789ABCDEF" * 4096  # 64 KB
        self.sample_file.write_bytes(self.sample_data)

        self.recv_dir = self.root / "received"
        self.state = BeamState(
            receive_dir=self.recv_dir,
            initial_files=[str(self.sample_file)],
            port=0,
        )
        self.server = create_server(self.state, host="127.0.0.1", preferred_ports=[0])
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.state.shutdown_event.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmpdir.cleanup()

    def _req(self, method: str, path: str, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def test_unauthorized_api_blocked(self):
        status, _, _ = self._req("GET", "/api/state")
        self.assertEqual(status, 401)
        status, _, _ = self._req("GET", "/api/qr.svg")
        self.assertEqual(status, 403)

    def test_guest_token_range_download_and_head(self):
        status, hdrs, _ = self._req("GET", f"/{self.state.token}")
        self.assertEqual(status, 200)
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]
        self.assertIn("beam_tok=", cookie)

        status, _, body = self._req("GET", "/api/state", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        parsed = json.loads(body)
        self.assertEqual(parsed["role"], "guest")
        self.assertEqual(len(parsed["files"]), 1)
        fid = parsed["files"][0]["id"]

        # HEAD check
        status, hdrs, data = self._req("HEAD", f"/api/files/{fid}/download", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("Accept-Ranges"), "bytes")
        self.assertEqual(int(hdrs.get("Content-Length", "0")), len(self.sample_data))
        self.assertEqual(data, b"")

        # Partial Range check (iOS Safari support)
        status, hdrs, data = self._req(
            "GET",
            f"/api/files/{fid}/download",
            headers={"Cookie": cookie, "Range": "bytes=10-25"},
        )
        self.assertEqual(status, 206)
        self.assertEqual(hdrs.get("Content-Range"), f"bytes 10-25/{len(self.sample_data)}")
        self.assertEqual(data, self.sample_data[10:26])

        # Full download
        status, _, data = self._req("GET", f"/api/files/{fid}/download", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertEqual(data, self.sample_data)

    def test_guest_cannot_access_host_actions(self):
        _, hdrs, _ = self._req("GET", f"/{self.state.token}")
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]
        status, _, _ = self._req("POST", "/api/host/rotate", headers={"Cookie": cookie})
        self.assertEqual(status, 403)
        status, _, _ = self._req("POST", "/api/host/shutdown", headers={"Cookie": cookie})
        self.assertEqual(status, 403)

    def test_pin_lock_and_unlock(self):
        self.state.set_pin("4829")
        _, hdrs, _ = self._req("GET", f"/{self.state.token}")
        tok_cookie = hdrs.get("Set-Cookie", "").split(";")[0]

        status, _, body = self._req("GET", "/api/state", headers={"Cookie": tok_cookie})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["role"], "guest_locked")

        # Wrong PIN
        status, _, _ = self._req(
            "POST",
            "/api/auth/pin",
            headers={"Cookie": tok_cookie, "Content-Type": "application/json"},
            body=json.dumps({"pin": "0000"}).encode(),
        )
        self.assertEqual(status, 403)

        # Correct PIN
        status, hdrs, _ = self._req(
            "POST",
            "/api/auth/pin",
            headers={"Cookie": tok_cookie, "Content-Type": "application/json"},
            body=json.dumps({"pin": "4829"}).encode(),
        )
        self.assertEqual(status, 200)
        pin_cookie = hdrs.get("Set-Cookie", "").split(";")[0]

        status, _, body = self._req(
            "GET", "/api/state", headers={"Cookie": f"{tok_cookie}; {pin_cookie}"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["role"], "guest")

    def test_streaming_multipart_upload(self):
        _, hdrs, _ = self._req("GET", f"/{self.state.token}")
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]

        payload_bytes = b"iPhone video bytes " * 5000
        boundary = "----BeamLANTestBoundary"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="../phone clip.mp4"\r\n'
            f"Content-Type: video/mp4\r\n\r\n"
        ).encode("utf-8") + payload_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

        status, _, resp = self._req(
            "POST",
            "/api/upload",
            headers={
                "Cookie": cookie,
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(body)),
            },
            body=body,
        )
        self.assertEqual(status, 201)
        result = json.loads(resp)
        self.assertTrue(result["ok"])
        saved_name = result["files"][0]["name"]
        self.assertEqual(saved_name, "phone clip.mp4")
        saved_path = self.recv_dir / saved_name
        self.assertTrue(saved_path.is_file())
        self.assertEqual(saved_path.read_bytes(), payload_bytes)

    def test_host_token_rotation_invalidates_old_guest(self):
        old_token = self.state.token
        _, hdrs, _ = self._req("GET", f"/host?key={self.state.host_key}")
        host_cookie = hdrs.get("Set-Cookie", "").split(";")[0]

        status, _, body = self._req("POST", "/api/host/rotate", headers={"Cookie": host_cookie})
        self.assertEqual(status, 200)
        new_token = json.loads(body)["token"]
        self.assertNotEqual(old_token, new_token)

        status, _, _ = self._req("GET", f"/{old_token}")
        self.assertEqual(status, 404)
        status, _, _ = self._req("GET", f"/{new_token}")
        self.assertEqual(status, 200)

        # QR SVG works for host
        status, hdrs, svg = self._req("GET", "/api/qr.svg", headers={"Cookie": host_cookie})
        self.assertEqual(status, 200)
        self.assertIn("image/svg+xml", hdrs.get("Content-Type", ""))
        self.assertIn(b"<svg", svg)

    def test_create_server_falls_back_when_port_in_use(self):
        state2 = BeamState(receive_dir=self.recv_dir)
        srv2 = create_server(state2, host="127.0.0.1", preferred_ports=[self.port, 0])
        try:
            self.assertNotEqual(srv2.server_address[1], self.port)
        finally:
            srv2.server_close()


if __name__ == "__main__":
    unittest.main()
