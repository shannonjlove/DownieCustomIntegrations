# Direct-to-Cloud Download Architecture Guide
## Downie & JDownloader Integration for Zero Local Storage Consumption

This guide provides an end-to-end architectural evaluation and production-ready implementation instructions for routing downloads from download managers like **Downie (macOS)** and **JDownloader 2** directly into cloud storage providers (**pCloud, Koofr, Dropbox, Mega, WebDAV, S3, etc.**) without exhausting or wearing down local machine storage.

---

## 1. Problem Statement & The "Hidden Cache" Trap

When users attempt to download large files (or batch playlists/media) directly to a mounted cloud drive (such as via standard cloud sync clients or naïve `rclone mount`), they often encounter **unexpected local disk exhaustion**.

### Why Naïve Mounting Fails:
1. **The VFS Write Cache Trap**: Most virtual filesystem drivers (such as rclone with `--vfs-cache-mode full` or native desktop sync clients for Dropbox/pCloud) cache the entire file being written onto the local primary hard drive before uploading it to the cloud. Downloading a 50GB file requires 50GB of free local disk space.
2. **The Non-Seekable Stream Conflict**: Disabling the cache (`--vfs-cache-mode off`) causes cloud mounts to only accept purely sequential writes. 
   - **Downie / FFmpeg**: When Downie downloads media (especially fragmented HLS `.m3u8` or DASH manifests), it stitches fragments into an MP4 container. By default, MP4 multiplexers seek back to the beginning of the file to write the `moov` atom header. On non-cached mounts, this causes an immediate `I/O error: can't open file for write with vfs-cache-mode < writes if it requires seek`.
   - **JDownloader Multi-Connection Chunks**: JDownloader accelerates downloads by splitting files into multiple chunks (e.g., 5 to 10 connections). Writing multiple chunks simultaneously requires seeking to arbitrary byte offsets. Without caching, chunked downloads immediately fail.
3. **Temporary Working Directories**: Downie writes partial downloads (`.downiepart` or `.download` bundles) before renaming them upon completion. Some cloud backends do not support atomic file or folder renaming.

---

## 2. Architectural Comparison of Approaches

| Approach | Local Disk Used | Local Bandwidth Used | Resume Support | Multi-Chunk Speedup | Best Use Case |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Option A: Tuned Cloud Mount / RAM Disk** | **0 MB** (with RAM disk / minimal VFS) | Yes (1x upload/download) | Yes | Limited (requires minimal cache) | General downloads in Downie or JDownloader with full filesystem semantics |
| **Option B: Cloud Server-Side Remote API** | **0 MB** | **0 MB** (Zero local bandwidth) | Managed by cloud provider | High (provider gigabit backbone) | Direct HTTP/HTTPS download links, one-click hosters (pCloud, Dropbox) |
| **Option C: Downie Custom Integration (.dci)** | **0 MB** | Dependent on method | Yes | Yes | Custom media extractors, authenticated sites, WebKit-based scrapers |
| **Option D: In-Memory Streaming Pipeline** | **0 MB** | Yes (1x throughput) | Stream dependent | Single-stream | Command-line dispatch, HLS/DASH media offloading via `rclone copyurl` / `rcat` |

---

## 3. Deep-Dive: Option A (Cloud Filesystem Mounting)

### Overview
Mount the cloud storage remote as a virtual filesystem (`/Volumes/Cloud-<remote>` on macOS or `~/CloudMounts/<remote>` on Linux) using `rclone mount`, configured specifically to avoid local disk exhaustion.

### Optimal Configuration Strategy
To eliminate local SSD wear and disk filling, use one of two configurations:

#### Strategy A1: Minimal VFS Cache with RAM-Disk Buffer
Mount an ephemeral in-memory RAM disk (e.g., 2GB APFS volume on macOS or `tmpfs` on Linux) to serve as rclone's temporary cache directory (`--cache-dir`).
- Cache size is capped at 1GB–2GB (`--vfs-cache-max-size 2G`).
- Chunks and temporary seeks buffer exclusively in system RAM.
- Physical SSD usage remains **0 bytes**.

Run the included mount script:
```bash
./cloud-integrations/rclone/rclone-cloud-mount.sh pcloud /Downloads /Volumes/Cloud-pcloud
```
With RAM disk enabled:
```bash
USE_RAMDISK=true RAMDISK_SIZE_MB=2048 ./cloud-integrations/rclone/rclone-cloud-mount.sh pcloud /Downloads
```

#### Strategy A2: Pure Streaming (`--vfs-cache-mode off`)
When using `--vfs-cache-mode off`:
- **In JDownloader**: You MUST enforce `Max Chunks per Download = 1` in the bottom-right connection toolbar. Downloads will be written as a single sequential stream.
- **In Downie**: Ensure conversion to MP4 is set to `None` in `Settings > Postprocessing` to avoid non-sequential ffmpeg remux seeking on the mounted drive.

---

## 4. Deep-Dive: Option B (Server-Side Remote Upload APIs)

### Overview
Certain cloud providers offer APIs where the cloud provider's servers directly fetch the remote URL. Data never passes through your local machine, consuming **zero local bandwidth** and **zero local disk storage**.

### Provider Capabilities:
1. **pCloud (`/downloadfile`)**:
   - Endpoint: `https://api.pcloud.com/downloadfile?access_token=<TOKEN>&url=<URL>&path=/Downloads`
   - Progress tracking: `https://api.pcloud.com/uploadprogress`
   - Excellent for direct video links, ISOs, archives, and public media URLs.
2. **Dropbox (`/2/files/save_url`)**:
   - Endpoint: `POST https://api.dropboxapi.com/2/files/save_url` with body `{"path": "/Downloads/file.ext", "url": "https://..."}`
   - Asynchronous job check: `POST https://api.dropboxapi.com/2/files/save_url/check_job_status` with `{"async_job_id": "<id>"}`
   - Timeout limitation: The URL download must complete within 15 minutes.
3. **Koofr**:
   - Koofr does not provide a server-side remote URL fetcher API. Use **Option A** (WebDAV/rclone mount) or **Option D** (streaming pipe).
4. **Mega**:
   - Mega features end-to-end client-side encryption. Because keys must be generated client-side, generic third-party URLs cannot be fetched directly by Mega servers without client encryption. Mega links (`mega.nz/file/...`) can be imported server-side, but standard web URLs require client-side streaming (Option A or Option D).

### Integration:
- In JDownloader: Use `cloud-integrations/jdownloader/event-scripter/RemoteUploadAPI.js`.
- In Downie: Use `cloud-integrations/downie/dci/pCloudDirectRemoteUpload.dci`.
- In CLI: Use `python3 cloud-integrations/streaming-bridge/cloud_stream_bridge.py remote-upload --provider pcloud ...`.

---

## 5. Deep-Dive: Option C (Downie Custom Integrations & Postprocessing)

### Overview
Downie offers two powerful integration points:

### 1. Custom Integrations (`.dci` Plist)
Downie executes JavaScript inside a headless WebKit browser instance. Custom `.dci` files can:
1. Extract media stream URLs, headers, and session cookies from complex pages.
2. Make asynchronous network calls via `XMLHttpRequest` or `fetch()` directly from WebKit.
3. Dispatch the extracted URL to the local `cloud_stream_bridge.py` daemon or a cloud API (Option B).
4. Hand Downie a 50-byte confirmation bookmark receipt (`data:text/plain,...`), signaling successful completion in Downie's UI while 0 bytes of video data are stored locally.

See:
- `CloudStreamExtractor.dci`
- `pCloudDirectRemoteUpload.dci`

### 2. Custom Postprocessing Shell Script
In `Downie > Settings > Postprocessing > Custom`:
- Downie passes:
  - `$1`: Path to the downloaded file.
  - `$2`: Path to the metadata JSON file.
- The script can immediately upload the file to cloud storage via `rclone copyto` and purge `$1` from disk immediately.
- To avoid physical SSD wear during the download phase, combine this with an in-memory RAM disk:
  ```bash
  ./cloud-integrations/downie/postprocessing/ramdisk-downloader.sh create 2048
  ```
  Set Downie's destination folder to `/Volumes/DownieRAMDisk`. Download buffers in RAM, runs postprocessing upload to cloud, and deletes from RAM disk.

---

## 6. Deep-Dive: Option D (In-Memory Streaming Pipelines)

### Overview
Streams data from the HTTP source directly into cloud storage using Unix pipes or in-memory socket buffers.

### 1. Single Direct Files (`rclone copyurl`)
```bash
rclone copyurl "https://example.com/large-file.zip" "pcloud:Downloads" --auto-filename --header-filename
```
- `rclone copyurl` downloads straight into cloud storage without creating a temporary local file.

### 2. Authenticated / Piped Streams (`curl | rclone rcat`)
```bash
curl -sL -b "cookie=val" -A "Mozilla/5.0" "https://example.com/stream.mp4" | rclone rcat "pcloud:Downloads/stream.mp4"
```

### 3. Fragmented HLS / DASH Streams (`ffmpeg | rclone rcat`)
Standard `ffmpeg` MP4 encoding fails when piped to standard output because MP4 muxing normally requires a seekable file. To stream HLS/DASH playlists (`.m3u8`) straight to cloud storage without saving chunks locally:
```bash
ffmpeg -y -i "https://example.com/playlist.m3u8" \
  -c copy \
  -f mp4 \
  -movflags frag_keyframe+empty_moov \
  - | rclone rcat "pcloud:Downloads/video.mp4"
```
The `-movflags frag_keyframe+empty_moov` flag enables fragmented MP4 output, allowing continuous streaming into stdout without disk seeks.

---

## 7. Step-by-Step Configuration Guides

### Downie (macOS) Setup

1. **Configure rclone**:
   - Run `rclone config` or populate `~/.config/rclone/rclone.conf` using `cloud-integrations/rclone/rclone.conf.template`.
2. **Mount Cloud Storage or Set Up RAM Disk**:
   - *Option 1 (Direct Mount)*: Run `./cloud-integrations/rclone/rclone-cloud-mount.sh pcloud /Downloads /Volumes/Cloud-pcloud`.
   - *Option 2 (RAM Disk + Postprocess)*: Run `./cloud-integrations/downie/postprocessing/ramdisk-downloader.sh create 2048`.
3. **Configure Downie Settings**:
   - Open **Downie > Settings > General**:
     - Set **Destination** to `/Volumes/Cloud-pcloud/Downloads` (or `/Volumes/DownieRAMDisk`).
   - Open **Downie > Settings > Postprocessing**:
     - Select **Custom**.
     - Paste or reference `cloud-integrations/downie/postprocessing/cloud-uploader.sh`.
     - In **Settings > Advanced**, enable **Save metadata as JSON** if you want titles, tags, and source URLs saved alongside the media.
4. **Automated URL Queuing**:
   - Dispatch downloads using the launcher:
     ```bash
     ./cloud-integrations/downie/automation/downie-cloud-launcher.sh "https://example.com/video" "/Volumes/Cloud-pcloud/Downloads" "custom"
     ```

---

### JDownloader 2 Setup

1. **Install Event Scripter Extension**:
   - Open JDownloader > **Settings** > **Extension Manager**.
   - Enable **Event Scripter**.
2. **Install Cloud Streaming Script**:
   - Go to **Settings** > **Event Scripter** > **Add**.
   - Set **Trigger** to `A Download started`.
   - Disable **Synchronous execution of script** (uncheck box).
   - Paste the contents of `cloud-integrations/jdownloader/event-scripter/DirectCloudStreamer.js`.
   - Adjust `CLOUD_REMOTE = "pcloud:Downloads"` and `RCLONE_PATH` to match your system.
3. **Configure Direct Mount / Folderwatch (Alternative)**:
   - If using a mounted cloud drive (`/Volumes/Cloud-pcloud`):
     - In JDownloader bottom toolbar, set **Max Chunks per Download** to `1`.
     - Go to **Settings** > **Packagizer** and add a rule setting the download folder to your cloud mount.
   - Alternatively, use `cloud-integrations/jdownloader/folderwatch/generate_crawljob.sh` to inject `.crawljob` files.

---

## 8. Verification & Diagnostics

To verify local tools and test cloud streaming:
```bash
# Run unit and integration tests
python3 cloud-integrations/streaming-bridge/test_bridge.py

# Test streaming directly to mock / cloud remote
python3 cloud-integrations/streaming-bridge/cloud_stream_bridge.py stream \
  --url "https://httpbin.org/robots.txt" \
  --remote "/tmp/mock-cloud" \
  --filename "robots.txt"

# Start local bridge daemon (persists token in ~/.config/cloud_stream_bridge/auth_token)
python3 cloud-integrations/streaming-bridge/cloud_stream_bridge.py daemon --port 8765 --token "YOUR_SECRET_TOKEN"
```
Check health and test streaming:
```bash
# Health check (unauthenticated)
curl http://127.0.0.1:8765/health

# Stream to cloud via authenticated endpoint
curl -X POST http://127.0.0.1:8765/stream \
  -H "Content-Type: application/json" \
  -H "X-Auth-Token: YOUR_SECRET_TOKEN" \
  -d '{"url":"https://example.com/video.mp4","remote":"pcloud:Downloads"}'
```
