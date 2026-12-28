// ==============================================================================
// CloudMountRouter.js - JDownloader 2 Event Scripter: Cloud Mount Routing
// ==============================================================================
// Trigger: "A Download started" or "Package finished" or "Linkgrabber filter rule"
//
// How it works:
// 1. Checks incoming packages / downloads against your configured cloud mount.
// 2. Automatically routes downloads to the mounted cloud filesystem (e.g.,
//    /Volumes/Cloud-pcloud/Downloads or /home/user/CloudMounts/pcloud).
// 3. Vital safety check: Enforces single-connection/single-chunk (chunks = 1)
//    to ensure sequential writes without seeking errors on non-cached cloud mounts.
// ==============================================================================

var DEFAULT_CLOUD_MOUNT = "/Volumes/Cloud-pcloud/Downloads"; // Adjust to your mount

function isCloudMountedPath(folder) {
    if (!folder) return false;
    var normalized = folder.replace(/\\/g, "/");
    return normalized.indexOf(DEFAULT_CLOUD_MOUNT) === 0 ||
           normalized.indexOf("/Volumes/Cloud-") === 0 ||
           normalized.indexOf("/Volumes/DownieRAMDisk") === 0 ||
           normalized.indexOf("/mnt/cloud-") === 0;
}

(function() {
    if (!package) return;

    var currentFolder = package.getDownloadFolder();

    // If package is still pointing to default local disk, redirect to cloud mount
    if (!isCloudMountedPath(currentFolder)) {
        log("[CloudMountRouter] Redirecting package '" + package.getName() + "' to cloud mount: " + DEFAULT_CLOUD_MOUNT);
        package.setDownloadFolder(DEFAULT_CLOUD_MOUNT);
    }

    // Enforce 1 chunk per download to guarantee sequential write on cloud mounts
    try {
        if (typeof link !== "undefined" && link && link.setChunks) {
            link.setChunks(1);
        }
        if (package.getDownloadLinks) {
            var links = package.getDownloadLinks();
            for (var i = 0; i < links.length; i++) {
                if (links[i].setChunks) links[i].setChunks(1);
            }
        }
    } catch(e) {
        log("[CloudMountRouter] Note: Unable to set chunk count dynamically (" + e.message + "). Please verify Max Chunks = 1 in toolbar.");
    }
})();
