#!/usr/bin/env python3
"""
cloud_stream_bridge.py - Direct-to-Cloud Streaming & Remote Upload Daemon / CLI

Enables download managers (Downie, JDownloader) and command-line scripts to stream
remote media and file downloads directly to cloud storage (pCloud, Koofr, Dropbox,
Mega, WebDAV, S3, etc.) WITHOUT saving to or exhausting local machine storage.

Capabilities:
  1. Option B: Server-Side Remote Upload APIs (pCloud /downloadfile, Dropbox /save_url)
     - Cloud provider servers fetch the URL directly; 0 bytes pass through local host.
  2. Option D: In-Memory Streaming Pipeline (rclone copyurl or curl | rclone rcat)
     - Data is piped through system memory directly to cloud storage. 0 disk writes.
  3. Option D (HLS/DASH): Fragmented MP4 Streaming via ffmpeg
     - ffmpeg stitches HLS/DASH streams into fragmented MP4 (-movflags frag_keyframe+empty_moov)
       and streams directly to 'rclone rcat' via stdout pipe without disk seeks.
  4. HTTP Daemon Service:
     - Runs on 127.0.0.1:8765 to receive download offload requests from Downie .dci
       scripts, JDownloader Event Scripter, browser extensions, or curl.
"""

import sys
import os
import re
import json
import time
import argparse
import logging
import subprocess
import threading
import urllib.request
import urllib.error
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("CloudStreamBridge")

# ==============================================================================
# Helper Utilities
# ==============================================================================

def sanitize_filename(name: str) -> str:
    """Sanitize string for safe filenames."""
    if not name:
        return "download.bin"
    # Replace unsafe filesystem characters
    cleaned = re.sub(r'[/\\:*?"<>|]', '_', name).strip()
    return cleaned if cleaned else "download.bin"


def get_filename_from_url(url: str, default: str = "download.bin") -> str:
    """Extract filename from URL path."""
    parsed = urllib.parse.urlparse(url)
    basename = os.path.basename(parsed.path)
    if basename and "." in basename:
        return sanitize_filename(basename)
    return default


def check_tool_installed(name: str) -> bool:
    """Check if a CLI binary is available in PATH."""
    return subprocess.call(f"command -v {name} >/dev/null 2>&1", shell=True) == 0


# ==============================================================================
# Option B: Cloud Provider Remote Upload APIs (Server-Side Fetch)
# ==============================================================================

class CloudRemoteUploader:
    """Handles direct cloud server-to-server file downloads."""

    @staticmethod
    def upload_pcloud(url: str, access_token: str, folder_path: str = "/Downloads",
                      target_filename: str = None, api_host: str = "api.pcloud.com") -> dict:
        """
        Calls pCloud /downloadfile API.
        pCloud servers fetch the file directly into the user's pCloud account.
        """
        query_params = {
            "access_token": access_token,
            "url": url,
            "path": folder_path,
        }
        if target_filename:
            query_params["target"] = target_filename

        endpoint = f"https://{api_host}/downloadfile?{urllib.parse.urlencode(query_params)}"
        logger.info(f"Triggering pCloud remote upload: {url} -> {folder_path}")

        req = urllib.request.Request(endpoint, headers={"User-Agent": "CloudStreamBridge/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            logger.info(f"pCloud response: {data}")
            return data

    @staticmethod
    def upload_dropbox(url: str, access_token: str, dest_path: str) -> dict:
        """
        Calls Dropbox /2/files/save_url API.
        Dropbox servers fetch the file directly into the user's Dropbox account.
        """
        endpoint = "https://api.dropboxapi.com/2/files/save_url"
        payload = json.dumps({"path": dest_path, "url": url}).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "User-Agent": "CloudStreamBridge/1.0"
        }
        logger.info(f"Triggering Dropbox save_url: {url} -> {dest_path}")

        req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            logger.info(f"Dropbox save_url response: {data}")
            return data

    @staticmethod
    def poll_dropbox_job(async_job_id: str, access_token: str, max_wait_sec: int = 300) -> dict:
        """Polls Dropbox /2/files/save_url/check_job_status until complete or failed."""
        endpoint = "https://api.dropboxapi.com/2/files/save_url/check_job_status"
        payload = json.dumps({"async_job_id": async_job_id}).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json"
        }
        start = time.time()
        while time.time() - start < max_wait_sec:
            req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                tag = data.get(".tag")
                logger.info(f"Dropbox job status: {tag}")
                if tag in ("complete", "failed"):
                    return data
            time.sleep(3)
        return {".tag": "timeout", "error": "Polling timed out"}


# ==============================================================================
# Option D: In-Memory Streaming Pipeline (0 Disk Usage)
# ==============================================================================

class CloudStreamer:
    """Streams data from remote URLs or media streams directly to rclone remotes."""

    @staticmethod
    def stream_via_copyurl(url: str, remote_target: str, filename: str = None) -> bool:
        """
        Uses 'rclone copyurl' to stream directly from URL to cloud remote.
        Data flows through memory buffer without temporary files on disk.
        """
        if not check_tool_installed("rclone"):
            raise RuntimeError("rclone is not installed or not in PATH.")

        if filename:
            destination = f"{remote_target.rstrip('/')}/{filename}"
            cmd = ["rclone", "copyurl", url, destination, "--header-filename"]
        else:
            cmd = ["rclone", "copyurl", url, remote_target, "--auto-filename", "--header-filename"]

        logger.info(f"Streaming via rclone copyurl: {' '.join(cmd)}")
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            logger.error(f"rclone copyurl failed: {res.stderr}")
            return False
        logger.info(f"Streaming completed successfully to {remote_target}")
        return True

    @staticmethod
    def stream_via_pipe(url: str, remote_target: str, filename: str,
                        user_agent: str = None, cookies: str = None,
                        headers: dict = None) -> bool:
        """
        Pipes 'curl -sL' directly into 'rclone rcat <remote>:<path>/<filename>'.
        Streams sequential data with zero bytes written to local disk.
        """
        if not check_tool_installed("curl") or not check_tool_installed("rclone"):
            raise RuntimeError("curl and rclone must be installed.")

        dest_file = f"{remote_target.rstrip('/')}/{filename}"
        curl_cmd = ["curl", "-sL", "--fail", url]
        if user_agent:
            curl_cmd.extend(["-A", user_agent])
        if cookies:
            curl_cmd.extend(["-b", cookies])
        if headers:
            for k, v in headers.items():
                curl_cmd.extend(["-H", f"{k}: {v}"])

        rclone_cmd = ["rclone", "rcat", dest_file]

        logger.info(f"Piping curl directly to rclone rcat -> {dest_file}")
        curl_proc = subprocess.Popen(curl_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        rclone_proc = subprocess.Popen(rclone_cmd, stdin=curl_proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if curl_proc.stdout:
            curl_proc.stdout.close() # Allow curl_proc to receive SIGPIPE if rclone_proc exits

        rclone_out, rclone_err = rclone_proc.communicate()
        curl_out, curl_err = curl_proc.communicate()

        if curl_proc.returncode != 0:
            logger.error(f"curl failed with code {curl_proc.returncode}: {curl_err.decode('utf-8', errors='replace')}")
            return False

        if rclone_proc.returncode != 0:
            logger.error(f"rclone rcat failed with code {rclone_proc.returncode}: {rclone_err}")
            return False

        logger.info(f"Successfully piped stream to {dest_file}")
        return True

    @staticmethod
    def stream_hls_via_ffmpeg(m3u8_url: str, remote_target: str, filename: str) -> bool:
        """
        Stitches HLS/DASH streams into fragmented MP4 using ffmpeg stdout pipe
        and writes directly to cloud remote via 'rclone rcat'.
        Crucial: uses '-movflags frag_keyframe+empty_moov' to allow writing
        MP4 to non-seekable stdout without temporary local disk cache!
        """
        if not check_tool_installed("ffmpeg") or not check_tool_installed("rclone"):
            raise RuntimeError("ffmpeg and rclone must be installed.")

        dest_file = f"{remote_target.rstrip('/')}/{filename}"
        ffmpeg_cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", m3u8_url,
            "-c", "copy",
            "-f", "mp4",
            "-movflags", "frag_keyframe+empty_moov",
            "-"
        ]
        rclone_cmd = ["rclone", "rcat", dest_file]

        logger.info(f"Streaming HLS via ffmpeg to rclone rcat -> {dest_file}")
        ffmpeg_proc = subprocess.Popen(ffmpeg_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        rclone_proc = subprocess.Popen(rclone_cmd, stdin=ffmpeg_proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        ffmpeg_proc.stdout.close()

        rclone_out, rclone_err = rclone_proc.communicate()
        ffmpeg_proc.wait()

        if ffmpeg_proc.returncode != 0:
            ffmpeg_err = ffmpeg_proc.stderr.read().decode('utf-8', errors='replace')
            logger.error(f"ffmpeg failed with code {ffmpeg_proc.returncode}: {ffmpeg_err}")
            return False

        if rclone_proc.returncode != 0:
            logger.error(f"rclone rcat failed with code {rclone_proc.returncode}: {rclone_err}")
            return False

        logger.info(f"Successfully streamed HLS to {dest_file}")
        return True


# ==============================================================================
# HTTP Daemon Server for Downie & JDownloader Integrations
# ==============================================================================

class BridgeHTTPHandler(BaseHTTPRequestHandler):
    default_remote = "pcloud:Downloads"

    def _send_json(self, status: int, data: dict):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode("utf-8"))

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/health", "/status"):
            self._send_json(200, {
                "status": "online",
                "default_remote": self.default_remote,
                "rclone_available": check_tool_installed("rclone"),
                "ffmpeg_available": check_tool_installed("ffmpeg"),
                "curl_available": check_tool_installed("curl")
            })
        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)

        try:
            req_data = json.loads(body.decode("utf-8")) if body else {}
        except json.JSONDecodeError:
            self._send_json(400, {"error": "Invalid JSON body"})
            return

        if parsed.path == "/stream":
            url = req_data.get("url")
            if not url:
                self._send_json(400, {"error": "Missing 'url' parameter"})
                return

            remote = req_data.get("remote", self.default_remote)
            filename = req_data.get("filename") or get_filename_from_url(url)
            is_hls = req_data.get("hls", False) or url.endswith(".m3u8")

            # Asynchronous background execution so HTTP call returns immediately
            def run_stream():
                try:
                    if is_hls:
                        if not filename.endswith(".mp4"):
                            target_file = filename + ".mp4"
                        else:
                            target_file = filename
                        CloudStreamer.stream_hls_via_ffmpeg(url, remote, target_file)
                    else:
                        CloudStreamer.stream_via_copyurl(url, remote, filename)
                except Exception as e:
                    logger.error(f"Stream error: {e}", exc_info=True)

            threading.Thread(target=run_stream, daemon=True).start()
            self._send_json(202, {
                "status": "streaming_started",
                "url": url,
                "remote": remote,
                "filename": filename,
                "is_hls": is_hls
            })

        elif parsed.path == "/remote-upload":
            provider = req_data.get("provider", "pcloud").lower()
            url = req_data.get("url")
            token = req_data.get("token")

            if not url or not token:
                self._send_json(400, {"error": "Missing 'url' or 'token' parameter"})
                return

            try:
                if provider == "pcloud":
                    folder = req_data.get("folder", "/Downloads")
                    name = req_data.get("filename")
                    api_host = req_data.get("api_host", "api.pcloud.com")
                    res = CloudRemoteUploader.upload_pcloud(url, token, folder, name, api_host)
                    self._send_json(200, res)
                elif provider == "dropbox":
                    dest = req_data.get("path") or ("/Downloads/" + (req_data.get("filename") or get_filename_from_url(url)))
                    res = CloudRemoteUploader.upload_dropbox(url, token, dest)
                    self._send_json(200, res)
                else:
                    self._send_json(400, {"error": f"Unsupported provider: {provider}"})
            except Exception as e:
                logger.error(f"Remote upload failed: {e}")
                self._send_json(500, {"error": str(e)})
        else:
            self._send_json(404, {"error": "Unknown endpoint"})


def run_daemon(port: int = 8765, remote: str = "pcloud:Downloads"):
    """Starts the local HTTP bridge server."""
    BridgeHTTPHandler.default_remote = remote
    server_address = ("127.0.0.1", port)
    httpd = HTTPServer(server_address, BridgeHTTPHandler)
    logger.info(f"Cloud Stream Bridge daemon listening on http://127.0.0.1:{port}")
    logger.info(f"Default remote destination: {remote}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down daemon...")
        httpd.server_close()


# ==============================================================================
# CLI Entrypoint
# ==============================================================================

def main():
    parser = argparse.ArgumentParser(description="Cloud Stream Bridge - Direct-to-Cloud Download Tool")
    subparsers = parser.add_subparsers(dest="command", help="Command to execute")

    # Command: daemon
    daemon_parser = subparsers.add_parser("daemon", help="Run local HTTP bridge daemon")
    daemon_parser.add_argument("--port", type=int, default=8765, help="Port to listen on (default: 8765)")
    daemon_parser.add_argument("--remote", default="pcloud:Downloads", help="Default rclone remote destination")

    # Command: stream
    stream_parser = subparsers.add_parser("stream", help="Stream URL directly to cloud remote without disk cache")
    stream_parser.add_argument("--url", required=True, help="Direct download URL or m3u8 playlist")
    stream_parser.add_argument("--remote", default="pcloud:Downloads", help="Target rclone remote (e.g. pcloud:Downloads)")
    stream_parser.add_argument("--filename", help="Target filename (optional)")
    stream_parser.add_argument("--hls", action="store_true", help="Force HLS/DASH streaming mode via ffmpeg")
    stream_parser.add_argument("--pipe", action="store_true", help="Use curl | rclone rcat pipeline instead of copyurl")

    # Command: remote-upload
    remote_parser = subparsers.add_parser("remote-upload", help="Trigger server-side cloud remote upload (Option B)")
    remote_parser.add_argument("--provider", choices=["pcloud", "dropbox"], required=True, help="Cloud provider")
    remote_parser.add_argument("--url", required=True, help="URL for the cloud provider to fetch")
    remote_parser.add_argument("--token", required=True, help="OAuth access token for provider API")
    remote_parser.add_argument("--folder", default="/Downloads", help="Target cloud folder")
    remote_parser.add_argument("--filename", help="Target filename (optional)")
    remote_parser.add_argument("--api-host", default="api.pcloud.com", help="pCloud API host (api.pcloud.com or eapi.pcloud.com)")

    args = parser.parse_args()

    if args.command == "daemon":
        run_daemon(port=args.port, remote=args.remote)
    elif args.command == "stream":
        fname = args.filename or get_filename_from_url(args.url)
        if args.hls or args.url.endswith(".m3u8"):
            if not fname.endswith(".mp4"):
                fname += ".mp4"
            success = CloudStreamer.stream_hls_via_ffmpeg(args.url, args.remote, fname)
        elif args.pipe:
            success = CloudStreamer.stream_via_pipe(args.url, args.remote, fname)
        else:
            success = CloudStreamer.stream_via_copyurl(args.url, args.remote, fname)
        sys.exit(0 if success else 1)
    elif args.command == "remote-upload":
        if args.provider == "pcloud":
            res = CloudRemoteUploader.upload_pcloud(args.url, args.token, args.folder, args.filename, args.api_host)
            print(json.dumps(res, indent=2))
            sys.exit(0 if res.get("result") == 0 else 1)
        elif args.provider == "dropbox":
            dest = f"{args.folder.rstrip('/')}/{args.filename or get_filename_from_url(args.url)}"
            res = CloudRemoteUploader.upload_dropbox(args.url, args.token, dest)
            print(json.dumps(res, indent=2))
            sys.exit(0)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
