#!/usr/bin/env python3
"""
test_bridge.py - Comprehensive Unit and Integration Tests for Cloud Stream Bridge
"""

import unittest
import threading
import time
import json
import urllib.request
import urllib.error
import os
import shutil
import tempfile
from cloud_stream_bridge import (
    sanitize_filename,
    get_filename_from_url,
    is_hls_url,
    validate_rclone_remote,
    CloudStreamer,
    ThreadingHTTPServer,
    BridgeHTTPHandler
)

class TestCloudStreamBridge(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="bridge_test_")
        self.orig_config_dir = os.environ.get("BRIDGE_CONFIG_DIR")
        os.environ["BRIDGE_CONFIG_DIR"] = self.test_dir

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)
        if self.orig_config_dir is not None:
            os.environ["BRIDGE_CONFIG_DIR"] = self.orig_config_dir
        else:
            os.environ.pop("BRIDGE_CONFIG_DIR", None)

    def test_sanitize_filename(self):
        self.assertEqual(sanitize_filename("valid_name.mp4"), "valid_name.mp4")
        self.assertEqual(sanitize_filename("bad/name:with?chars.bin"), "name_with_chars.bin")
        self.assertEqual(sanitize_filename("../../etc/passwd"), "passwd")
        self.assertEqual(sanitize_filename(".hidden"), "hidden")
        self.assertEqual(sanitize_filename(""), "download.bin")

    def test_ssrf_validation(self):
        from cloud_stream_bridge import is_private_or_loopback_url
        self.assertTrue(is_private_or_loopback_url("http://127.0.0.1:8080/test"))
        self.assertTrue(is_private_or_loopback_url("http://localhost/test"))
        self.assertTrue(is_private_or_loopback_url("http://169.254.169.254/latest/meta-data/"))
        self.assertTrue(is_private_or_loopback_url("http://10.0.0.1/internal.mp4"))
        self.assertTrue(is_private_or_loopback_url("http://192.168.1.1/stream.m3u8"))
        self.assertTrue(is_private_or_loopback_url("http://metadata.google.internal/computeMetadata/v1/"))
        # IPv4-mapped IPv6 addresses
        self.assertTrue(is_private_or_loopback_url("http://[::ffff:127.0.0.1]/test"))
        self.assertTrue(is_private_or_loopback_url("http://[::ffff:169.254.169.254]/latest/meta-data/"))
        self.assertTrue(is_private_or_loopback_url("http://[::ffff:10.0.0.1]/secret"))
        # Trailing dots
        self.assertTrue(is_private_or_loopback_url("http://127.0.0.1./test"))
        self.assertTrue(is_private_or_loopback_url("http://localhost./test"))
        # Percent-encoded hostnames
        self.assertTrue(is_private_or_loopback_url("http://%31%32%37.0.0.1/test"))
        self.assertTrue(is_private_or_loopback_url("http://%6c%6f%63%61%6c%68%6f%73%74/test"))
        # Unspecified IP addresses
        self.assertTrue(is_private_or_loopback_url("http://0.0.0.0/test"))
        self.assertTrue(is_private_or_loopback_url("http://[::]/test"))
        # DNS failure fails closed
        from unittest.mock import patch
        import socket
        with patch("socket.getaddrinfo", side_effect=socket.gaierror("DNS failure")):
            self.assertTrue(is_private_or_loopback_url("http://failing-dns.org/test"))

    def test_validate_url(self):
        from cloud_stream_bridge import validate_url, get_or_create_auth_token
        self.assertTrue(validate_url("https://example.com/video.mp4"))
        self.assertTrue(validate_url("http://example.com/file.zip?token=123"))
        self.assertFalse(validate_url("-o /etc/passwd"))
        self.assertFalse(validate_url("ftp://example.com/file.bin"))
        self.assertFalse(validate_url(""))
        self.assertFalse(validate_url(None))
        # Custom token test
        self.assertEqual(get_or_create_auth_token("custom_token_123"), "custom_token_123")

    def test_get_filename_from_url(self):
        self.assertEqual(get_filename_from_url("https://example.com/video.mp4?token=123"), "video.mp4")
        self.assertEqual(get_filename_from_url("https://example.com/path/archive.tar.gz"), "archive.tar.gz")
        res_extless = get_filename_from_url("https://example.com/no-extension/")
        self.assertTrue(res_extless.startswith("media_"))
        self.assertTrue(res_extless.endswith(".mp4"))

    def test_is_hls_url(self):
        self.assertTrue(is_hls_url("https://example.com/live/playlist.m3u8"))
        self.assertTrue(is_hls_url("https://example.com/live/playlist.m3u8?token=xyz123&expires=9999"))
        self.assertTrue(is_hls_url("https://example.com/stream.M3U8?param=1"))
        self.assertFalse(is_hls_url("https://example.com/video.mp4?query=playlist.m3u8"))
        self.assertFalse(is_hls_url("https://example.com/file.zip"))

    def test_validate_rclone_remote(self):
        self.assertTrue(validate_rclone_remote("pcloud:Downloads"))
        self.assertTrue(validate_rclone_remote("dropbox:"))
        self.assertTrue(validate_rclone_remote("my-remote_1:path/to/folder"))
        # Local paths and Windows drive prefixes must be rejected
        self.assertFalse(validate_rclone_remote("local:path"))
        self.assertFalse(validate_rclone_remote("file:path"))
        self.assertFalse(validate_rclone_remote("C:path"))
        self.assertFalse(validate_rclone_remote("D:/folder"))
        self.assertFalse(validate_rclone_remote("/etc/passwd"))
        self.assertFalse(validate_rclone_remote("../relative/path"))
        self.assertFalse(validate_rclone_remote("local_folder"))
        self.assertFalse(validate_rclone_remote(""))

    def test_stream_via_pipe(self):
        dest_remote = self.test_dir
        dest_file = "robots.txt"
        success = CloudStreamer.stream_via_pipe(
            url="https://httpbin.org/robots.txt",
            remote_target=dest_remote,
            filename=dest_file
        )
        self.assertTrue(success)
        out_path = os.path.join(dest_remote, dest_file)
        self.assertTrue(os.path.exists(out_path))
        with open(out_path, "r") as f:
            content = f.read()
            self.assertIn("Disallow", content)

    def test_stream_via_python_pipe(self):
        dest_remote = self.test_dir
        dest_file = "robots_py.txt"
        success = CloudStreamer.stream_via_python_pipe(
            url="https://httpbin.org/robots.txt",
            remote_target=dest_remote,
            filename=dest_file
        )
        self.assertTrue(success)
        out_path = os.path.join(dest_remote, dest_file)
        self.assertTrue(os.path.exists(out_path))
        with open(out_path, "r") as f:
            content = f.read()
            self.assertIn("Disallow", content)
        # SSRF blocked target
        blocked = CloudStreamer.stream_via_python_pipe(
            url="http://127.0.0.1:8080/secret",
            remote_target=dest_remote,
            filename="blocked.txt"
        )
        self.assertFalse(blocked)

    def test_ffmpeg_streaming_mp4_with_stderr_drain(self):
        dest_file = os.path.join(self.test_dir, "synthetic.mp4")
        import subprocess
        # Generate video with verbose logs to ensure stderr draining works without deadlock
        ffmpeg_cmd = [
            "ffmpeg", "-y", "-v", "warning",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=10",
            "-c:v", "libx264", "-f", "mp4",
            "-movflags", "frag_keyframe+empty_moov", "-"
        ]
        rclone_cmd = ["rclone", "rcat", dest_file]
        p1 = subprocess.Popen(ffmpeg_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        t_drain, err_lines = CloudStreamer._drain_stderr(p1)

        p2 = subprocess.Popen(rclone_cmd, stdin=p1.stdout)
        if p1.stdout:
            p1.stdout.close()

        p2.communicate()
        t_drain.join(timeout=5)
        p1.wait()

        self.assertEqual(p1.returncode, 0)
        self.assertEqual(p2.returncode, 0)
        self.assertTrue(os.path.exists(dest_file))
        self.assertGreater(os.path.getsize(dest_file), 1000)

    def test_http_daemon_auth_and_security(self):
        port = 8992
        test_token = "secret_token_1234567890abcdef"
        BridgeHTTPHandler.default_remote = "pcloud:Downloads"
        BridgeHTTPHandler.auth_token = test_token
        BridgeHTTPHandler.allow_local_filesystem = False

        server = ThreadingHTTPServer(("127.0.0.1", port), BridgeHTTPHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        time.sleep(0.5)

        base_url = f"http://127.0.0.1:{port}"

        try:
            # 1. Unauthenticated health check should succeed
            req = urllib.request.Request(f"{base_url}/health")
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data["auth_required"])

            # 2. Unauthenticated POST /stream must return 401
            payload = json.dumps({"url": "https://example.com/test.mp4"}).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/stream",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            # 3. Request with wrong token must return 401
            req = urllib.request.Request(
                f"{base_url}/stream",
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "X-Auth-Token": "wrong_token"
                },
                method="POST"
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            # 4. Request with local filesystem remote must be rejected (400)
            bad_remote_payload = json.dumps({
                "url": "https://example.com/test.mp4",
                "remote": "/etc/malicious/path"
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/stream",
                data=bad_remote_payload,
                headers={
                    "Content-Type": "application/json",
                    "X-Auth-Token": test_token
                },
                method="POST"
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)

            # 5. Non-JSON Content-Type must be rejected (415)
            req = urllib.request.Request(
                f"{base_url}/stream",
                data=payload,
                headers={
                    "Content-Type": "text/plain",
                    "X-Auth-Token": test_token
                },
                method="POST"
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 415)

            # 6. Valid authenticated request with valid remote should be accepted (202)
            valid_payload = json.dumps({
                "url": "https://example.com/test.mp4?token=valid",
                "remote": "pcloud:Downloads",
                "filename": "my_video.mp4"
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/stream",
                data=valid_payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {test_token}"
                },
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 202)
                res_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(res_data["status"], "streaming_started")
                self.assertEqual(res_data["filename"], "my_video.mp4")

            # 7. Untrusted api_host in /remote-upload must be rejected (400)
            ssrf_payload = json.dumps({
                "provider": "pcloud",
                "url": "https://example.com/file.bin",
                "token": "valid_token",
                "api_host": "attacker-controlled-host.com"
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/remote-upload",
                data=ssrf_payload,
                headers={
                    "Content-Type": "application/json",
                    "X-Auth-Token": test_token
                },
                method="POST"
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)

            # 8. Missing token without environment fallback must return 400
            saved_tokens = {}
            for k in ["PCLOUD_AUTH_TOKEN", "PCLOUD_TOKEN", "PCLOUD_ACCESS_TOKEN", "DROPBOX_AUTH_TOKEN", "DROPBOX_TOKEN", "DROPBOX_ACCESS_TOKEN"]:
                if k in os.environ:
                    saved_tokens[k] = os.environ.pop(k)

            try:
                missing_tok_payload = json.dumps({
                    "provider": "pcloud",
                    "url": "https://example.com/file.bin"
                }).encode("utf-8")
                req = urllib.request.Request(
                    f"{base_url}/remote-upload",
                    data=missing_tok_payload,
                    headers={
                        "Content-Type": "application/json",
                        "X-Auth-Token": test_token
                    },
                    method="POST"
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 400)
            finally:
                os.environ.update(saved_tokens)

            # 9. SSRF target (e.g. metadata service or loopback) in /stream must be rejected (400)
            ssrf_stream_payload = json.dumps({
                "url": "http://169.254.169.254/latest/meta-data/",
                "remote": "pcloud:Downloads"
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/stream",
                data=ssrf_stream_payload,
                headers={
                    "Content-Type": "application/json",
                    "X-Auth-Token": test_token
                },
                method="POST"
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)

            # 10. /hls-proxy endpoint validation (auth + SSRF protection)
            # Unauthenticated proxy request returns 401
            req_no_auth = urllib.request.Request(f"{base_url}/hls-proxy/robots.txt?url=https%3A%2F%2Fhttpbin.org%2Frobots.txt")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_no_auth, timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            # Authenticated proxy request targeting private IP returns 403
            req_ssrf = urllib.request.Request(f"{base_url}/hls-proxy/secret.ts?token={test_token}&url=http%3A%2F%2F127.0.0.1%3A8080%2Fsecret")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_ssrf, timeout=5)
            self.assertEqual(ctx.exception.code, 403)

        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
