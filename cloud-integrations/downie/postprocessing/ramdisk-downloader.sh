#!/usr/bin/env bash
# ==============================================================================
# ramdisk-downloader.sh - Ephemeral In-Memory Storage for Downie Downloads
# ==============================================================================
# Sets up a volatile in-memory RAM disk (APFS/HFS+ on macOS, tmpfs on Linux)
# to act as Downie's download / temporary folder.
#
# Benefit:
# - Zero SSD disk writes, eliminating SSD wear and tear.
# - Impossible to exhaust physical persistent disk storage during downloads.
# - Downloaded files reside in high-speed RAM and are immediately pushed to cloud
#   storage via cloud-uploader.sh, keeping physical disk usage at 0 bytes.
# ==============================================================================

set -euo pipefail

ACTION="${1:-create}" # 'create', 'destroy', or 'status'
SIZE_MB="${2:-2048}"  # Default: 2048 MB (2 GB) RAM disk
RAMDISK_NAME="DownieRAMDisk"

OS_TYPE="$(uname -s)"

create_ramdisk() {
  echo "Creating ${SIZE_MB}MB RAM disk for Downie..."
  if [[ "$OS_TYPE" == "Darwin" ]]; then
    # Sectors = MB * 2048 (512 bytes per sector)
    SECTORS=$((SIZE_MB * 2048))
    RAM_DEV=$(hdiutil attach -nomount "ram://${SECTORS}" | tr -d '[:space:]')
    echo "Allocated device: ${RAM_DEV}"
    diskutil erasevolume APFS "${RAMDISK_NAME}" "$RAM_DEV"
    MOUNT_PATH="/Volumes/${RAMDISK_NAME}"
  else
    USER_RUNTIME="${XDG_RUNTIME_DIR:-/tmp/user-${UID}}"
    mkdir -m 0700 -p "$USER_RUNTIME"
    MOUNT_PATH="${USER_RUNTIME}/${RAMDISK_NAME}"
    if [[ -L "$MOUNT_PATH" ]]; then
      echo "Security Error: Mount path '${MOUNT_PATH}' exists as a symlink. Aborting." >&2
      exit 1
    fi
    mkdir -m 0700 -p "$MOUNT_PATH"
    sudo mount -t tmpfs -o "size=${SIZE_MB}M,mode=0700,uid=${UID}" tmpfs "$MOUNT_PATH"
  fi

  echo "--------------------------------------------------------"
  echo "RAM Disk successfully created and mounted at:"
  echo "  ${MOUNT_PATH}"
  echo "--------------------------------------------------------"
  echo "Next steps in Downie:"
  echo "1. Open Downie > Settings > General."
  echo "2. Set 'Destination' folder to: ${MOUNT_PATH}"
  echo "3. Open Downie > Settings > Postprocessing > Custom."
  echo "4. Point postprocessing to: cloud-uploader.sh"
  echo "Downloads will now buffer exclusively in RAM and upload directly to cloud!"
}

destroy_ramdisk() {
  echo "Destroying RAM disk ${RAMDISK_NAME}..."
  if [[ "$OS_TYPE" == "Darwin" ]]; then
    if [[ -d "/Volumes/${RAMDISK_NAME}" ]]; then
      DISK_NODE="$(diskutil info "/Volumes/${RAMDISK_NAME}" 2>/dev/null | awk -F: '/Part of Whole:/ {print $2}' | tr -d '[:space:]')"
      if [[ -z "$DISK_NODE" ]]; then
        DISK_NODE="$(diskutil info "/Volumes/${RAMDISK_NAME}" 2>/dev/null | awk -F: '/Device Node:/ {print $2}' | tr -d '[:space:]')"
      fi
      diskutil unmount force "/Volumes/${RAMDISK_NAME}" 2>/dev/null || umount "/Volumes/${RAMDISK_NAME}" 2>/dev/null || true
      if [[ -n "$DISK_NODE" ]]; then
        hdiutil detach "$DISK_NODE" -force 2>/dev/null || true
      else
        hdiutil detach "/Volumes/${RAMDISK_NAME}" -force 2>/dev/null || true
      fi
      echo "RAM disk unmounted and backing device detached."
    else
      echo "RAM disk /Volumes/${RAMDISK_NAME} is not mounted."
    fi
  else
    USER_RUNTIME="${XDG_RUNTIME_DIR:-/tmp/user-${UID}}"
    MOUNT_PATH="${USER_RUNTIME}/${RAMDISK_NAME}"
    if mountpoint -q "$MOUNT_PATH"; then
      sudo umount "$MOUNT_PATH"
      rmdir "$MOUNT_PATH" || true
      echo "RAM disk unmounted."
    fi
  fi
}

status_ramdisk() {
  if [[ "$OS_TYPE" == "Darwin" ]]; then
    if [[ -d "/Volumes/${RAMDISK_NAME}" ]]; then
      df -h "/Volumes/${RAMDISK_NAME}"
    else
      echo "Downie RAM disk is not mounted."
    fi
  else
    USER_RUNTIME="${XDG_RUNTIME_DIR:-/tmp/user-${UID}}"
    MOUNT_PATH="${USER_RUNTIME}/${RAMDISK_NAME}"
    if mountpoint -q "$MOUNT_PATH"; then
      df -h "$MOUNT_PATH"
    else
      echo "Downie RAM disk is not mounted."
    fi
  fi
}

case "$ACTION" in
  create)
    create_ramdisk
    ;;
  destroy)
    destroy_ramdisk
    ;;
  status)
    status_ramdisk
    ;;
  *)
    echo "Usage: $0 {create|destroy|status} [size_in_mb]"
    exit 1
    ;;
esac
