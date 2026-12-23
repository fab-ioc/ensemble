## In this release

- **Your own Claude and Codex conversations stay in the list:** a task or a PO in the same folder no longer hides them, a Codex conversation is no longer replaced by its sub-agents, and a draft task can no longer take one over.
- **Faster and lighter:** the board and open chats listen for changes instead of asking every few seconds, busy chats no longer hold up the rest, and memory is kept in check on a hub that runs for days.
- **See what a task is doing:** its chat and the lists say what it does now and what comes next.
- Tables in a chat read well on a phone, and the PO's messages land in the right thread.
- The hourly backup recovers by itself, and says so when it keeps failing. A message sent after a dropped connection is sent again at once.
- **Linux:** Start at sign-in works on an install from the download.

## Install

**Windows 10 or 11:** download `Ensemble-@VERSION@-windows-x64-setup.exe` and run it. It installs for you only, without administrator rights. If Windows says "Windows protected your PC", click **More info**, then **Run anyway**.

**macOS 11 or newer (Apple silicon and Intel):** paste this in Terminal:

```sh
curl -fsSL https://github.com/fab-ioc/ensemble/releases/latest/download/install-mac.sh | sh
```

It downloads `Ensemble-@VERSION@-macos-universal.zip`, checks it against `SHA256SUMS.txt` and the app's own signature, puts Ensemble in `/Applications` (or `~/Applications`), opens it and waits until the dashboard answers, or prints why not and the end of the log. macOS does not block an app installed this way. Run it again to update in place. If an older Ensemble hub (one run from a clone) holds port 8765, the install asks before stopping it (`| ENSEMBLE_REPLACE_OLD_HUB=1 sh` stops it without asking); it never stops another program.

**The disk image** (`Ensemble-@VERSION@-macos-universal.dmg`) works too, but the app has no Apple developer signature, so macOS blocks the first open and right-click › Open is not enough on macOS 15 or later:

- **macOS 14:** open Ensemble once and close the message; then System Settings › **Privacy & Security** › **Open Anyway**, enter your password, and click **Open**.
- **macOS 15 and 26:** open Ensemble once and click **Done** on "Apple could not verify Ensemble is free of malware"; then System Settings › **Privacy & Security** › **Open Anyway** (there for about an hour after the try), enter your password, and click **Open Anyway**.
- **Any version, in Terminal:** `xattr -dr com.apple.quarantine /Applications/Ensemble.app`, then open it.

**Linux (x86_64, with systemd):** paste this in a terminal:

```sh
curl -fsSL https://github.com/fab-ioc/ensemble/releases/latest/download/install-linux.sh | sh
```

It downloads `Ensemble-@VERSION@-linux-x64.tar.gz`, checks it against `SHA256SUMS.txt`, installs it in `~/.local/share/ensemble`, starts it as the systemd user service `ensemble.service`, adds the `ensemble` command in `~/.local/bin` (`ensemble help`) and opens the dashboard, or prints why not and the end of the log. Run it again to update in place. If an older Ensemble hub (one run from a clone) holds port 8765, the install asks before replacing it (`| ENSEMBLE_REPLACE_OLD_HUB=1 sh` replaces it without asking); it never stops another program.

Already installed? Ensemble offers **Update now** in the dashboard.

`SHA256SUMS.txt` lists the SHA-256 of each download.
