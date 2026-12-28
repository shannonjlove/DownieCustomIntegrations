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

  # Match target path lexically against active mount table without statting mountpoints (preventing hangs on stale FUSE/NFS mounts)
  while IFS= read -r mnt_pt; do
    [[ -z "$mnt_pt" || "$mnt_pt" == "/" || "$mnt_pt" == "/System/Volumes/Data" || "$mnt_pt" == "/System/Volumes/VM" || "$mnt_pt" == "/System/Volumes/Preboot" ]] && continue
    local norm_mnt="${mnt_pt%/}"
    if [[ "$target" == "$norm_mnt" || "$target" == "$norm_mnt"/* ]]; then
      return 0
    fi
  done < <(mount 2>/dev/null | awk -F' on ' '{print $2}' | awk '{print $1}')

  return 1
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
