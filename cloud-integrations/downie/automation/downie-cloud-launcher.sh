#!/usr/bin/env bash
# ==============================================================================
# downie-cloud-launcher.sh - Launch Downie Downloads Directed to Cloud Storage
# ==============================================================================
# Leverages Downie's custom URL scheme:
#   downie://XUOpenURL?url=<URL>&destination=<CLOUD_PATH>&postprocessing=<POST>
#
# Allows programmatic or CLI dispatch of downloads directly into an rclone/WebDAV
# cloud mount, bypassing default local disk destination folders.
# ==============================================================================

set -euo pipefail

URL_TO_DOWNLOAD="${1:-}"
CLOUD_DESTINATION="${2:-/Volumes/Cloud-pcloud/Downloads}"
POSTPROCESSING="${3:-custom}" # 'none', 'mp4', 'audio', or 'custom'
CUSTOM_TITLE="${4:-}"

if [[ -z "$URL_TO_DOWNLOAD" ]]; then
  echo "Usage: $0 <URL> [cloud_destination_path] [postprocessing] [custom_title]"
  echo "Example:"
  echo "  $0 'https://www.youtube.com/watch?v=example' '/Volumes/Cloud-pcloud/Downloads' 'custom'"
  exit 1
fi

# Ensure target folder exists
if [[ ! -d "$CLOUD_DESTINATION" ]]; then
  echo "Notice: Cloud destination folder does not exist, creating: ${CLOUD_DESTINATION}"
  mkdir -p "$CLOUD_DESTINATION" || {
    echo "Warning: Could not create ${CLOUD_DESTINATION}. Ensure your rclone cloud mount is running." >&2
  }
fi

# URL-encode parameters using python3
url_encode() {
  python3 -c "import urllib.parse, sys; print(urllib.parse.quote(sys.argv[1], safe=''))" "$1"
}

ENCODED_URL=$(url_encode "$URL_TO_DOWNLOAD")
ENCODED_DEST=$(url_encode "$CLOUD_DESTINATION")
ENCODED_POST=$(url_encode "$POSTPROCESSING")

SCHEME_URL="downie://XUOpenURL?url=${ENCODED_URL}&destination=${ENCODED_DEST}&postprocessing=${ENCODED_POST}"

if [[ -n "$CUSTOM_TITLE" ]]; then
  ENCODED_TITLE=$(url_encode "$CUSTOM_TITLE")
  SCHEME_URL="${SCHEME_URL}&title=${ENCODED_TITLE}"
fi

echo "Dispatching to Downie:"
echo "  Target URL:    ${URL_TO_DOWNLOAD}"
echo "  Cloud Target:  ${CLOUD_DESTINATION}"
echo "  Postprocess:   ${POSTPROCESSING}"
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
