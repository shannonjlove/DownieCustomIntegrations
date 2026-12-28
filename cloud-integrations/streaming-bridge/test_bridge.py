#!/usr/bin/env python3
"""
test_bridge.py - Unit and Integration Tests for Cloud Stream Bridge
"""

import unittest
import threading
import time
import json
import urllib.request
import os
import shutil
import tempfile
from cloud_stream_bridge import (
    sanitize_filename,
    get_filename_from_url,
    CloudStreamer,
    run_daemon,
    HTTPServer,
    BridgeHTTPHandler
)

class TestCloudStreamBridge(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="bridge_test_")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_sanitize_filename(self):
        self.assertEqual(sanitize_filename("valid_name.mp4"), "valid_name.mp4")
        self.assertEqual(sanitize_filename("bad/name:with?chars.bin"), "bad_name_with_chars.bin")
        self.assertEqual(sanitize_filename(""), "download.bin")

    def test_get_filename_from_url(self):
        self.assertEqual(get_filename_from_url("https://example.com/video.mp4?token=123"), "video.mp4")
        self.assertEqual(get_filename_from_url("https://example.com/path/archive.tar.gz"), "archive.tar.gz")
        self.assertEqual(get_filename_from_url("https://example.com/no-extension/"), "download.bin")

    def test_stream_via_pipe(self):
        # Test piping a sample URL directly into rclone rcat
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

    def test_ffmpeg_streaming_mp4(self):
        # Test that ffmpeg can stream fragmented MP4 directly to rclone rcat
        dest_file = os.path.join(self.test_dir, "synthetic.mp4")
        import subprocess
        ffmpeg_cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=10",
            "-c:v", "libx264", "-f", "mp4",
            "-movflags", "frag_keyframe+empty_moov", "-"
        ]
        rclone_cmd = ["rclone", "rcat", dest_file]
        p1 = subprocess.Popen(ffmpeg_cmd, stdout=subprocess.PIPE)
        p2 = subprocess.Popen(rclone_cmd, stdin=p1.stdout)
        if p1.stdout:
            p1.stdout.close()
        p2.communicate()
        p1.wait()
        self.assertEqual(p1.returncode, 0)
        self.assertEqual(p2.returncode, 0)
        self.assertTrue(os.path.exists(dest_file))
        self.assertGreater(os.path.getsize(dest_file), 1000)

    def test_http_daemon_health(self):
        # Start daemon on high port in a daemon thread
        port = 8991
        BridgeHTTPHandler.default_remote = self.test_dir
        server = HTTPServer(("127.0.0.1", port), BridgeHTTPHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        time.sleep(0.5)

        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/health")
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["status"], "online")
                self.assertTrue(data["rclone_available"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
