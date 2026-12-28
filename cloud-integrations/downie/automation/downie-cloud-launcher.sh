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

# Verify the cloud mount is actively mounted to prevent writing to local disk accidentally
check_mounted() {
  local target="$1"
  if [[ "$ALLOW_UNMOUNTED" == "true" ]]; then
    return 0
  fi

  # Find the closest existing ancestor directory for target
  local check_dir="$target"
  while [[ ! -d "$check_dir" && "$check_dir" != "/" && "$check_dir" != "." ]]; do
    check_dir="$(dirname "$check_dir")"
  done

  # On macOS, check against mount points reported by mount or df
  if [[ "$(uname -s)" == "Darwin" ]]; then
    # 1. Direct volume prefix check (/Volumes/<volname>)
    if [[ "$target" =~ ^/Volumes/([^/]+) ]]; then
      local vol_path="/Volumes/${BASH_REMATCH[1]}"
      if mount 2>/dev/null | grep -E " on ${vol_path}( |$)" >/dev/null; then
        return 0
      fi
    fi
    # 2. Check if filesystem differs from root (/)
    if [[ -d "$check_dir" ]]; then
      local dir_dev root_dev
      dir_dev="$(df -P "$check_dir" 2>/dev/null | awk 'NR==2 {print $1}')"
      root_dev="$(df -P "/" 2>/dev/null | awk 'NR==2 {print $1}')"
      if [[ -n "$dir_dev" && "$dir_dev" != "$root_dev" ]]; then
        return 0
      fi
    fi
  else
    # On Linux / other Unix
    if command -v mountpoint &>/dev/null && mountpoint -q "$check_dir"; then
      return 0
    fi
    # Check if target is on a mounted filesystem other than root
    local target_dev root_dev
    target_dev="$(df -P "$check_dir" 2>/dev/null | awk 'NR==2 {print $1}')"
    root_dev="$(df -P "/" 2>/dev/null | awk 'NR==2 {print $1}')"
    if [[ -n "$target_dev" && "$target_dev" != "$root_dev" ]]; then
      return 0
    fi
  fi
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
