// ==============================================================================
// DirectCloudStreamer.js - JDownloader 2 Event Scripter Integration
// ==============================================================================
// Trigger: "A Download started"
// Synchronous execution: OFF (disable checkbox in Event Scripter editor)
//
// How it works:
// 1. Catches a download right as it begins in JDownloader.
// 2. Extracts the resolved direct URL via link.getContentURL().
// 3. Spawns rclone copyurl asynchronously to stream the file directly from
//    the remote host into your cloud storage (pCloud, Koofr, Dropbox, Mega, etc.).
// 4. Immediately aborts / skips the download inside JDownloader so 0 bytes are
//    written to local disk.
// ==============================================================================

// Configuration
var CLOUD_REMOTE = "pcloud:Downloads"; // rclone remote name and path
var CUSTOM_RCLONE_BIN = null; // Set explicitly if not in standard PATHs
var NOTIFY_ON_DISPATCH = true;

(function() {
    // Only intercept active, un-skipped links
    if (!link || link.isSkipped() || link.isFinished()) {
        return;
    }

    // Check if this link was already offloaded to avoid duplicate triggers
    if (link.getProperty("cloud_offloaded")) {
        return;
    }

    // Resolve URL with correct JDownloader API casing
    var downloadURL = null;
    if (link.getContentURL) downloadURL = link.getContentURL();
    if (!downloadURL && link.getUrl) downloadURL = link.getUrl();
    if (!downloadURL && link.getPluginURL) downloadURL = link.getPluginURL();
    if (!downloadURL && link.getContentUrl) downloadURL = link.getContentUrl();

    function sanitizeFilename(name) {
        var str = String(name || "").trim();
        if (!str) return "download.bin";
        var clean = str.replace(/\\/g, "/");
        clean = clean.substring(clean.lastIndexOf("/") + 1);
        while (clean.indexOf("..") !== -1) {
            clean = clean.replace(/\.\./g, "");
        }
        clean = clean.replace(/[/\\:*?"<>|]/g, "_").trim();
        clean = clean.replace(/^\.+/, "");
        return clean.length > 0 ? clean : "download.bin";
    }

    var safeFileName = sanitizeFilename(link.getName());

    if (!downloadURL || downloadURL.indexOf("http") !== 0) {
        log("[DirectCloudStreamer] Invalid download URL, letting JDownloader handle locally: " + downloadURL);
        return;
    }

    log("[DirectCloudStreamer] Intercepting: " + safeFileName + " (" + downloadURL + ")");

    // Mark as offloaded to prevent recursion
    link.setProperty("cloud_offloaded", true);
    link.setComment("Streamed to " + CLOUD_REMOTE + " via rclone copyurl");

    // Abort local download to protect local disk
    link.abort();
    link.setSkipped(true);

    // Resolve rclone executable path
    function resolveRClone() {
        if (CUSTOM_RCLONE_BIN) return CUSTOM_RCLONE_BIN;
        var candidates = ["/opt/homebrew/bin/rclone", "/usr/local/bin/rclone", "/usr/bin/rclone"];
        for (var i = 0; i < candidates.length; i++) {
            try {
                if (getPath(candidates[i]).exists()) return candidates[i];
            } catch(e) {}
        }
        return "rclone";
    }

    var rcloneExecutable = resolveRClone();

    // Prepare rclone command arguments:
    // Destination is strictly sanitized and omits --header-filename to prevent server header override
    var targetDestination = CLOUD_REMOTE.replace(/\/+$/, "") + "/" + safeFileName;

    log("[DirectCloudStreamer] Spawning " + rcloneExecutable + " copyurl -> " + targetDestination);

    callAsync(function(exitCode, stdOut, errOut) {
        if (exitCode === 0) {
            log("[DirectCloudStreamer] Successfully streamed " + safeFileName + " to " + CLOUD_REMOTE);
        } else {
            log("[DirectCloudStreamer] Error streaming " + safeFileName + " (exit code " + exitCode + "): " + errOut);
            // Re-enable in JDownloader if cloud offload failed
            link.setSkipped(false);
            link.setProperty("cloud_offloaded", false);
            link.setComment("Cloud stream failed (code " + exitCode + "), restored for local retry");
        }
    }, rcloneExecutable, "copyurl", downloadURL, targetDestination);

    if (NOTIFY_ON_DISPATCH) {
        log("[DirectCloudStreamer] Dispatched " + safeFileName + " to cloud streaming!");
    }
})();
