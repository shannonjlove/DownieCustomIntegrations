# Downie Custom Integrations & Direct-to-Cloud Download Suites

This repository contains custom site integrations for [Downie](https://software.charliemonroe.net/downie/) as well as complete, production-ready integration suites for routing downloads from **Downie** and **JDownloader 2** directly into cloud storage (**pCloud, Koofr, Dropbox, Mega, WebDAV, S3, etc.**) without saving to or exhausting local machine storage.

---

## Direct-to-Cloud Download Solutions

For full architectural comparison, technical deep-dives, and troubleshooting, read the [Cloud Download Architecture Guide](docs/guides/cloud-download-architecture-guide.md).

### Quick Overview of Approaches

1. **Option A: Cloud Filesystem Mounting & In-Memory RAM Disk**
   - Mount cloud remotes via `cloud-integrations/rclone/rclone-cloud-mount.sh`.
   - Uses tuned VFS cache parameters (`--vfs-cache-mode minimal` or `--vfs-cache-max-size`) combined with an optional RAM disk buffer (`USE_RAMDISK=true`) so physical SSD storage is never consumed.
2. **Option B: Server-Side Remote Upload APIs**
   - Dispatches remote download commands directly to provider servers (pCloud `/downloadfile` or Dropbox `/2/files/save_url`).
   - 0 bytes pass through your machine; 0 bytes saved locally.
3. **Option C: Downie Custom Integrations (.dci) & Postprocessing**
   - Downie `.dci` scripts (`CloudStreamExtractor.dci`, `pCloudDirectRemoteUpload.dci`) extract stream URLs in WebKit and trigger cloud offloading.
   - Downie Custom Postprocessing (`cloud-integrations/downie/postprocessing/cloud-uploader.sh`) uploads completed media to cloud storage and immediately deletes local files, reporting live progress to Downie's UI.
4. **Option D: In-Memory Streaming Pipeline (`cloud_stream_bridge.py`)**
   - Streams downloads via `rclone copyurl`, `curl | rclone rcat`, or fragmented MP4 HLS streaming (`ffmpeg -movflags frag_keyframe+empty_moov | rclone rcat`).
   - HTTP daemon runs on `127.0.0.1:8765` to serve Downie and JDownloader integrations.

---

## Repository Structure

```
.
├── registry.plist                     # Downie integrations registry manifest
├── CloudStreamExtractor.dci           # Downie direct cloud extractor
├── pCloudDirectRemoteUpload.dci       # Downie direct pCloud remote uploader
├── EggHead.io.dci                     # Site extractor for EggHead.io
├── hearst.dci                         # Site extractor for Hearst Television
├── inventors.com.dci                  # Site extractor for Investors.com
├── videodelivery.dci                  # Site extractor for Videodelivery.net
├── cloud-integrations/
│   ├── downie/
│   │   ├── automation/                # URL scheme & AppleScript launchers
│   │   │   ├── downie-cloud-launcher.sh
│   │   │   └── downie-applescript-helper.applescript
│   │   ├── dci/                       # Custom .dci integrations
│   │   │   ├── CloudStreamExtractor.dci
│   │   │   └── pCloudDirectRemoteUpload.dci
│   │   └── postprocessing/            # Post-download cloud uploader & RAM disk helper
│   │       ├── cloud-uploader.sh
│   │       └── ramdisk-downloader.sh
│   ├── jdownloader/
│   │   ├── event-scripter/            # JDownloader 2 Event Scripter scripts
│   │   │   ├── DirectCloudStreamer.js
│   │   │   ├── RemoteUploadAPI.js
│   │   │   └── CloudMountRouter.js
│   │   └── folderwatch/               # Folderwatch crawljob templates & generator
│   │       ├── cloud-download-template.crawljob
│   │       └── generate_crawljob.sh
│   ├── rclone/
│   │   ├── rclone-cloud-mount.sh      # Production mount script for macOS/Linux
│   │   └── rclone.conf.template       # Config template for pCloud, Koofr, Dropbox, Mega, WebDAV
│   └── streaming-bridge/
│       ├── cloud_stream_bridge.py     # Streaming CLI & local HTTP bridge daemon
│       └── test_bridge.py             # Test suite
└── docs/
    └── guides/
        └── cloud-download-architecture-guide.md
```

---

## Getting Started

### 1. Downie (macOS)
1. In Downie, go to **Settings > Postprocessing > Custom**.
2. Select or reference `cloud-integrations/downie/postprocessing/cloud-uploader.sh`.
3. Set your target cloud remote (e.g. `export DOWNIE_CLOUD_REMOTE="pcloud:Downloads"` in `~/.config/downie/cloud.conf`).
4. Optionally mount an ephemeral RAM disk so downloads buffer in memory rather than on your SSD:
   ```bash
   ./cloud-integrations/downie/postprocessing/ramdisk-downloader.sh create 2048
   ```
5. Set Downie's download destination to `/Volumes/DownieRAMDisk`.

### 2. JDownloader 2
1. Enable the **Event Scripter** extension in JDownloader **Settings > Extension Manager**.
2. Add an event rule with trigger `A Download started`.
3. Paste the contents of `cloud-integrations/jdownloader/event-scripter/DirectCloudStreamer.js`.
4. Configure your target remote (`pcloud:Downloads`). When a download starts, JDownloader will stream it directly into cloud storage and abort local writes!

---

## Submitting Custom Site Integrations

If you have improvements or new site extractors, please open a pull request or use the in-app support dialog in Downie to send a report and attach the integration.
