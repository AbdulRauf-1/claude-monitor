Claude usage agent
==================

Sends this computer's Claude Code token usage to your Claude usage monitor
(the "server" in config.json) every minute, so it shows up in the app next to
your other devices.

It reads only token counts, models and times from Claude Code's transcripts
(~/.claude/projects) and the Claude desktop app's own record of the account's
weekly and 5-hour %. No prompts, replies, code or file contents ever leave the
machine, and it never reads Claude's sign-in.

Requirements: Python 3.8 or newer, and Claude Code used on this computer.


Install
-------

1. Unzip this folder somewhere permanent, e.g.
     Windows:      %USERPROFILE%\claude-usage-agent
     macOS/Linux:  ~/claude-usage-agent
   The scheduled job runs from here, so don't move or delete it afterwards.

2. Check config.json: "server" is your monitor's address and "token" its
   ingest token (your admin fills these in before sending the package).

3. Run the installer for your system.

   Windows (PowerShell, inside the folder):
     powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -Label "work-laptop"

   macOS / Linux (Terminal, inside the folder):
     sh install-mac-linux.sh work-laptop

   The label is the name shown in the app (for example the person's full
   name). Leave it out to use the computer's hostname.

The installer uploads this device's Claude Code history once, schedules a run
every minute, and sets Claude Code's status line so the account's plan limits
(weekly and 5-hour %) are recorded when Claude Code runs in a terminal. If you
already had a custom status line, it keeps working. Open the app and the device
appears under its Claude account.

Switching accounts is handled: every message is credited to the account
signed in when it was sent, so each account shows this device's share.


Important
---------

- config.json contains the server's access token. Only copy this folder to
  your own devices, and don't post or share it.
- The "state" folder (created on first run) holds this device's identity.
  Never copy it from one computer to another, or the two machines get
  merged into one device in the app.


Updates
-------

New versions install by themselves when the server publishes one signed with
the monitor's release key (checked against their fingerprint and signature,
tested, and rolled back if they don't start). To update by hand instead:

  Windows:      double-click Update.cmd in this folder
  macOS/Linux:  sh update.sh   (in this folder)

Your config.json and the state folder (history, device identity) are kept.
If the new version fails its checks, nothing is changed. (To turn automatic
updates off, add "auto_update": false to config.json.)


Remove
------

Windows:      Unregister-ScheduledTask -TaskName "Claude usage shipper" -Confirm:$false
              python agent\setup_statusline.py uninstall
macOS/Linux:  crontab -l | grep -v '# claude-usage-agent$' | crontab -
              python3 agent/setup_statusline.py uninstall

Run the second line inside the folder; it puts back any status line you had.
Then delete the folder.
