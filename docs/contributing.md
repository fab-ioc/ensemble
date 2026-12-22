# Developing Ensemble

To use Ensemble, install the app from the [README](../README.md#install). This page is for working on Ensemble itself: running it from a clone, testing it, building the app and cutting a release. The [developer guide](developer.md) explains the code.

## Run it from a clone

You need Git, Python 3 (the release builds use 3.13) and at least one agent CLI (`claude` or `codex`), signed in. The scripts install the two Python packages the hub needs (`requirements.txt`) for your user when they are missing. The [front door](front-door.md), off by default, needs a few more (`requirements-front-door.txt`).

```sh
git clone https://github.com/fab-ioc/ensemble.git
cd ensemble
```

| System | Start | Check | Notes |
| --- | --- | --- | --- |
| Linux | `./install-systemd.sh` | `./install-systemd.sh status` | Runs the hub from this clone as the systemd user service `ensemble.service`; `./install-systemd.sh uninstall` removes it. |
| macOS (or Linux without systemd) | `./ensemble start` | `./ensemble status` | Also `stop`, `restart`, `logs`, `open`, `update`. |
| Windows PowerShell | `.\ensemble.ps1 start` | `.\ensemble.ps1 status` | Also `stop`, `restart`, `logs`, `open`, `doctor`. |

Then open `http://127.0.0.1:8765`. On Linux and macOS a hub run from a clone updates from Git: **Update now** in the dashboard, or `./ensemble update`, fetches the branch it follows and restarts the hub. It never downloads a release.

A clone and an installed app both use port 8765 and `~/.ensemble`. The Mac and Linux one-line installs find a hub run from a clone on that port and ask before replacing it (`ENSEMBLE_REPLACE_OLD_HUB=1` replaces it without asking); the data in `~/.ensemble` stays.

## Test

From the repository root:

```sh
python3 -m pytest -q tests -k "not _cdp"
```

Every test file starts with `import own_home`, so a run never touches your own hub. The `_cdp` tests drive a headless Chrome and skip without Node or Chrome. The [developer guide](developer.md#run-the-tests) says what the tests need and how to run one.

## Build the app

The release workflow builds the app with PyInstaller from `packaging/ensemble.spec`, the same way on every system:

```sh
python3 -m pip install pyinstaller==6.22.3 -r requirements.txt
pyinstaller --noconfirm packaging/ensemble.spec
```

The build lands in `dist/`: `dist/Ensemble/` on Windows and Linux, `dist/Ensemble.app` on macOS. Start it with `--background --port 8790` and a throwaway `HOME` to try it without touching a hub you use.

On Linux, `packaging/test-install-linux.sh <folder>` tests the one-line install end to end (install, update in place, a refused checksum, a rollback, another program on the port, uninstall). The folder holds `Ensemble-<version>-linux-x64.tar.gz` (`tar -C dist -czf … Ensemble`) and `install-linux.sh` with `@VERSION@` replaced. The test installs into the current account's home and needs a systemd user session, so run it as a throwaway user or in a container, never where a real Ensemble runs. `tests/release_update_e2e.py` tests **Update now** and its rollback between two builds.

## Cut a release

1. Set `VERSION` in `app_version.py` and write the release's lines under **In this release** in `packaging/release-notes.md`.
2. Merge into main, then push the tag `v<version>`.
3. `.github/workflows/release.yml` builds Windows, macOS and Linux, smoke-tests each build, tests the one-line installs and **Update now** (from the previous published release, and on Linux from a build of the same commit), and publishes the release with `SHA256SUMS.txt`.

The release carries each download under its versioned name, which the in-app update reads, and once more under a fixed name (`Ensemble-windows-x64-setup.exe`, `Ensemble-macos-universal.dmg`, `Ensemble-linux-x64.tar.gz`, `install-mac.sh`, `install-linux.sh`), which the README links as `releases/latest/download/<name>`. Run by hand (**Run workflow**), the workflow only builds: the files are the run's artifacts and nothing is published. A tag with `-rc` in it is published as a pre-release, which installed apps do not update to.
