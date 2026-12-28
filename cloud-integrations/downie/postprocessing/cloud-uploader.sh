#!/usr/bin/env bash
# ==============================================================================
# cloud-uploader.sh - Downie Custom Postprocessing Script
# ==============================================================================
# Configured in Downie > Settings > Postprocessing > Custom.
# Downie executes this script after a file has completed downloading:
#   $1 = Path to the downloaded media file
#   $2 = Path to the metadata JSON file (if enabled in Downie settings)
#
# This script:
# 1. Inspects the downloaded file and optional metadata JSON ($2).
# 2. Streams/uploads the file directly to your configured cloud storage (pCloud,
#    Koofr, Dropbox, Mega, WebDAV) via rclone.
# 3. Reports real-time upload progress back to Downie UI:
#    downie_progress(0.XX, "Uploading to Cloud...")
# 4. Deletes the local file immediately after verified upload, ensuring 0% local
#    disk consumption once uploaded.
# ==============================================================================

set -euo pipefail

# Ensure standard user paths are available in Downie's sandboxed environment
export PATH="/opt/homebrew/bin:/usr/local/bin:${HOME}/bin:${PATH}:/usr/bin:/bin:/usr/sbin:/sbin"

FILE_PATH="${1:-}"
META_PATH="${2:-}"

if [[ -z "$FILE_PATH" || ! -f "$FILE_PATH" ]]; then
  echo "Error: No valid file path provided to Downie postprocessing script." >&2
  exit 1
fi

# Load user configuration if present
CONFIG_FILE="${HOME}/.config/downie/cloud.conf"
REMOTE_TARGET="pcloud:Downloads"
UPLOAD_METADATA="true"
DELETE_AFTER_UPLOAD="true"
BANDWIDTH_LIMIT=""

if [[ -f "$CONFIG_FILE" ]]; then
  # shellcheck source=/dev/null
  source "$CONFIG_FILE"
fi

# Allow environment variable overrides
REMOTE_TARGET="${DOWNIE_CLOUD_REMOTE:-$REMOTE_TARGET}"
DELETE_AFTER_UPLOAD="${DOWNIE_DELETE_AFTER_UPLOAD:-$DELETE_AFTER_UPLOAD}"

FILENAME="$(basename "$FILE_PATH")"
FILE_SIZE="$(stat -f%z "$FILE_PATH" 2>/dev/null || stat -c%s "$FILE_PATH" 2>/dev/null || echo "0")"

echo "downie_progress(0.05, Preparing cloud upload...)"

# Verify rclone is installed
if ! command -v rclone &>/dev/null; then
  echo "Error: rclone executable not found. Please install rclone via Homebrew or https://rclone.org." >&2
  echo "downie_progress(1.0, Error: rclone missing)"
  exit 1
fi

# Extract metadata info if available
SOURCE_URL=""
VIDEO_TITLE=""
if [[ -n "$META_PATH" && -f "$META_PATH" ]]; then
  if command -v jq &>/dev/null; then
    SOURCE_URL="$(jq -r '.original_url // .url // ""' "$META_PATH" 2>/dev/null || true)"
    VIDEO_TITLE="$(jq -r '.title // ""' "$META_PATH" 2>/dev/null || true)"
  fi
fi

echo "Uploading: ${FILENAME} (${FILE_SIZE} bytes) to ${REMOTE_TARGET}"
echo "downie_progress(0.15, Connecting to ${REMOTE_TARGET}...)"

# Build rclone flags
RCLONE_FLAGS=(
  --stats 1s
  --stats-one-line
  --retries 3
  --timeout 10m
  --contimeout 30s
)

if [[ -n "$BANDWIDTH_LIMIT" ]]; then
  RCLONE_FLAGS+=(--bwlimit "$BANDWIDTH_LIMIT")
fi

# Check if file with same name already exists on remote to avoid silent overwrite
# Pre-fetch directory listing into variable to avoid pipefail / SIGPIPE errors and use -e for leading dashes
REMOTE_FILENAME="$FILENAME"
REMOTE_FILE_LIST="$(rclone lsf "${REMOTE_TARGET}" 2>/dev/null || true)"
if printf '%s\n' "$REMOTE_FILE_LIST" | grep -F -x -e "${REMOTE_FILENAME}" >/dev/null 2>&1; then
  TIMESTAMP="$(date +%s)"
  EXT="${FILENAME##*.}"
  BASE="${FILENAME%.*}"
  if [[ "$EXT" != "$FILENAME" && -n "$EXT" ]]; then
    REMOTE_FILENAME="${BASE}_${TIMESTAMP}.${EXT}"
  else
    REMOTE_FILENAME="${FILENAME}_${TIMESTAMP}"
  fi
  echo "Notice: Remote file already exists; saving as unique name: ${REMOTE_FILENAME}"
fi

echo "downie_progress(0.20, Uploading to ${REMOTE_TARGET%%:*})"

# Execute rclone in pipeline and parse live progress into Downie progress format
# Capture rclone's exit status via PIPESTATUS[0] so command failures are not masked
set +e
rclone copyto "$FILE_PATH" "${REMOTE_TARGET}/${REMOTE_FILENAME}" "${RCLONE_FLAGS[@]}" 2>&1 | while IFS= read -r line; do
  if [[ "$line" =~ ([0-9]+)% ]]; then
    pct="${BASH_REMATCH[1]}"
    frac=$(awk "BEGIN {printf \"%.2f\", 0.20 + ($pct / 100.0) * 0.75}")
    echo "downie_progress(${frac}, Uploading: ${pct}%)"
  fi
done
rclone_status="${PIPESTATUS[0]}"
set -e

UPLOAD_SUCCESS=false
if [[ $rclone_status -eq 0 ]]; then
  UPLOAD_SUCCESS=true
fi

if [[ "$UPLOAD_SUCCESS" == "true" ]]; then
  # Also upload metadata JSON if requested and available
  if [[ "$UPLOAD_METADATA" == "true" && -n "$META_PATH" && -f "$META_PATH" ]]; then
    META_EXT="${META_PATH##*.}"
    META_REMOTE_NAME="${REMOTE_FILENAME%.*}.${META_EXT}"
    if rclone copyto "$META_PATH" "${REMOTE_TARGET}/${META_REMOTE_NAME}" >/dev/null 2>&1; then
      if [[ "$DELETE_AFTER_UPLOAD" == "true" ]]; then
        rm -f "$META_PATH"
      fi
    else
      echo "Warning: Failed to upload metadata sidecar ${META_PATH}; preserving local file." >&2
    fi
  fi

  # Purge local file to prevent local storage exhaustion
  if [[ "$DELETE_AFTER_UPLOAD" == "true" ]]; then
    echo "Purging local file: $FILE_PATH"
    rm -f "$FILE_PATH"
  fi

  echo "downie_progress(1.0, Upload complete!)"
  exit 0
else
  echo "downie_progress(1.0, Cloud upload failed)"
  echo "Error: Upload of ${FILE_PATH} to ${REMOTE_TARGET} failed." >&2
  exit 1
fi
