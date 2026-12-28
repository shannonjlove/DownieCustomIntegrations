// ==============================================================================
// DirectCloudStreamer.js - JDownloader 2 Event Scripter Integration
// ==============================================================================
// Trigger: "A Download started"
// Synchronous execution: OFF (disable checkbox in Event Scripter editor)
//
// How it works:
// 1. Catches a download right as it begins in JDownloader.
// 2. Extracts the resolved direct URL (link.getUrl() / link.getContentUrl()).
// 3. Spawns rclone copyurl asynchronously to stream the file directly from
//    the remote host into your cloud storage (pCloud, Koofr, Dropbox, Mega, etc.).
// 4. Immediately aborts / skips the download inside JDownloader so 0 bytes are
//    written to local disk.
// ==============================================================================

// Configuration
var CLOUD_REMOTE = "pcloud:Downloads"; // rclone remote name and path
var RCLONE_PATH = "/usr/local/bin/rclone"; // adjust if /opt/homebrew/bin/rclone or /usr/bin/rclone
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

    var downloadURL = link.getContentUrl() || link.getUrl() || link.getPluginUrl();
    var fileName = link.getName();
    var packageName = package.getName();

    if (!downloadURL || downloadURL.indexOf("http") !== 0) {
        log("[DirectCloudStreamer] Invalid download URL, letting JDownloader handle locally: " + downloadURL);
        return;
    }

    log("[DirectCloudStreamer] Intercepting: " + fileName + " (" + downloadURL + ")");

    // Mark as offloaded to prevent recursion
    link.setProperty("cloud_offloaded", true);
    link.setComment("Streamed to " + CLOUD_REMOTE + " via rclone copyurl");

    // Abort local download to protect local disk
    link.abort();
    link.setSkipped(true);

    // Prepare rclone command arguments:
    // rclone copyurl <URL> <REMOTE_PATH>/<FILENAME>
    var targetDestination = CLOUD_REMOTE + "/" + fileName;

    log("[DirectCloudStreamer] Spawning rclone copyurl -> " + targetDestination);

    callAsync(function(exitCode, stdOut, errOut) {
        if (exitCode === 0) {
            log("[DirectCloudStreamer] Successfully streamed " + fileName + " to " + CLOUD_REMOTE);
        } else {
            log("[DirectCloudStreamer] Error streaming " + fileName + ": " + errOut);
            // Re-enable in JDownloader if cloud offload failed
            link.setSkipped(false);
            link.setProperty("cloud_offloaded", false);
            link.setComment("Cloud stream failed (code " + exitCode + "), restored for local retry");
        }
    }, RCLONE_PATH, "copyurl", downloadURL, targetDestination, "--auto-filename", "--header-filename");

    if (NOTIFY_ON_DISPATCH) {
        log("[DirectCloudStreamer] Dispatched " + fileName + " to cloud streaming!");
    }
})();
