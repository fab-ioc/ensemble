#!/bin/sh
# Installs (or updates) Ensemble on Linux (x86_64) from a GitHub release:
#
#   curl -fsSL https://github.com/fab-ioc/ensemble/releases/latest/download/install-linux.sh | sh
#
# No sudo, no git, no Python: it downloads the release tarball over https,
# checks it against the release's SHA256SUMS.txt, puts the app in
# ~/.local/share/ensemble/app, a launcher in ~/.local/bin/ensemble and a
# systemd user service (ensemble.service) that starts the hub at sign-in, then
# starts it and waits until it answers. Run again, it replaces the installed
# app with this release in place (your boards, projects and settings in
# ~/.ensemble are kept), and puts the previous one back if the new one does
# not start. Without a systemd user session (WSL without systemd, a
# container) the app and launcher are installed and `ensemble` starts the hub.
#
# The release workflow writes its version in place of @VERSION@.
#   ENSEMBLE_RELEASE_URL  where the release files are (default: the GitHub
#                         release of that version; the workflow's own test
#                         points it at a local folder)
#   ENSEMBLE_INSTALL_DIR  the folder to install into (default
#                         ~/.local/share/ensemble)
#   ENSEMBLE_BIN_DIR      where the `ensemble` launcher goes (~/.local/bin)
#   ENSEMBLE_PORT         the dashboard's port (8765)
#   ENSEMBLE_NO_OPEN=1    do not open the browser at the end
#   ENSEMBLE_NO_SERVICE=1 no systemd service: the launcher starts the hub
#   ENSEMBLE_REPLACE_OLD_HUB=1  an Ensemble hub run another way (from a source
#                         checkout's install-systemd.sh, say) is stopped and
#                         its service replaced without asking
#   ENSEMBLE_WAIT_SECONDS how long to wait for the hub to answer (default 60)
#
# Everything runs inside main, called on the last line: a download cut short
# defines at most part of a function and runs nothing.
main() {
set -eu

VERSION="@VERSION@"
REPO="fab-ioc/ensemble"
TARBALL="Ensemble-$VERSION-linux-x64.tar.gz"
SUMS="SHA256SUMS.txt"
UNIT="ensemble.service"

say() { printf '%s\n' "$*"; }
die() { printf 'Ensemble install: %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Linux" ] || die "this installs the Linux app; on a Mac use install-mac.sh, on Windows the setup .exe from the release page"
case "$(uname -m)" in
  x86_64|amd64) ;;
  *) die "there is no Linux build for $(uname -m) yet; run Ensemble from source (docs/contributing.md)" ;;
esac
case "$VERSION" in @*) die "this copy of the script has no version; use the one attached to a release" ;; esac
for tool in curl tar sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is needed and is not installed"
done

if [ -n "${ENSEMBLE_RELEASE_URL:-}" ]; then
  BASE="${ENSEMBLE_RELEASE_URL%/}"
  PROTO="=https,http,file"
else
  BASE="https://github.com/$REPO/releases/download/v$VERSION"
  PROTO="=https"
fi

PREFIX="${ENSEMBLE_INSTALL_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/ensemble}"
APPDIR="$PREFIX/app"
EXE="$APPDIR/Ensemble"
BINDIR="${ENSEMBLE_BIN_DIR:-$HOME/.local/bin}"
LAUNCHER="$BINDIR/ensemble"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_FILE="$UNIT_DIR/$UNIT"
PORT="${ENSEMBLE_PORT:-8765}"
LOG="$HOME/.ensemble/logs/ensemble.log"
WAIT="${ENSEMBLE_WAIT_SECONDS:-60}"
URL="http://127.0.0.1:$PORT/"

# A systemd user session to run the service in, unless told not to.
use_systemd=
if [ "${ENSEMBLE_NO_SERVICE:-}" != 1 ] && command -v systemctl >/dev/null 2>&1 \
   && systemctl --user show-environment >/dev/null 2>&1; then
  use_systemd=1
fi

TMP=$(mktemp -d "${TMPDIR:-/tmp}/ensemble-install.XXXXXX")
NEW="$PREFIX/.app.new.$$"
OLD="$PREFIX/.app.old.$$"
UNIT_OLD="$TMP/unit.old"
moved_old= placed= unit_written= unit_was_enabled= launcher_new= new_pid= finished=
# How the hub that was running is started again if the install fails: unit
# (its systemd service), program (this app, run by the launcher), other (a hub
# stopped through its own API, which only its owner can start again).
was_running=

# The service, started (or restarted) the way the install leaves it. A first
# install starts at sign-in; an install over a unit keeps its choice (Settings'
# Start at sign-in disables the unit, and a re-install does not undo that).
start_service() {
  systemctl --user daemon-reload || return 1
  if [ ! -f "$UNIT_OLD" ] || [ -n "$unit_was_enabled" ]; then
    systemctl --user enable "$UNIT" >/dev/null 2>&1 || return 1
  fi
  systemctl --user restart "$UNIT"
}

# On any failure before the install is finished, whatever it had changed is put
# back: the new app leaves APPDIR, the previous one (if any) returns there, the
# previous unit file too and, if a hub was running, it is started again.
on_exit() {
  rc=$?
  if [ "$rc" -ne 0 ] && [ -z "$finished" ]; then
    if [ -n "$use_systemd" ] && [ -n "$placed" ]; then
      systemctl --user stop "$UNIT" >/dev/null 2>&1 || true
    fi
    # The new app started without the service: stopped before its folder goes.
    if [ -n "$new_pid" ]; then
      kill "$new_pid" 2>/dev/null || true
      i=0
      while kill -0 "$new_pid" 2>/dev/null && [ $i -lt 15 ]; do sleep 1; i=$((i + 1)); done
      kill -9 "$new_pid" 2>/dev/null || true
    fi
    if [ -n "$placed" ] && [ -e "$APPDIR" ]; then
      rm -rf "$APPDIR"
    fi
    if [ -n "$moved_old" ] && [ -e "$OLD" ]; then
      mv "$OLD" "$APPDIR" || echo "Ensemble install: the previous app is in $OLD" >&2
    fi
    if [ -n "$launcher_new" ]; then rm -f "$LAUNCHER"; fi
    if [ -n "$unit_written" ]; then
      # The enable link a first install made goes too (while the unit file
      # that names it is still there).
      if [ -z "$unit_was_enabled" ]; then systemctl --user disable "$UNIT" >/dev/null 2>&1 || true; fi
      if [ -f "$UNIT_OLD" ]; then cp "$UNIT_OLD" "$UNIT_FILE"; else rm -f "$UNIT_FILE"; fi
      systemctl --user daemon-reload >/dev/null 2>&1 || true
    fi
    case "$was_running" in
      unit)
        if [ -f "$UNIT_FILE" ] && systemctl --user start "$UNIT" >/dev/null 2>&1; then
          echo "Ensemble install: the previous Ensemble was started again" >&2
        else
          echo "Ensemble install: could not start the previous Ensemble: systemctl --user start $UNIT" >&2
        fi ;;
      program)
        if [ -x "$EXE" ]; then
          mkdir -p "$(dirname "$LOG")"
          nohup "$EXE" --port "$PORT" --background >/dev/null 2>&1 &
          echo "Ensemble install: the previous Ensemble was started again" >&2
        else
          echo "Ensemble install: could not start the previous Ensemble: $EXE is missing" >&2
        fi ;;
      other)
        echo "Ensemble install: the Ensemble hub that was running was stopped; start it again the way you started it" >&2 ;;
    esac
  fi
  rm -rf "$NEW" "$TMP"
  if [ -n "$finished" ] && [ -e "$OLD" ]; then rm -rf "$OLD"; fi
}
trap on_exit EXIT
trap 'exit 1' HUP INT TERM

fetch() { curl -fsSL --proto "$PROTO" --retry 3 -o "$2" "$BASE/$1" || die "could not download $BASE/$1"; }

say "Downloading Ensemble $VERSION ..."
fetch "$SUMS" "$TMP/$SUMS"
fetch "$TARBALL" "$TMP/$TARBALL"

expected=$(awk -v f="$TARBALL" '{n=$2; sub(/^\*/, "", n)} n == f {print $1; exit}' "$TMP/$SUMS")
[ -n "$expected" ] || die "$TARBALL is not listed in $SUMS; not installed"
actual=$(sha256sum "$TMP/$TARBALL" | awk '{print $1}')
[ "$actual" = "$expected" ] || die "the checksum of $TARBALL does not match $SUMS; not installed"

# The copy goes next to the target first, so the swap is two renames, and it is
# checked there before anything running is stopped.
mkdir -p "$PREFIX"
rm -rf "$NEW"
mkdir "$NEW"
tar -xzf "$TMP/$TARBALL" -C "$NEW" --no-same-owner || die "could not unpack $TARBALL"
[ -x "$NEW/Ensemble/Ensemble" ] || die "no Ensemble program in $TARBALL"
NEW_EXE="$NEW/Ensemble/Ensemble"
"$NEW_EXE" --run restart_guard --help >/dev/null 2>&1 \
  || die "the downloaded app does not run on this system; nothing was changed"

# What runs on the port now. The new app tells: free, an Ensemble hub (and its
# version), or another program, which is never stopped.
port_status() { "$NEW_EXE" --port-status --port "$PORT" 2>/dev/null || true; }
field() { printf '%s\n' "$2" | sed -n "s/^$1=//p"; }

# The installed unit, if any, and whether it runs this app or something else
# (a source checkout's hub, set up by its install-systemd.sh).
unit_is_ours() { [ -f "$UNIT_FILE" ] && grep -qF "ExecStart=\"$EXE\"" "$UNIT_FILE"; }
unit_active() { [ -n "$use_systemd" ] && systemctl --user is-active --quiet "$UNIT"; }

ask_replace() {
  answer=
  if [ "${ENSEMBLE_REPLACE_OLD_HUB:-}" = 1 ]; then
    answer=y
  elif ( : </dev/tty ) 2>/dev/null; then
    printf '%s [y/N] ' "$1" >/dev/tty
    read -r answer </dev/tty || answer=
  fi
  case "$answer" in
    y|Y|yes|YES|Yes) return 0 ;;
  esac
  die "nothing was changed. To let the install stop it, run:
  curl -fsSL https://github.com/$REPO/releases/latest/download/install-linux.sh | ENSEMBLE_REPLACE_OLD_HUB=1 sh"
}

if [ -n "$use_systemd" ] && [ -f "$UNIT_FILE" ] && ! unit_is_ours; then
  say "$UNIT_FILE runs another Ensemble hub (from a source checkout, say)."
  ask_replace "Stop it and replace its service with Ensemble $VERSION? (Your boards and settings are kept.)"
  if unit_active; then
    say "Stopping it ..."
    systemctl --user stop "$UNIT" || die "could not stop $UNIT; nothing was changed"
    was_running=unit
  fi
fi

# A project's long-running process in the service's cgroup (a dev server an
# agent started) is moved out of it before the service stops, as the hub's own
# restart does; one that cannot be stops the install.
if unit_active && unit_is_ours; then
  say "Stopping the running Ensemble ..."
  if [ -x "$EXE" ] && ! "$EXE" --run restart_guard --unit "$UNIT" --what "the update" >"$TMP/guard" 2>&1; then
    sed 's/^/  /' "$TMP/guard" >&2
    die "a project's long-running process above would stop with Ensemble; stop it first. Nothing was changed"
  fi
  systemctl --user stop "$UNIT" || die "could not stop $UNIT; nothing was changed"
  was_running=unit
fi

# A hub this app runs without the service (started by the launcher), or any
# Ensemble hub still on the port.
st=$(port_status)
case "$(field state "$st")" in
  free|"") ;;
  other) die "$(field message "$st")" ;;
  *)
    pid=$(field pid "$st")
    exe_of_pid=
    [ -n "$pid" ] && exe_of_pid=$(readlink "/proc/$pid/exe" 2>/dev/null || true)
    if [ -n "$pid" ] && [ "$exe_of_pid" = "$EXE" ]; then
      # This app, started by the launcher without the service.
      say "Stopping the running Ensemble ..."
      kill "$pid" 2>/dev/null || true
      stopped=program
    else
      say "$(field message "$st")"
      ask_replace "Stop that hub and start Ensemble $VERSION in its place?"
      "$NEW_EXE" --stop-old-hub --port "$PORT" 2>&1 | sed 's/^/  /' || true
      stopped=other
    fi
    i=0
    while [ "$(field state "$(port_status)")" != free ] && [ $i -lt 30 ]; do sleep 1; i=$((i + 1)); done
    [ "$(field state "$(port_status)")" = free ] || die "the running Ensemble hub did not stop; nothing was changed"
    # A hub stopped above under the unit stays one to start through the unit.
    [ -n "$was_running" ] || was_running=$stopped
    ;;
esac

# The swap.
if [ -e "$APPDIR" ]; then
  mv "$APPDIR" "$OLD" || die "could not move the old $APPDIR aside; nothing was changed"
  moved_old=1
fi
mv "$NEW/Ensemble" "$APPDIR" || die "could not put the new app in $APPDIR; nothing was changed"
placed=1

# The launcher: `ensemble` opens the dashboard (starting the hub first if it is
# not running); `ensemble help` lists the rest.
mkdir -p "$BINDIR"
cat >"$TMP/launcher" <<LAUNCHER
#!/bin/sh
# Ensemble's launcher, written by install-linux.sh. Run \`ensemble help\`.
set -eu
EXE="$EXE"
UNIT="$UNIT"
PORT="\${ENSEMBLE_PORT:-$PORT}"
URL="http://127.0.0.1:\$PORT/"
LOG="\$HOME/.ensemble/logs/ensemble.log"
REPO="$REPO"
UNIT_FILE="$UNIT_FILE"
LAUNCHER="$LAUNCHER"
PREFIX="$PREFIX"

has_unit() { [ -f "\$UNIT_FILE" ] && command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; }
serving() { curl -fs --max-time 2 "\${URL}api/version" >/dev/null 2>&1; }
guard() { "\$EXE" --run restart_guard --unit "\$UNIT" --what "\$1"; }
start() {
  if has_unit; then
    systemctl --user start "\$UNIT"
  else
    mkdir -p "\$(dirname "\$LOG")"
    nohup "\$EXE" --port "\$PORT" --background >/dev/null 2>&1 &
  fi
  i=0
  while ! serving && [ \$i -lt 60 ]; do sleep 1; i=\$((i + 1)); done
  serving || { echo "Ensemble did not answer on \$URL; its log is \$LOG" >&2; exit 1; }
}
stop() {
  if has_unit; then
    guard "the stop" && systemctl --user stop "\$UNIT"
  else
    pid=\$(curl -fs --max-time 2 "\${URL}api/version" 2>/dev/null | sed -n 's/.*"pid": *\([0-9]*\).*/\1/p')
    [ -z "\$pid" ] || kill "\$pid"
  fi
}
browse() {
  if { [ -n "\${DISPLAY:-}" ] || [ -n "\${WAYLAND_DISPLAY:-}" ]; } && command -v xdg-open >/dev/null 2>&1 \\
     && xdg-open "\$URL" >/dev/null 2>&1; then
    echo "Opened \$URL in your browser."
  else
    echo "Ensemble is running: open \$URL in your browser."
  fi
}

case "\${1:-open}" in
  open)    serving || start; browse ;;
  start)   serving || start; echo "Ensemble is running: \$URL" ;;
  stop)    stop ;;
  restart) if has_unit; then guard "the restart" && systemctl --user restart "\$UNIT"; else stop; sleep 2; start; fi ;;
  status)  if has_unit; then systemctl --user --no-pager status "\$UNIT" || true; fi
           if serving; then echo "Ensemble answers on \$URL"; else echo "Ensemble is not running"; fi ;;
  logs)    tail -n 100 -F "\$LOG" ;;
  update)  curl -fsSL "https://github.com/\$REPO/releases/latest/download/install-linux.sh" | sh ;;
  version) curl -fs --max-time 2 "\${URL}api/version" 2>/dev/null | sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' ;;
  uninstall)
    if has_unit; then
      guard "the uninstall" && systemctl --user disable --now "\$UNIT" || exit 3
      rm -f "\$UNIT_FILE"; systemctl --user daemon-reload || true
    else
      stop || true
    fi
    rm -rf "\$PREFIX/app"; rmdir "\$PREFIX" 2>/dev/null || true; rm -f "\$LAUNCHER"
    echo "Ensemble is uninstalled. Your boards, projects and settings are kept in"
    echo "\$HOME/.ensemble and \$HOME/EnsembleProjects; delete those folders to remove them too." ;;
  help|-h|--help)
    echo "usage: ensemble [open|start|stop|restart|status|logs|update|version|uninstall]"
    echo "  open (default)  start Ensemble if needed and open the dashboard (\$URL)"
    echo "  update          install the newest release (the app's Update now does the same)" ;;
  *) echo "ensemble: unknown command \$1 (ensemble help)" >&2; exit 2 ;;
esac
LAUNCHER
[ -e "$LAUNCHER" ] || launcher_new=1
install -m 0755 "$TMP/launcher" "$LAUNCHER" || die "could not write the launcher $LAUNCHER"

if [ -n "$use_systemd" ]; then
  # The service runs with the PATH this install ran with, so the hub finds
  # claude and codex where your shell does.
  mkdir -p "$UNIT_DIR"
  [ -f "$UNIT_FILE" ] && cp "$UNIT_FILE" "$UNIT_OLD"
  if systemctl --user is-enabled --quiet "$UNIT" 2>/dev/null; then unit_was_enabled=1; fi
  unit_written=1
  cat >"$UNIT_FILE" <<UNITFILE
# Written by Ensemble's install-linux.sh; \`ensemble uninstall\` removes it.
[Unit]
Description=Ensemble hub
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$APPDIR
Environment="PATH=$HOME/.local/bin:$PATH:/usr/local/bin:/usr/bin:/bin"
ExecStart="$EXE" --port $PORT --background
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
UNITFILE
  say "Starting Ensemble ..."
  start_service || die "could not start $UNIT"
else
  say "Starting Ensemble ..."
  mkdir -p "$(dirname "$LOG")"
  nohup "$EXE" --port "$PORT" --background >/dev/null 2>&1 &
  new_pid=$!
fi

i=0
while [ $i -lt "$WAIT" ]; do
  curl -fs --max-time 2 "${URL}api/version" 2>/dev/null | grep -q "\"$VERSION\"" && break
  sleep 1; i=$((i + 1))
done
if [ $i -ge "$WAIT" ]; then
  {
    echo "Ensemble install: Ensemble $VERSION does not answer on $URL after $WAIT s."
    echo "Its log is $LOG; the last lines:"
    tail -n 20 "$LOG" 2>/dev/null | sed 's/^/  /' || echo "  (no log)"
  } >&2
  [ -n "$moved_old" ] && echo "Ensemble install: putting the previous version back." >&2
  exit 1
fi
finished=1

say "Installed Ensemble $VERSION in $APPDIR"
case ":$PATH:" in
  *":$BINDIR:"*) ;;
  *) say "Note: $BINDIR is not on your PATH; add it (for example in ~/.profile) to run \`ensemble\`." ;;
esac
if [ -n "$use_systemd" ]; then
  say "It runs as the systemd user service $UNIT and starts again when you sign in."
  if [ "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null || echo yes)" != yes ]; then
    say "To keep it running after you sign out (agents working overnight): loginctl enable-linger $(id -un)"
  fi
else
  say "No systemd user session here: run \`ensemble\` to start it after a restart."
fi
if [ "${ENSEMBLE_NO_OPEN:-}" != 1 ] && { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; } \
   && command -v xdg-open >/dev/null 2>&1 && xdg-open "$URL" >/dev/null 2>&1; then
  say "Ensemble $VERSION is running: the dashboard is open in your browser ($URL)."
else
  say "Ensemble $VERSION is running: open $URL in your browser."
fi
}

main "$@"
