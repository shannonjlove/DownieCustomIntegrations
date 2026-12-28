#!/usr/bin/env bash
# ==============================================================================
# pcloud-remote-upload.sh - CLI Tool for Server-Side pCloud Remote Uploads
# ==============================================================================
# Option B: Dispatches remote download commands directly to pCloud servers.
# pCloud's high-speed data centers fetch the file directly from the link.
# 0 bytes pass through your machine; 0 bytes consumed on local disk.
# ==============================================================================

set -euo pipefail

URL="${1:-}"
FOLDER_PATH="${2:-/Downloads}"
TARGET_FILENAME="${3:-}"
API_HOST="${API_HOST:-api.pcloud.com}"

if [[ -z "$URL" ]]; then
  echo "Usage: $0 <URL> [folder_path] [target_filename]"
  echo "Example:"
  echo "  $0 'https://example.com/archive.zip' '/Downloads' 'backup.zip'"
  echo "Credentials:"
  echo "  Set PCLOUD_AUTH_TOKEN in environment or store in ~/.config/cloud_stream_bridge/pcloud_token"
  exit 1
fi

TOKEN="${PCLOUD_AUTH_TOKEN:-${PCLOUD_TOKEN:-${PCLOUD_ACCESS_TOKEN:-}}}"
if [[ -z "$TOKEN" ]]; then
  TOKEN_FILE="${HOME}/.config/cloud_stream_bridge/pcloud_token"
  if [[ -f "$TOKEN_FILE" ]]; then
    TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE")"
  fi
fi

if [[ -z "$TOKEN" ]]; then
  echo "Error: No pCloud token found. Set PCLOUD_AUTH_TOKEN or store in ~/.config/cloud_stream_bridge/pcloud_token." >&2
  exit 1
fi

# URL encode parameters via python
url_encode() {
  python3 -c "import urllib.parse, sys; print(urllib.parse.quote(sys.argv[1], safe=''))" "$1"
}

ENCODED_URL=$(url_encode "$URL")
ENCODED_PATH=$(url_encode "$FOLDER_PATH")

# Pass endpoint parameters via query, keeping authorization token securely in header
ENDPOINT="https://${API_HOST}/downloadfile?url=${ENCODED_URL}&path=${ENCODED_PATH}"
if [[ -n "$TARGET_FILENAME" ]]; then
  ENCODED_NAME=$(url_encode "$TARGET_FILENAME")
  ENDPOINT="${ENDPOINT}&target=${ENCODED_NAME}"
fi

echo "Dispatching server-side remote upload to pCloud (${API_HOST})..."

# Run curl without passing secret token in command line arguments / ps list
set +e
RESPONSE="$(curl -sS -H "Authorization: Bearer ${TOKEN}" "$ENDPOINT" 2>&1)"
CURL_STATUS=$?
set -e

if [[ $CURL_STATUS -ne 0 ]]; then
  echo "Error: curl connection to pCloud API failed (exit code ${CURL_STATUS}):" >&2
  echo "$RESPONSE" >&2
  exit 1
fi

if echo "$RESPONSE" | grep -q '"result": 0'; then
  echo "Successfully queued remote upload on pCloud servers!"
  echo "$RESPONSE"
  exit 0
else
  echo "Error from pCloud API:" >&2
  echo "$RESPONSE" >&2
  exit 1
fi
