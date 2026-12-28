-- ==============================================================================
-- downie-applescript-helper.applescript
-- AppleScript for controlling Downie 4 to direct downloads to cloud targets
-- ==============================================================================

on run argv
	if (count of argv) < 1 then
		return "Usage: osascript downie-applescript-helper.applescript <URL> [cloud_destination_path]"
	end if
	
	set targetURL to item 1 of argv
	set cloudDestination to "/Volumes/Cloud-pcloud/Downloads"
	if (count of argv) ≥ 2 then
		set cloudDestination to item 2 of argv
	end if
	
	-- URL encode helper
	set encodedURL to do shell script "python3 -c \"import urllib.parse, sys; print(urllib.parse.quote(sys.argv[1], safe=''))\" " & quoted form of targetURL
	set encodedDest to do shell script "python3 -c \"import urllib.parse, sys; print(urllib.parse.quote(sys.argv[1], safe=''))\" " & quoted form of cloudDestination
	
	-- Downie URL scheme: destination folder override
	set downieURI to "downie://XUOpenURL?url=" & encodedURL & "&destination=" & encodedDest
	
	tell application "Downie 4"
		activate
		open location downieURI
	end tell
	
	return "Queued " & targetURL & " to Downie with destination " & cloudDestination
end run
