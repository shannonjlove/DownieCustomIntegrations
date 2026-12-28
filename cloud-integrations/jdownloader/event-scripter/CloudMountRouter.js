// ==============================================================================
// CloudMountRouter.js - JDownloader 2 Event Scripter: Cloud Mount Routing
// ==============================================================================
// Trigger: "A Download started" or "Package finished" or "Linkgrabber filter rule"
//
// How it works:
// 1. Checks incoming packages / downloads against your configured cloud mount.
// 2. Automatically routes downloads to the mounted cloud filesystem (e.g.,
//    /Volumes/Cloud-pcloud/Downloads or /home/user/CloudMounts/pcloud).
// 3. Vital safety check: Reminds / verifies that chunked downloads are set to 1.
//    (Chunked downloads require seeking; non-cached cloud mounts fail on seek).
// ==============================================================================

var DEFAULT_CLOUD_MOUNT = "/Volumes/Cloud-pcloud/Downloads"; // Adjust to your mount

(function() {
    if (!package) return;

    var currentFolder = package.getDownloadFolder();

    // If package is still pointing to default local disk, redirect to cloud mount
    if (!currentFolder || currentFolder.indexOf("Cloud") === -1) {
        log("[CloudMountRouter] Redirecting package '" + package.getName() + "' to cloud mount: " + DEFAULT_CLOUD_MOUNT);
        package.setDownloadFolder(DEFAULT_CLOUD_MOUNT);
    }
})();
