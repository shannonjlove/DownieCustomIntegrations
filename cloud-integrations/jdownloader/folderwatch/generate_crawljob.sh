#!/usr/bin/env bash
# ==============================================================================
# generate_crawljob.sh - Generates JDownloader .crawljob files for Cloud Mounts
# ==============================================================================
set -euo pipefail

URL="${1:-}"
CLOUD_MOUNT_FOLDER="${2:-/Volumes/Cloud-pcloud/Downloads}"
WATCH_DIR="${3:-${HOME}/Downloads/JDownloader/folderwatch}"
PACKAGE_NAME="${4:-CloudDownloads}"

if [[ -z "$URL" ]]; then
  echo "Usage: $0 <URL> [cloud_mount_path] [jdownloader_folderwatch_path] [package_name]"
  echo "Example:"
  echo "  $0 'https://example.com/archive.iso' '/Volumes/Cloud-pcloud/Downloads' '/Applications/JDownloader 2.0/folderwatch'"
  exit 1
fi

mkdir -p "$WATCH_DIR"

JOB_ID="$(date +%s)_$RANDOM"
JOB_FILE="${WATCH_DIR}/${JOB_ID}.crawljob"

cat <<EOF > "$JOB_FILE"
text=${URL}
downloadFolder=${CLOUD_MOUNT_FOLDER}
packageName=${PACKAGE_NAME}
autoStart=TRUE
autoExtract=FALSE
overwritePackagizerRules=TRUE
EOF

echo "Created crawljob file: ${JOB_FILE}"
echo "JDownloader will auto-import and download directly to ${CLOUD_MOUNT_FOLDER}."
