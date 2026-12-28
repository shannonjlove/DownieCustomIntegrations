// ==============================================================================
// RemoteUploadAPI.js - JDownloader 2 Event Scripter: Server-Side Cloud Upload
// ==============================================================================
// Trigger: "A Download started" or "Link Added / Linkgrabber"
// Synchronous execution: OFF
//
// How it works:
// 1. Intercepts the link.
// 2. Invokes the cloud provider's server-side remote upload API directly:
//    - pCloud: https://api.pcloud.com/downloadfile?access_token=...&url=...
//    - Dropbox: https://api.dropboxapi.com/2/files/save_url
// 3. The cloud provider's data centers fetch the file directly from the link.
// 4. Zero bandwidth and zero bytes stored on your local machine!
// 5. Marks the link skipped/completed in JDownloader.
// ==============================================================================

// Configuration: choose 'pcloud' or 'dropbox'
var PROVIDER = "pcloud";

// pCloud settings
var PCLOUD_TOKEN = "YOUR_PCLOUD_ACCESS_TOKEN";
var PCLOUD_FOLDER_PATH = "/Downloads";
var PCLOUD_API_HOST = "api.pcloud.com"; // or "eapi.pcloud.com" for European data center

// Dropbox settings
var DROPBOX_TOKEN = "YOUR_DROPBOX_ACCESS_TOKEN";
var DROPBOX_FOLDER_PATH = "/Downloads";

(function() {
    if (!link || link.isSkipped() || link.isFinished()) {
        return;
    }

    if (link.getProperty("cloud_api_queued")) {
        return;
    }

    if (PROVIDER !== "pcloud" && PROVIDER !== "dropbox") {
        log("[RemoteUploadAPI] Unsupported or unconfigured provider: " + PROVIDER);
        return;
    }

    // Resolve URL with correct JDownloader API casing
    var downloadURL = null;
    if (link.getContentURL) downloadURL = link.getContentURL();
    if (!downloadURL && link.getUrl) downloadURL = link.getUrl();
    if (!downloadURL && link.getPluginURL) downloadURL = link.getPluginURL();
    if (!downloadURL && link.getContentUrl) downloadURL = link.getContentUrl();

    var fileName = link.getName();

    if (!downloadURL || downloadURL.indexOf("http") !== 0) {
        return;
    }

    log("[RemoteUploadAPI] Offloading " + fileName + " via " + PROVIDER + " API...");

    // Mark link to prevent duplicate calls
    link.setProperty("cloud_api_queued", true);
    link.abort();
    link.setSkipped(true);

    if (PROVIDER === "pcloud") {
        uploadViaPCloud(downloadURL, fileName);
    } else if (PROVIDER === "dropbox") {
        uploadViaDropbox(downloadURL, fileName);
    }

    function uploadViaPCloud(url, name) {
        var endpoint = "https://" + PCLOUD_API_HOST + "/downloadfile" +
            "?access_token=" + encodeURIComponent(PCLOUD_TOKEN) +
            "&url=" + encodeURIComponent(url) +
            "&path=" + encodeURIComponent(PCLOUD_FOLDER_PATH) +
            "&target=" + encodeURIComponent(name);

        try {
            var responseText = getPage(endpoint);
            var res = JSON.parse(responseText);
            if (res.result === 0) {
                log("[RemoteUploadAPI] pCloud accepted remote upload for " + name);
                link.setComment("Remote upload queued on pCloud servers (result: 0)");
            } else {
                log("[RemoteUploadAPI] pCloud error: " + responseText);
                link.setComment("pCloud API error code: " + res.result);
                link.setSkipped(false);
                link.setProperty("cloud_api_queued", false);
            }
        } catch (e) {
            log("[RemoteUploadAPI] Exception calling pCloud API: " + e.message);
            link.setSkipped(false);
            link.setProperty("cloud_api_queued", false);
        }
    }

    function uploadViaDropbox(url, name) {
        var endpoint = "https://api.dropboxapi.com/2/files/save_url";
        var destPath = DROPBOX_FOLDER_PATH + "/" + name;
        var postData = JSON.stringify({
            "path": destPath,
            "url": url
        });

        // Use callAsync with curl --fail to detect HTTP 4xx/5xx errors
        callAsync(function(exitCode, stdOut, errOut) {
            if (exitCode === 0) {
                try {
                    var parsed = JSON.parse(stdOut);
                    if (parsed.error || parsed.error_summary) {
                        log("[RemoteUploadAPI] Dropbox API error: " + stdOut);
                        link.setComment("Dropbox error: " + (parsed.error_summary || "Unknown error"));
                        link.setSkipped(false);
                        link.setProperty("cloud_api_queued", false);
                        return;
                    }
                    log("[RemoteUploadAPI] Dropbox save_url response: " + stdOut);
                    link.setComment("Remote upload queued on Dropbox: " + destPath);
                } catch(e) {
                    log("[RemoteUploadAPI] Invalid JSON response from Dropbox: " + stdOut);
                    link.setSkipped(false);
                    link.setProperty("cloud_api_queued", false);
                }
            } else {
                log("[RemoteUploadAPI] Dropbox HTTP/curl error (code " + exitCode + "): " + errOut);
                link.setComment("Dropbox request failed (HTTP error/code " + exitCode + ")");
                link.setSkipped(false);
                link.setProperty("cloud_api_queued", false);
            }
        }, "curl", "-sS", "--fail", "-X", "POST", endpoint,
           "-H", "Authorization: Bearer " + DROPBOX_TOKEN,
           "-H", "Content-Type: application/json",
           "-d", postData);
    }
})();
