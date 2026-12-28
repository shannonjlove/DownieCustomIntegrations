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
     - Secured with token authentication, local origin restrictions, and rclone remote validation.
"""

import sys
import os
import re
import json
import time
import secrets
import argparse
import logging
import subprocess
import threading
import shutil
import tempfile
import socket
import ipaddress
import urllib.request
import urllib.error
import urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("CloudStreamBridge")

# ==============================================================================
# Helper Utilities & Security Validation
# ==============================================================================

def sanitize_filename(name: str) -> str:
    """Sanitize string for safe filenames and prevent path traversal."""
    if not name:
        return "download.bin"
    # Normalize slashes and strip directory path components
    basename = os.path.basename(name.replace("\\", "/"))
    # Prevent path traversal
    while ".." in basename:
        basename = basename.replace("..", "")
    # Replace unsafe filesystem characters
    cleaned = re.sub(r'[/\\:*?"<>|]', '_', basename).strip()
    # Strip leading dots to prevent hidden file creation
    cleaned = cleaned.lstrip(".")
    return cleaned if cleaned else "download.bin"


def validate_url(url: str) -> bool:
    """Validates that URL is well-formed, starts with http:// or https://, and has no flag injection."""
    if not url or not isinstance(url, str):
        return False
    trimmed = url.strip()
    if trimmed.startswith("-"):
        return False
    return trimmed.startswith("http://") or trimmed.startswith("https://")


BLOCKED_NETWORKS = [
    ipaddress.ip_network("127.0.0.0/8"),       # IPv4 loopback
    ipaddress.ip_network("10.0.0.0/8"),        # RFC 1918 private
    ipaddress.ip_network("172.16.0.0/12"),     # RFC 1918 private
    ipaddress.ip_network("192.168.0.0/16"),    # RFC 1918 private
    ipaddress.ip_network("169.254.0.0/16"),    # Link-local / Cloud metadata (AWS, GCP, Azure, etc.)
    ipaddress.ip_network("0.0.0.0/8"),         # Broadcast / current network
    ipaddress.ip_network("224.0.0.0/4"),       # Multicast
    ipaddress.ip_network("::1/128"),           # IPv6 loopback
    ipaddress.ip_network("fc00::/7"),          # IPv6 ULA
    ipaddress.ip_network("fe80::/10"),         # IPv6 link-local
]


def is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Check if IP falls within blocked private, loopback, or metadata CIDRs, unwrapping IPv4-mapped IPv6."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return True
    return any(ip in net for net in BLOCKED_NETWORKS)


def is_private_or_loopback_url(url: str) -> bool:
    """Anti-SSRF: Checks if the URL targets localhost, private RFC1918 IP, link-local, or cloud metadata."""
    try:
        parsed = urllib.parse.urlparse(url)
        hostname = parsed.hostname
        if not hostname:
            return True
        hostname_clean = urllib.parse.unquote(hostname).strip("[]").rstrip(".").lower()
        if hostname_clean in ("localhost", "127.0.0.1", "::1", "::", "0.0.0.0", "metadata.google.internal"):
            return True
        try:
            ip = ipaddress.ip_address(hostname_clean)
            return is_blocked_ip(ip)
        except ValueError:
            try:
                resolved = socket.getaddrinfo(hostname_clean, None)
                if not resolved:
                    return True
                for entry in resolved:
                    ip = ipaddress.ip_address(entry[4][0])
                    if is_blocked_ip(ip):
                        return True
            except (socket.gaierror, ValueError):
                return True  # Fail closed on DNS resolution failures
        return False
    except Exception:
        return True


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevents HTTP redirects to localhost, private RFC1918 IPs, or cloud metadata endpoints."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if is_private_or_loopback_url(newurl):
            raise urllib.error.HTTPError(newurl, 400, "Redirect to private or internal IP address is blocked", headers, None)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_url_redirects_safe(url: str, timeout: float = 3.0) -> bool:
    """Verifies that URL and all its redirect hops do not target private/loopback IPs."""
    if is_private_or_loopback_url(url):
        return False
    opener = urllib.request.build_opener(SafeRedirectHandler)
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "CloudStreamBridge/1.0"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return not is_private_or_loopback_url(resp.geturl())
    except urllib.error.HTTPError as e:
        error_target = getattr(e, 'filename', None) or getattr(e, 'url', None) or url
        if is_private_or_loopback_url(error_target):
            return False
        # Public server HTTP statuses (401, 403, 404, 405) are allowed only when target is not private
        if e.code in (401, 403, 404, 405):
            return True
        return False
    except Exception:
        return False


def validate_hls_playlist_segments(playlist_url: str, max_depth: int = 3, visited: set = None, validated_hosts: set = None) -> bool:
    """
    Fetches the .m3u8 playlist safely, recursively inspects nested variant/rendition playlists,
    and verifies that zero segments, sub-playlists, or key URIs point to private/loopback/metadata endpoints.
    Caches verified hosts so repeated segment lookups do not stall requests.
    """
    if visited is None:
        visited = set()
    if validated_hosts is None:
        validated_hosts = set()

    if max_depth <= 0:
        logger.warning(f"HLS playlist exceeded maximum recursion depth: {playlist_url}")
        return False

    if playlist_url in visited:
        return True
    visited.add(playlist_url)

    if not check_url_redirects_safe(playlist_url, timeout=3.0):
        return False
    opener = urllib.request.build_opener(SafeRedirectHandler)
    req = urllib.request.Request(playlist_url, headers={"User-Agent": "CloudStreamBridge/1.0"})
    try:
        with opener.open(req, timeout=30) as resp:
            final_url = resp.geturl()
            if is_private_or_loopback_url(final_url):
                return False
            content = resp.read().decode('utf-8', errors='ignore')
    except Exception as e:
        logger.warning(f"Could not fetch HLS playlist for segment validation: {e}")
        return False

    base_url = final_url
    base_host = urllib.parse.urlparse(base_url).netloc.lower()
    if base_host:
        validated_hosts.add(base_host)

    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue

        # Check URI attributes in tags like #EXT-X-KEY or #EXT-X-MEDIA
        uri_matches = re.findall(r'URI=["\']([^"\']+)["\']', line)
        for uri in uri_matches:
            resolved_uri = urllib.parse.urljoin(base_url, uri)
            uri_host = urllib.parse.urlparse(resolved_uri).netloc.lower()
            if is_private_or_loopback_url(resolved_uri):
                logger.warning(f"HLS key/subplaylist URI blocked: {resolved_uri}")
                return False
            if uri_host not in validated_hosts:
                if not check_url_redirects_safe(resolved_uri, timeout=3.0):
                    logger.warning(f"HLS URI redirect check failed: {resolved_uri}")
                    return False
                validated_hosts.add(uri_host)
            if resolved_uri.split("?")[0].lower().endswith(".m3u8"):
                if not validate_hls_playlist_segments(resolved_uri, max_depth - 1, visited, validated_hosts):
                    return False

        # Check media segment lines or variant stream lines (not starting with #)
        if not line.startswith("#"):
            segment_url = urllib.parse.urljoin(base_url, line)
            seg_host = urllib.parse.urlparse(segment_url).netloc.lower()
            if is_private_or_loopback_url(segment_url):
                logger.warning(f"HLS segment URL blocked: {segment_url}")
                return False
            if seg_host not in validated_hosts:
                if not check_url_redirects_safe(segment_url, timeout=3.0):
                    logger.warning(f"HLS segment host redirect check failed: {segment_url}")
                    return False
                validated_hosts.add(seg_host)
            if segment_url.split("?")[0].lower().endswith(".m3u8"):
                if not validate_hls_playlist_segments(segment_url, max_depth - 1, visited, validated_hosts):
                    return False
    return True


def safe_compare_token(provided: str, expected: str) -> bool:
    """Safe constant-time token comparison that does not raise TypeError on non-ASCII characters."""
    if not provided or not expected:
        return False
    try:
        return secrets.compare_digest(str(provided).encode('utf-8'), str(expected).encode('utf-8'))
    except Exception:
        return False


def make_proxied_hls_url(proxy_base: str, session_id: str, raw_url: str, base_url: str, is_key: bool = False) -> str:
    """Constructs a proxied HLS URL with preserved media extension and percent-encoded components."""
    resolved = urllib.parse.urljoin(base_url, raw_url)
    parsed = urllib.parse.urlparse(resolved)
    path_part = parsed.path
    raw_name = os.path.basename(path_part)
    ext = os.path.splitext(path_part)[1].lower()

    if is_key:
        target_ext = ext if ext in (".key", ".bin") else ".key"
    elif path_part.lower().endswith(".m3u8"):
        target_ext = ".m3u8"
    elif ext in (".ts", ".m4s", ".mp4", ".aac", ".mp3", ".vtt", ".webm", ".mkv"):
        target_ext = ext
    else:
        # Default media segment extension to satisfy ffmpeg HLS demuxer
        target_ext = ".ts"

    base_name = os.path.splitext(raw_name)[0] if ext else raw_name
    safe_base = sanitize_filename(base_name or "segment")
    final_name = f"{safe_base}{target_ext}"
    encoded_filename = urllib.parse.quote(final_name, safe="")
    encoded_target = urllib.parse.quote(resolved, safe="")
    encoded_session = urllib.parse.quote(session_id or "", safe="")
    return f"{proxy_base}/{encoded_filename}?session={encoded_session}&url={encoded_target}"


def rewrite_m3u8_playlist(content: str, base_url: str, proxy_base: str, session_id: str) -> str:
    """Rewrites all key, rendition, and segment URLs in an m3u8 playlist through the local safe proxy."""
    out_lines = []
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped:
            out_lines.append(line)
            continue
        if "URI=" in stripped:
            is_key_tag = "#EXT-X-KEY" in stripped
            def repl(m):
                raw = m.group(1)
                proxied = make_proxied_hls_url(proxy_base, session_id, raw, base_url, is_key=is_key_tag)
                return f'URI="{proxied}"'
            out_lines.append(re.sub(r'URI=["\']([^"\']+)["\']', repl, line))
        elif not stripped.startswith("#"):
            proxied = make_proxied_hls_url(proxy_base, session_id, stripped, base_url, is_key=False)
            out_lines.append(proxied)
        else:
            out_lines.append(line)
    return "\n".join(out_lines)


def get_filename_from_url(url: str, default_prefix: str = "media", default_ext: str = "mp4") -> str:
    """Extract filename from URL path, or synthesize a unique name if extensionless."""
    parsed = urllib.parse.urlparse(url)
    basename = os.path.basename(parsed.path)
    if basename and "." in basename:
        return sanitize_filename(basename)
    # Generate unique name based on prefix and timestamp to prevent collisions
    clean_prefix = sanitize_filename(default_prefix)
    return f"{clean_prefix}_{int(time.time())}.{default_ext}"


def is_hls_url(url: str) -> bool:
    """Detect if URL points to an HLS m3u8 playlist using the parsed URL path."""
    try:
        parsed = urllib.parse.urlparse(url)
        path = parsed.path.lower()
        return path.endswith(".m3u8")
    except Exception:
        return False


def validate_rclone_remote(remote: str) -> bool:
    """
    Validates that the destination target is a valid rclone remote.
    Forbids arbitrary local filesystem paths (which lack a remote: prefix),
    single-letter drive paths (e.g. C:), and explicit local backends (local:).
    Format must match 'remote_name:path' where remote_name contains valid characters.
    """
    if not remote or not isinstance(remote, str):
        return False
    # rclone remotes must have a colon separating remote and path, and cannot start with / or .
    if ":" not in remote or remote.startswith("/") or remote.startswith("."):
        return False
    parts = remote.split(":", 1)
    remote_name = parts[0]
    # Forbid single-letter prefixes (Windows drive letters like C:)
    if len(remote_name) <= 1:
        return False
    # Forbid explicit local filesystem backends
    if remote_name.lower() in ("local", "file", "filesystem"):
        return False
    if not re.match(r'^[a-zA-Z0-9_\-]+$', remote_name):
        return False
    return True


def check_tool_installed(name: str) -> bool:
    """Check if a CLI binary is available in PATH."""
    return subprocess.call(f"command -v {name} >/dev/null 2>&1", shell=True) == 0


def get_or_create_auth_token(custom_token: str = None) -> str:
    """
    Retrieves or generates a persistent authentication token.
    Precedence:
      1. Explicit parameter / CLI flag
      2. Environment variable BRIDGE_AUTH_TOKEN
      3. Stored token in ~/.config/cloud_stream_bridge/auth_token (0600 permissions)
      4. Cryptographically generated random token saved with 0600 permissions
    """
    if custom_token:
        return custom_token

    env_token = os.environ.get("BRIDGE_AUTH_TOKEN")
    if env_token:
        return env_token

    config_dir = os.environ.get("BRIDGE_CONFIG_DIR") or os.path.expanduser("~/.config/cloud_stream_bridge")
    token_file = os.path.join(config_dir, "auth_token")

    if os.path.isfile(token_file):
        try:
            with open(token_file, "r") as f:
                saved = f.read().strip()
                if saved:
                    return saved
        except Exception as e:
            logger.warning(f"Could not read existing token file: {e}")

    # Generate a cryptographically random token and persist with 0600 permissions
    new_token = secrets.token_urlsafe(32)
    try:
        os.makedirs(config_dir, mode=0o700, exist_ok=True)
        with open(token_file, "w") as f:
            f.write(new_token + "\n")
        os.chmod(token_file, 0o600)
        logger.info(f"Generated new secure authentication token saved to {token_file}")
    except Exception as e:
        logger.warning(f"Could not persist auth token: {e}")

    return new_token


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
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            logger.info(f"pCloud response: {data}")
            return data

    @staticmethod
    def upload_dropbox(url: str, access_token: str, dest_path: str, poll: bool = False) -> dict:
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
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            logger.info(f"Dropbox save_url response: {data}")
            if poll and "async_job_id" in data:
                return CloudRemoteUploader.poll_dropbox_job(data["async_job_id"], access_token)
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
    def _drain_stderr(proc):
        """Asynchronously drains process stderr to prevent pipe buffer deadlock."""
        lines = []
        def reader():
            try:
                for line in iter(proc.stderr.readline, b''):
                    lines.append(line)
            except Exception:
                pass
            finally:
                try:
                    proc.stderr.close()
                except Exception:
                    pass
        t = threading.Thread(target=reader, daemon=True)
        t.start()
        return t, lines

    @staticmethod
    def stream_via_python_pipe(url: str, remote_target: str, filename: str,
                               headers: dict = None) -> bool:
        """
        Streams HTTP/HTTPS data directly into 'rclone rcat <remote>:<path>/<filename>'.
        Data flows through in-memory chunks without touching local disk.
        Prevents DNS rebinding and redirect SSRF by enforcing SafeRedirectHandler
        and verifying final endpoint before streaming.
        """
        if not check_tool_installed("rclone"):
            raise RuntimeError("rclone is not installed or not in PATH.")

        if is_private_or_loopback_url(url):
            logger.error(f"Blocked streaming attempt to private/loopback URL: {url}")
            return False

        dest_file = f"{remote_target.rstrip('/')}/{filename}"
        rclone_cmd = ["rclone", "rcat", dest_file]

        opener = urllib.request.build_opener(SafeRedirectHandler)
        req_headers = {"User-Agent": "CloudStreamBridge/1.0"}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, headers=req_headers)

        logger.info(f"Opening verified stream to rclone rcat -> {dest_file}")
        try:
            with opener.open(req, timeout=180) as resp:
                final_url = resp.geturl()
                if is_private_or_loopback_url(final_url):
                    logger.error(f"Blocked redirect to private/loopback URL: {final_url}")
                    return False

                rclone_proc = subprocess.Popen(rclone_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                try:
                    shutil.copyfileobj(resp, rclone_proc.stdin)
                    rclone_proc.stdin.flush()
                except Exception as e:
                    rclone_proc.kill()
                    logger.error(f"Streaming error while piping to rclone: {e}")
                    return False

                out, err = rclone_proc.communicate()
                if rclone_proc.returncode != 0:
                    logger.error(f"rclone rcat failed with code {rclone_proc.returncode}: {err.decode('utf-8', errors='replace')}")
                    return False

                logger.info(f"Successfully streamed directly to {dest_file}")
                return True
        except Exception as e:
            logger.error(f"Network error opening stream {url}: {e}")
            return False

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
        Concurrently drains curl stderr to prevent pipe buffer deadlocks.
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
        t_curl, curl_err_lines = CloudStreamer._drain_stderr(curl_proc)

        rclone_proc = subprocess.Popen(rclone_cmd, stdin=curl_proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if curl_proc.stdout:
            curl_proc.stdout.close()

        rclone_out, rclone_err = rclone_proc.communicate()
        t_curl.join(timeout=5)
        curl_proc.wait()

        if curl_proc.returncode != 0:
            err_msg = b"".join(curl_err_lines).decode('utf-8', errors='replace')
            logger.error(f"curl failed with code {curl_proc.returncode}: {err_msg}")
            return False

        if rclone_proc.returncode != 0:
            logger.error(f"rclone rcat failed with code {rclone_proc.returncode}: {rclone_err}")
            return False

        logger.info(f"Successfully piped stream to {dest_file}")
        return True

    @staticmethod
    def stream_hls_via_ffmpeg(m3u8_url: str, remote_target: str, filename: str,
                              proxy_url_base: str = None, session_id: str = None) -> bool:
        """
        Stitches HLS/DASH streams into fragmented MP4 using ffmpeg stdout pipe
        and writes directly to cloud remote via 'rclone rcat'.
        Strictly enforces protocol whitelist ("crypto,http,https,tcp,tls" - NO 'file' protocol).
        If proxy_url_base is provided, routes master and variant playlists as well as segments
        through the local validating proxy, enforcing SafeRedirectHandler on every request dynamically.
        """
        if not check_tool_installed("ffmpeg") or not check_tool_installed("rclone"):
            raise RuntimeError("ffmpeg and rclone must be installed.")

        dest_file = f"{remote_target.rstrip('/')}/{filename}"

        if proxy_url_base:
            encoded_url = urllib.parse.quote(m3u8_url, safe="")
            encoded_sess = urllib.parse.quote(session_id or "", safe="")
            input_target = f"{proxy_url_base}/master.m3u8?session={encoded_sess}&url={encoded_url}"
        else:
            input_target = m3u8_url

        ffmpeg_cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-protocol_whitelist", "crypto,http,https,tcp,tls",
            "-allowed_extensions", "ALL",
            "-i", input_target,
            "-c", "copy",
            "-f", "mp4",
            "-movflags", "frag_keyframe+empty_moov",
            "-"
        ]
        rclone_cmd = ["rclone", "rcat", dest_file]

        logger.info(f"Streaming HLS via ffmpeg to rclone rcat -> {dest_file}")
        ffmpeg_proc = subprocess.Popen(ffmpeg_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        t_ffmpeg, ffmpeg_err_lines = CloudStreamer._drain_stderr(ffmpeg_proc)

        rclone_proc = subprocess.Popen(rclone_cmd, stdin=ffmpeg_proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if ffmpeg_proc.stdout:
            ffmpeg_proc.stdout.close()

        rclone_out, rclone_err = rclone_proc.communicate()
        t_ffmpeg.join(timeout=5)
        ffmpeg_proc.wait()

        if ffmpeg_proc.returncode != 0:
            err_msg = b"".join(ffmpeg_err_lines).decode('utf-8', errors='replace')
            logger.error(f"ffmpeg failed with code {ffmpeg_proc.returncode}: {err_msg}")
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
    auth_token = None
    allow_local_filesystem = False # Set True only in test environments
    allow_private_targets = False  # Set True only in isolated test environments
    active_hls_sessions = {}      # Active ephemeral stream session IDs -> creation timestamp

    def _is_allowed_origin(self, origin: str) -> bool:
        """Only allow loopback / localhost origins."""
        if not origin:
            return False
        return bool(re.match(r'^https?://(127\.0\.0\.1|localhost)(:\d+)?$', origin))

    def _send_json(self, status: int, data: dict):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        origin = self.headers.get("Origin")
        if origin and self._is_allowed_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Auth-Token")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode("utf-8"))

    def _check_authenticated(self) -> bool:
        """Verifies the bearer or auth token using safe encoding."""
        if not self.auth_token:
            return True # No token configured
        auth_header = self.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            provided = auth_header[7:].strip()
            if safe_compare_token(provided, self.auth_token):
                return True
        x_token = self.headers.get("X-Auth-Token", "").strip()
        if x_token and safe_compare_token(x_token, self.auth_token):
            return True
        return False

    def log_message(self, format, *args):
        """Redacts sensitive tokens and session IDs from HTTP access logs."""
        clean_args = []
        for arg in args:
            if isinstance(arg, str):
                clean_arg = re.sub(r'(token|session)=[^&\s]+', r'\1=[REDACTED]', arg)
                clean_args.append(clean_arg)
            else:
                clean_args.append(arg)
        super().log_message(format, *clean_args)

    def do_OPTIONS(self):
        origin = self.headers.get("Origin")
        if origin and self._is_allowed_origin(origin):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Auth-Token")
            self.end_headers()
        else:
            self.send_response(403)
            self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/health", "/status"):
            self._send_json(200, {
                "status": "online",
                "default_remote": self.default_remote,
                "auth_required": bool(self.auth_token),
                "rclone_available": check_tool_installed("rclone"),
                "ffmpeg_available": check_tool_installed("ffmpeg"),
                "curl_available": check_tool_installed("curl")
            })
        elif parsed.path.startswith("/hls-proxy"):
            query = urllib.parse.parse_qs(parsed.query)
            session_id = query.get("session", [None])[0]
            token = query.get("token", [None])[0]

            is_valid_session = session_id and session_id in self.active_hls_sessions
            is_valid_token = self.auth_token and safe_compare_token(token, self.auth_token)

            if self.auth_token and not (is_valid_session or is_valid_token):
                self.send_response(401)
                self.end_headers()
                return

            # If authenticated directly by token with no session, mint an ephemeral session
            if not is_valid_session and is_valid_token:
                session_id = secrets.token_hex(16)
                self.active_hls_sessions[session_id] = time.time()

            target_url = query.get("url", [None])[0]
            if not target_url or not validate_url(target_url):
                self.send_response(400)
                self.end_headers()
                return

            if not self.allow_private_targets and is_private_or_loopback_url(target_url):
                self.send_response(403)
                self.end_headers()
                return

            opener = urllib.request.build_opener(SafeRedirectHandler)
            req_headers = {"User-Agent": "CloudStreamBridge/1.0"}
            client_range = self.headers.get("Range")
            if client_range:
                req_headers["Range"] = client_range

            req = urllib.request.Request(target_url, headers=req_headers)
            try:
                with opener.open(req, timeout=30) as resp:
                    final_url = resp.geturl()
                    if not self.allow_private_targets and is_private_or_loopback_url(final_url):
                        self.send_response(403)
                        self.end_headers()
                        return

                    content_type = resp.headers.get("Content-Type", "application/octet-stream")
                    first_chunk = resp.read(512)

                    # Sniff content for HLS playlist (#EXTM3U) or extension
                    is_hls_content = (
                        b"#EXTM3U" in first_chunk or
                        target_url.split("?")[0].lower().endswith(".m3u8") or
                        "mpegurl" in content_type.lower()
                    )

                    if is_hls_content:
                        try:
                            # Playlists are small text files; read remainder up to 5MB limit
                            rest = resp.read(5 * 1024 * 1024)
                            content_bytes = first_chunk + rest
                            content_str = content_bytes.decode("utf-8", errors="ignore")
                            if "#EXTM3U" in content_str:
                                proxy_base = f"http://127.0.0.1:{self.server.server_port}/hls-proxy"
                                rewritten = rewrite_m3u8_playlist(content_str, final_url, proxy_base, session_id or "")
                                rewritten_bytes = rewritten.encode("utf-8")
                                self.send_response(200)
                                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                                self.send_header("Content-Length", str(len(rewritten_bytes)))
                                self.end_headers()
                                self.wfile.write(rewritten_bytes)
                                return
                        except Exception as e:
                            logger.error(f"Error rewriting nested playlist: {e}")

                    # Media segment or binary response with Range forwarding: stream chunks directly without buffering full body!
                    self.send_response(resp.status)
                    self.send_header("Content-Type", content_type)
                    content_range = resp.headers.get("Content-Range")
                    if content_range:
                        self.send_header("Content-Range", content_range)
                    content_length = resp.headers.get("Content-Length")
                    if content_length:
                        self.send_header("Content-Length", content_length)
                    accept_ranges = resp.headers.get("Accept-Ranges")
                    if accept_ranges:
                        self.send_header("Accept-Ranges", accept_ranges)
                    self.end_headers()
                    self.wfile.write(first_chunk)
                    shutil.copyfileobj(resp, self.wfile, length=65536)
                    self.wfile.flush()
            except urllib.error.HTTPError as e:
                self.send_response(e.code)
                self.end_headers()
            except Exception as e:
                logger.error(f"HLS proxy error fetching {target_url}: {e}")
                self.send_response(502)
                self.end_headers()
        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        if not self._check_authenticated():
            self._send_json(401, {"error": "Unauthorized: valid authentication token required"})
            return

        # Ensure Content-Type is application/json
        content_type = self.headers.get("Content-Type", "")
        if not content_type.startswith("application/json"):
            self._send_json(415, {"error": "Unsupported Media Type: Content-Type must be application/json"})
            return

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
            if not url or not validate_url(url):
                self._send_json(400, {"error": "Invalid or missing 'url' parameter: must start with http:// or https:// and cannot start with '-'"})
                return

            if not self.allow_private_targets and is_private_or_loopback_url(url):
                self._send_json(400, {"error": "Forbidden target: cannot stream from localhost, private RFC1918 networks, or cloud metadata endpoints"})
                return

            remote = req_data.get("remote", self.default_remote)
            if not self.allow_local_filesystem and not validate_rclone_remote(remote):
                self._send_json(400, {
                    "error": f"Invalid remote destination: '{remote}'. Must be an rclone remote (e.g. 'pcloud:Downloads'), not a local path."
                })
                return

            title_hint = req_data.get("title") or "download"
            filename = sanitize_filename(req_data.get("filename") or get_filename_from_url(url, default_prefix=title_hint))
            is_hls = req_data.get("hls", False) or is_hls_url(url)
            wait_for_completion = req_data.get("wait", False)

            # Validate HLS playlist segments before initiating stream
            if is_hls and not self.allow_private_targets:
                if not validate_hls_playlist_segments(url):
                    self._send_json(400, {"error": "Forbidden target: HLS playlist references private or loopback segment endpoints"})
                    return

            session_id = secrets.token_hex(16)
            self.active_hls_sessions[session_id] = time.time()
            proxy_url_base = f"http://127.0.0.1:{self.server.server_port}/hls-proxy"

            def do_stream_work():
                try:
                    if is_hls:
                        target_file = filename if filename.endswith(".mp4") else f"{filename}.mp4"
                        return CloudStreamer.stream_hls_via_ffmpeg(url, remote, target_file, proxy_url_base=proxy_url_base, session_id=session_id)
                    else:
                        return CloudStreamer.stream_via_python_pipe(url, remote, filename)
                except Exception as e:
                    logger.error(f"Stream error: {e}", exc_info=True)
                    return False
                finally:
                    self.active_hls_sessions.pop(session_id, None)

            if wait_for_completion:
                success = do_stream_work()
                if success:
                    self._send_json(200, {
                        "status": "completed",
                        "url": url,
                        "remote": remote,
                        "filename": filename
                    })
                else:
                    self._send_json(500, {
                        "status": "failed",
                        "error": "Stream pipeline encountered an error during upload"
                    })
            else:
                threading.Thread(target=do_stream_work, daemon=True).start()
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

            if not url or not validate_url(url):
                self._send_json(400, {"error": "Invalid or missing 'url' parameter: must start with http:// or https:// and cannot start with '-'"})
                return

            if not self.allow_private_targets and is_private_or_loopback_url(url):
                self._send_json(400, {"error": "Forbidden target: cannot fetch from localhost, private RFC1918 networks, or cloud metadata endpoints"})
                return

            # If token not in request body, load from environment or per-user configuration file
            if not token:
                config_dir = os.environ.get("BRIDGE_CONFIG_DIR") or os.path.expanduser("~/.config/cloud_stream_bridge")
                if provider == "pcloud":
                    token = os.environ.get("PCLOUD_AUTH_TOKEN") or os.environ.get("PCLOUD_TOKEN") or os.environ.get("PCLOUD_ACCESS_TOKEN")
                    if not token:
                        cfg_file = os.path.join(config_dir, "pcloud_token")
                        if os.path.isfile(cfg_file):
                            try:
                                with open(cfg_file, "r") as f:
                                    token = f.read().strip()
                            except Exception:
                                pass
                elif provider == "dropbox":
                    token = os.environ.get("DROPBOX_AUTH_TOKEN") or os.environ.get("DROPBOX_TOKEN") or os.environ.get("DROPBOX_ACCESS_TOKEN")
                    if not token:
                        cfg_file = os.path.join(config_dir, "dropbox_token")
                        if os.path.isfile(cfg_file):
                            try:
                                with open(cfg_file, "r") as f:
                                    token = f.read().strip()
                            except Exception:
                                pass

            if not token:
                self._send_json(400, {"error": f"Missing credentials: no '{provider}' token in request body or server configuration (set {provider.upper()}_AUTH_TOKEN or ~/.config/cloud_stream_bridge/{provider}_token)"})
                return

            try:
                if provider == "pcloud":
                    api_host = req_data.get("api_host", "api.pcloud.com")
                    if api_host not in ("api.pcloud.com", "eapi.pcloud.com"):
                        self._send_json(400, {"error": f"Invalid api_host: '{api_host}'. Must be 'api.pcloud.com' or 'eapi.pcloud.com'."})
                        return
                    folder = req_data.get("folder", "/Downloads")
                    name = sanitize_filename(req_data.get("filename") or get_filename_from_url(url))
                    res = CloudRemoteUploader.upload_pcloud(url, token, folder, name, api_host)
                    if res.get("result") == 0:
                        self._send_json(200, res)
                    else:
                        pcloud_err = res.get("error", f"pCloud error code {res.get('result')}")
                        self._send_json(502, {"error": pcloud_err, "pcloud_response": res})
                elif provider == "dropbox":
                    name = sanitize_filename(req_data.get("filename") or get_filename_from_url(url))
                    dest = f"{(req_data.get('path') or '/Downloads').rstrip('/')}/{name}"
                    poll = req_data.get("poll", False)
                    res = CloudRemoteUploader.upload_dropbox(url, token, dest, poll=poll)
                    self._send_json(200, res)
                else:
                    self._send_json(400, {"error": f"Unsupported provider: {provider}"})
            except Exception as e:
                logger.error(f"Remote upload failed: {e}")
                self._send_json(500, {"error": str(e)})
        else:
            self._send_json(404, {"error": "Unknown endpoint"})


def run_daemon(port: int = 8765, remote: str = "pcloud:Downloads", token: str = None):
    """Starts the local HTTP bridge server using ThreadingHTTPServer."""
    auth_token = get_or_create_auth_token(token)
    BridgeHTTPHandler.default_remote = remote
    BridgeHTTPHandler.auth_token = auth_token

    server_address = ("127.0.0.1", port)
    httpd = ThreadingHTTPServer(server_address, BridgeHTTPHandler)
    logger.info(f"Cloud Stream Bridge daemon listening on http://127.0.0.1:{port}")
    logger.info(f"Default remote destination: {remote}")
    logger.info("Authentication: enabled (secure token required)")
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
    daemon_parser.add_argument("--token", help="Shared secret auth token (defaults to persistent stored token)")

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
    remote_parser.add_argument("--poll", action="store_true", help="Poll asynchronous job until completion (Dropbox)")

    args = parser.parse_args()

    if args.command == "daemon":
        run_daemon(port=args.port, remote=args.remote, token=args.token)
    elif args.command == "stream":
        fname = sanitize_filename(args.filename or get_filename_from_url(args.url))
        if args.hls or is_hls_url(args.url):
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
            if args.api_host not in ("api.pcloud.com", "eapi.pcloud.com"):
                sys.stderr.write(f"Invalid api_host: {args.api_host}. Must be api.pcloud.com or eapi.pcloud.com\n")
                sys.exit(1)
            res = CloudRemoteUploader.upload_pcloud(args.url, args.token, args.folder, args.filename, args.api_host)
            print(json.dumps(res, indent=2))
            sys.exit(0 if res.get("result") == 0 else 1)
        elif args.provider == "dropbox":
            dest = f"{args.folder.rstrip('/')}/{sanitize_filename(args.filename or get_filename_from_url(args.url))}"
            res = CloudRemoteUploader.upload_dropbox(args.url, args.token, dest, poll=args.poll)
            print(json.dumps(res, indent=2))
            sys.exit(0)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
