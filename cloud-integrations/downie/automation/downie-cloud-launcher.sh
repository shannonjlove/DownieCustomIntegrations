#!/usr/bin/env bash
# ==============================================================================
# downie-cloud-launcher.sh - Launch Downie Downloads Directed to Cloud Storage
# ==============================================================================
# Leverages Downie's custom URL scheme:
#   downie://XUOpenURL?url=<URL>&destination=<CLOUD_PATH>[&postprocessing=<POST>]
#
# Note: Supported URL-scheme postprocessing values are: 'mp4', 'audio', 'permute'.
# Custom shell script postprocessing is configured in Downie Settings > Postprocessing.
# ==============================================================================

set -euo pipefail

URL_TO_DOWNLOAD="${1:-}"
CLOUD_DESTINATION="${2:-/Volumes/Cloud-pcloud/Downloads}"
POSTPROCESSING="${3:-}" # Optional: 'mp4', 'audio', or 'permute'
CUSTOM_TITLE="${4:-}"
ALLOW_UNMOUNTED="${ALLOW_UNMOUNTED:-false}"

if [[ -z "$URL_TO_DOWNLOAD" ]]; then
  echo "Usage: $0 <URL> [cloud_destination_path] [postprocessing: mp4|audio|permute] [custom_title]"
  echo "Example:"
  echo "  $0 'https://www.youtube.com/watch?v=example' '/Volumes/Cloud-pcloud/Downloads'"
  exit 1
fi

# Ensure cloud destination is strictly an absolute path
case "$CLOUD_DESTINATION" in
  /*)
    ;;
  *)
    echo "Error: Cloud destination path must be an absolute path (got: '${CLOUD_DESTINATION}')." >&2
    exit 1
    ;;
esac

# Normalize path lexically (pure string, no filesystem stat)
CLOUD_DESTINATION="$(python3 -c "import os, sys; print(os.path.normpath(sys.argv[1]))" "$CLOUD_DESTINATION" 2>/dev/null || echo "$CLOUD_DESTINATION")"

# Verify the cloud mount is actively mounted to prevent writing to local disk accidentally
check_mounted() {
  local target="$1"
  if [[ "$ALLOW_UNMOUNTED" == "true" ]]; then
    return 0
  fi

  # Safely verify target against mount table:
  # 1. Lexically matches target against mountpoints (avoiding stats on unrelated/stale mounts)
  # 2. Selects the most specific active mount
  # 3. Validates commonpath on active mount to strictly prevent symlink escapes onto local disk
  python3 -c '
import sys, os

dest = os.path.normpath(sys.argv[1])
mount_lines = sys.stdin.read().splitlines()

mount_points = []
for line in mount_lines:
    if " on " in line:
        mnt = line.split(" on ")[1].split(" ")[0].rstrip("/")
        if mnt and mnt not in ("/", "/System/Volumes/Data", "/System/Volumes/VM", "/System/Volumes/Preboot"):
            mount_points.append(mnt)

matched_mounts = [m for m in mount_points if dest == m or dest.startswith(m + "/")]
if not matched_mounts:
    sys.exit(1)

active_mount = max(matched_mounts, key=len)

curr = dest
while curr and not os.path.exists(curr):
    parent = os.path.dirname(curr)
    if parent == curr:
        break
    curr = parent

if not curr or not os.path.exists(curr):
    sys.exit(1)

resolved_target = os.path.realpath(curr)
resolved_mount = os.path.realpath(active_mount)

try:
    if os.path.commonpath([resolved_target, resolved_mount]) != resolved_mount:
        sys.exit(1)
except ValueError:
    sys.exit(1)

sys.exit(0)
' "$target" < <(mount 2>/dev/null)
}

if ! check_mounted "$CLOUD_DESTINATION"; then
  echo "Warning: Destination '${CLOUD_DESTINATION}' does not appear to be an active cloud mount."
  echo "To prevent saving to local disk, ensure rclone-cloud-mount.sh or ramdisk-downloader.sh is running."
  if [[ "$ALLOW_UNMOUNTED" != "true" ]]; then
    echo "Aborting. Set ALLOW_UNMOUNTED=true if you intentionally want to target this path." >&2
    exit 1
  fi
fi

# Ensure target folder exists if mounted
if [[ ! -d "$CLOUD_DESTINATION" ]]; then
  mkdir -p "$CLOUD_DESTINATION" 2>/dev/null || true
fi

# URL-encode parameters using python3
url_encode() {
  python3 -c "import urllib.parse, sys; print(urllib.parse.quote(sys.argv[1], safe=''))" "$1"
}

ENCODED_URL=$(url_encode "$URL_TO_DOWNLOAD")
ENCODED_DEST=$(url_encode "$CLOUD_DESTINATION")

SCHEME_URL="downie://XUOpenURL?url=${ENCODED_URL}&destination=${ENCODED_DEST}"

# Only append postprocessing if it is one of Downie's supported URL-scheme values
if [[ "$POSTPROCESSING" =~ ^(mp4|audio|permute)$ ]]; then
  SCHEME_URL="${SCHEME_URL}&postprocessing=${POSTPROCESSING}"
fi

if [[ -n "$CUSTOM_TITLE" ]]; then
  ENCODED_TITLE=$(url_encode "$CUSTOM_TITLE")
  SCHEME_URL="${SCHEME_URL}&title=${ENCODED_TITLE}"
fi

echo "Dispatching to Downie:"
echo "  Target URL:    ${URL_TO_DOWNLOAD}"
echo "  Cloud Target:  ${CLOUD_DESTINATION}"
echo "  Protocol Link: ${SCHEME_URL}"

if [[ "$(uname -s)" == "Darwin" ]] && command -v open &>/dev/null; then
  # On macOS, launch via macOS open command
  open -a "Downie 4" "$SCHEME_URL" 2>/dev/null || open "$SCHEME_URL"
  echo "Dispatched successfully to Downie."
else
  echo "Simulation mode (non-macOS system):"
  echo "Command to run on macOS:"
  echo "  open '$SCHEME_URL'"
fi
