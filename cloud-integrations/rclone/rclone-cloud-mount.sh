#!/usr/bin/env bash
# ==============================================================================
# rclone-cloud-mount.sh
# Mounts cloud storage (pCloud, Koofr, Dropbox, Mega, WebDAV) as a local directory
# optimized for download managers (Downie, JDownloader) to write directly to cloud
# WITHOUT filling or exhausting local machine storage.
# ==============================================================================

set -euo pipefail

# Defaults
REMOTE_NAME="${1:-pcloud}"
REMOTE_PATH="${2:-}"                 # Default to remote root so /Downloads is a subfolder inside mount
MOUNT_POINT="${3:-}"
CACHE_MODE="${CACHE_MODE:-minimal}"  # 'off', 'minimal', 'writes', or 'full'
MAX_CACHE_SIZE="${MAX_CACHE_SIZE:-2G}" # Cap on local disk usage when cache is enabled
USE_RAMDISK="${USE_RAMDISK:-false}"   # Mount cache in RAM to protect physical SSD
RAMDISK_SIZE_MB="${RAMDISK_SIZE_MB:-2048}" # 2GB RAM disk
ALLOW_OTHER="${ALLOW_OTHER:-false}"   # Opt-in flag for Linux --allow-other

# Detect OS
OS_TYPE="$(uname -s)"

# Determine default mount point if not provided
if [[ -z "$MOUNT_POINT" ]]; then
  if [[ "$OS_TYPE" == "Darwin" ]]; then
    MOUNT_POINT="/Volumes/Cloud-${REMOTE_NAME}"
  else
    MOUNT_POINT="${HOME}/CloudMounts/${REMOTE_NAME}"
  fi
fi

echo "=========================================================="
echo " Starting Cloud Mount for Direct-to-Cloud Downloads"
echo " Remote target: ${REMOTE_NAME}:${REMOTE_PATH}"
echo " Mount point:   ${MOUNT_POINT}"
echo " VFS Cache:     ${CACHE_MODE} (Max size: ${MAX_CACHE_SIZE})"
echo " OS Platform:   ${OS_TYPE}"
echo "=========================================================="

# Check rclone binary
if ! command -v rclone &>/dev/null; then
  echo "Error: rclone is not installed. Please install rclone (https://rclone.org/downloads/)." >&2
  exit 1
fi

# Verify remote exists in rclone configuration
if ! rclone listremotes 2>/dev/null | grep -q "^${REMOTE_NAME}:"; then
  echo "Warning: Remote '${REMOTE_NAME}:' not found in rclone config."
  echo "Available remotes:"
  rclone listremotes || true
  echo "Run 'rclone config' or check your ~/.config/rclone/rclone.conf template."
fi

# Ensure mount directory exists
if [[ ! -d "$MOUNT_POINT" ]]; then
  echo "Creating mount directory: ${MOUNT_POINT}"
  mkdir -p "$MOUNT_POINT"
fi

# Setup optional RAM disk for temporary cache if requested
CACHE_DIR_FLAG=()
RAMDISK_DEV=""
if [[ "$USE_RAMDISK" == "true" ]]; then
  echo "Setting up in-memory RAM disk for cache (${RAMDISK_SIZE_MB}MB)..."
  if [[ "$OS_TYPE" == "Darwin" ]]; then
    SECTORS=$((RAMDISK_SIZE_MB * 2048))
    RAMDISK_DEV=$(hdiutil attach -nomount "ram://${SECTORS}" | tr -d '[:space:]')
    diskutil erasevolume APFS "RCloneRAMCache" "$RAMDISK_DEV" >/dev/null
    CACHE_DIR="/Volumes/RCloneRAMCache"
  else
    USER_RUNTIME="${XDG_RUNTIME_DIR:-/tmp/user-${UID}}"
    if [[ -L "$USER_RUNTIME" ]]; then
      echo "Security Error: Parent runtime directory '${USER_RUNTIME}' is a symlink. Aborting." >&2
      exit 1
    fi
    if [[ -e "$USER_RUNTIME" ]]; then
      OWNER_UID="$(stat -c '%u' "$USER_RUNTIME" 2>/dev/null || stat -f '%u' "$USER_RUNTIME" 2>/dev/null || echo "")"
      if [[ -n "$OWNER_UID" && "$OWNER_UID" != "$UID" ]]; then
        echo "Security Error: Parent directory '${USER_RUNTIME}' is not owned by UID ${UID} (owned by ${OWNER_UID}). Aborting." >&2
        exit 1
      fi
    fi
    mkdir -m 0700 -p "$USER_RUNTIME"
    CACHE_DIR="${USER_RUNTIME}/rclone-ramdisk-${REMOTE_NAME}"
    if [[ -L "$CACHE_DIR" ]]; then
      echo "Security Error: RAM disk path '${CACHE_DIR}' exists as a symlink. Aborting." >&2
      exit 1
    fi
    mkdir -m 0700 -p "$CACHE_DIR"
    sudo mount -t tmpfs -o "size=${RAMDISK_SIZE_MB}M,mode=0700,uid=${UID}" tmpfs "$CACHE_DIR"
  fi
  CACHE_DIR_FLAG=(--cache-dir "$CACHE_DIR")
  echo "RAM disk cache mounted at: ${CACHE_DIR}"
fi

# Platform specific flags
PLATFORM_FLAGS=()
if [[ "$OS_TYPE" == "Darwin" ]]; then
  PLATFORM_FLAGS+=(
    --volname "Cloud-${REMOTE_NAME}"
    --daemon-timeout 10m
  )
else
  # Only allow other local users access if explicitly opted in
  if [[ "$ALLOW_OTHER" == "true" ]]; then
    PLATFORM_FLAGS+=(--allow-other)
  fi
fi

# Track child rclone process
RCLONE_PID=""

# Trap to clean up on exit
cleanup() {
  echo "Stopping mount at ${MOUNT_POINT}..."
  if [[ -n "$RCLONE_PID" ]] && kill -0 "$RCLONE_PID" 2>/dev/null; then
    kill -TERM "$RCLONE_PID" 2>/dev/null || true
    wait "$RCLONE_PID" 2>/dev/null || true
  fi

  if [[ "$OS_TYPE" == "Darwin" ]]; then
    diskutil unmount force "$MOUNT_POINT" 2>/dev/null || umount "$MOUNT_POINT" 2>/dev/null || true
    if [[ -n "$RAMDISK_DEV" ]]; then
      diskutil eject "$RAMDISK_DEV" 2>/dev/null || true
    fi
  else
    fusermount -u "$MOUNT_POINT" 2>/dev/null || umount -l "$MOUNT_POINT" 2>/dev/null || true
    if [[ "$USE_RAMDISK" == "true" && -d "${CACHE_DIR:-}" ]]; then
      sudo umount "$CACHE_DIR" 2>/dev/null || true
    fi
  fi
  echo "Cleaned up."
}
trap cleanup EXIT INT TERM

# Build rclone command
# Tuning details:
# 1. --vfs-cache-mode:
#    - 'off': Absolute zero local disk consumption. Best for single-connection streaming writes.
#    - 'minimal': Caches only files opened for simultaneous read/write or seek, flushing sequential files directly.
#    - 'full' / 'writes': Used with --vfs-cache-max-size to ensure local disk never exhausts.
# 2. --buffer-size: In-memory network read/write buffer per open file (does not touch SSD).
# 3. --no-modtime: Avoids extra roundtrip metadata requests during write.
# 4. --vfs-write-back: Duration before dirty cache items are flushed to cloud.
RCLONE_CMD=(
  rclone mount "${REMOTE_NAME}:${REMOTE_PATH}" "$MOUNT_POINT"
  --vfs-cache-mode "$CACHE_MODE"
  --vfs-cache-max-size "$MAX_CACHE_SIZE"
  --vfs-cache-max-age 1h
  --vfs-read-chunk-size 64M
  --vfs-read-chunk-size-limit off
  --buffer-size 64M
  --dir-cache-time 72h
  --poll-interval 15s
  --timeout 10m
  --contimeout 30s
  --transfers 4
  --checkers 8
  --no-modtime
  "${CACHE_DIR_FLAG[@]}"
  "${PLATFORM_FLAGS[@]}"
  --log-level NOTICE
)

echo "Executing:"
echo "${RCLONE_CMD[*]}"
echo ""
echo "Mount is active at ${MOUNT_POINT}. Point Downie or JDownloader destination to this path."
echo "Press Ctrl+C to unmount."

# Run rclone as child process so shell trap executes on exit/signals
"${RCLONE_CMD[@]}" &
RCLONE_PID=$!
wait "$RCLONE_PID" || true
