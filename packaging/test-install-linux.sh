#!/bin/bash
# The one-line Linux install, tested end to end from release files served
# locally: a first install, an update in place, a refused checksum, a new
# version that does not start (the old one comes back), another program on the
# port, and the uninstall. The release workflow runs it on the Linux build;
# run it by hand the same way:
#
#   packaging/test-install-linux.sh <release dir>
#
# <release dir> holds Ensemble-<v>-linux-x64.tar.gz and install-linux.sh (with
# its version filled in). It needs a systemd user session (systemctl --user),
# port 8765 and 8777 free, and it installs into this account's HOME: run it as
# a throwaway user (a CI runner, a container), never where a real Ensemble runs.
set -euo pipefail

rel=$(cd "${1:?usage: test-install-linux.sh <release dir>}" && pwd)
tarball=$(cd "$rel" && ls Ensemble-*-linux-x64.tar.gz | head -1)
VERSION=${tarball#Ensemble-}; VERSION=${VERSION%-linux-x64.tar.gz}
APPDIR="$HOME/.local/share/ensemble/app"
LAUNCHER="$HOME/.local/bin/ensemble"
UNIT_FILE="$HOME/.config/systemd/user/ensemble.service"
work=$(mktemp -d)
served="$work/served"; mkdir -p "$served"
cp "$rel/$tarball" "$rel/install-linux.sh" "$served/"
(cd "$served" && sha256sum Ensemble-* > SHA256SUMS.txt)
python3 -m http.server 8777 --bind 127.0.0.1 --directory "$served" > /dev/null 2>&1 &
server=$!
others=()
cleanup() {
  kill "$server" "${others[@]}" 2>/dev/null || true
  rm -rf "$work"
}
trap cleanup EXIT
for i in $(seq 20); do curl -fs -o /dev/null http://127.0.0.1:8777/SHA256SUMS.txt && break; sleep 1; done
export ENSEMBLE_RELEASE_URL=http://127.0.0.1:8777 ENSEMBLE_NO_OPEN=1
install() { curl -fsSL http://127.0.0.1:8777/install-linux.sh | sh; }

systemctl --user show-environment > /dev/null || { echo "no systemd user session"; exit 1; }
fail() {
  echo "FAIL: $*"
  systemctl --user --no-pager status ensemble.service || true
  tail -40 "$HOME/.ensemble/logs/ensemble.log" || true
  exit 1
}
answers() {
  for i in $(seq 90); do
    curl -fs http://127.0.0.1:8765/api/version | grep -q "\"$VERSION\"" && return 0
    sleep 1
  done
  return 1
}
mainpid() { systemctl --user show ensemble.service -p MainPID --value; }
leftovers() { ls -a "$HOME/.local/share/ensemble" | grep -q '^\.app\.'; }

# 1. A first install: the app, the launcher, the service; it serves.
install || fail "the install failed"
[ -x "$APPDIR/Ensemble" ] || fail "no $APPDIR/Ensemble"
[ -x "$LAUNCHER" ] || fail "no launcher $LAUNCHER"
grep -qF "ExecStart=\"$APPDIR/Ensemble\" --port 8765 --background" "$UNIT_FILE" || fail "the unit does not run the app"
systemctl --user is-enabled --quiet ensemble.service || fail "the service is not enabled"
answers || fail "the installed app did not answer /api/version with $VERSION"
for page in / /session /fileview /static/vendor/xterm/xterm.min.js; do
  curl -fs -o /dev/null "http://127.0.0.1:8765$page" || fail "page $page"
done
[ "$(readlink "/proc/$(mainpid)/exe")" = "$APPDIR/Ensemble" ] || fail "the service does not run the installed app"
"$LAUNCHER" status | grep -q "Ensemble answers on" || fail "ensemble status"
[ "$("$LAUNCHER" version)" = "$VERSION" ] || fail "ensemble version"
echo "ok: installed and serving under the service"

# 2. Again: updated in place, the service started again from the new copy.
before=$(mainpid)
install || fail "the second install failed"
answers || fail "the reinstalled app did not answer"
after=$(mainpid)
[ -n "$after" ] && [ "$after" != 0 ] && [ "$before" != "$after" ] || fail "the service was not started again ($before -> $after)"
! leftovers || fail "the swap left a folder behind"
echo "ok: updated in place ($before -> $after)"

# 3. A tarball that does not match SHA256SUMS.txt is not installed; the hub runs on.
bad="$work/bad"; mkdir -p "$bad"
cp "$served/$tarball" "$bad/"
echo "0000000000000000000000000000000000000000000000000000000000000000  $tarball" > "$bad/SHA256SUMS.txt"
if ENSEMBLE_RELEASE_URL="file://$bad" sh "$served/install-linux.sh"; then fail "a bad checksum was installed"; fi
[ "$(mainpid)" = "$after" ] || fail "a refused install stopped the running hub"
echo "ok: a bad checksum is refused, the hub runs on"

# 4. A new version that does not serve: the old one is put back and started.
broken="$work/broken"; mkdir -p "$broken/x"
tar -xzf "$served/$tarball" -C "$broken/x"
mv "$broken/x/Ensemble/Ensemble" "$broken/x/Ensemble/Ensemble.real"
cat > "$broken/x/Ensemble/Ensemble" <<'SH'
#!/bin/sh
# Answers the installer's checks, then never serves.
case " $* " in *" --run "*|*" --port-status "*|*" --stop-old-hub "*) exec "$(dirname "$0")/Ensemble.real" "$@";; esac
exit 1
SH
chmod +x "$broken/x/Ensemble/Ensemble"
tar -czf "$broken/$tarball" -C "$broken/x" Ensemble
(cd "$broken" && sha256sum "$tarball" > SHA256SUMS.txt)
if ENSEMBLE_RELEASE_URL="file://$broken" ENSEMBLE_WAIT_SECONDS=15 sh "$served/install-linux.sh"; then
  fail "an install whose app does not serve reported success"
fi
[ ! -e "$APPDIR/Ensemble.real" ] || fail "the broken app stayed in place"
! leftovers || fail "the failed install left a folder behind"
answers || fail "the old app was not started again"
echo "ok: a new version that does not serve is rolled back, the old one serves"

# 5. Another program on the port: named, not stopped, nothing installed over it.
systemctl --user stop ensemble.service
for i in $(seq 30); do curl -fs -o /dev/null http://127.0.0.1:8765/ || break; sleep 1; done
python3 -m http.server 8765 --bind 127.0.0.1 > /dev/null 2>&1 &
other=$!; others+=("$other")
for i in $(seq 20); do curl -fs -o /dev/null http://127.0.0.1:8765/ && break; sleep 1; done
if out=$(install 2>&1); then echo "$out"; fail "an install with another program on the port reported success"; fi
echo "$out"
# The app names it from lsof; without lsof it says it cannot name it.
if command -v lsof > /dev/null; then named="in use by another program (process $other"; else named="in use by another program"; fi
echo "$out" | grep -q "$named" || fail "the install did not name the program on the port"
kill -0 "$other" || fail "the install stopped another program"
[ -x "$APPDIR/Ensemble" ] || fail "a refused install lost the app"
kill "$other"
for i in $(seq 30); do curl -fs -o /dev/null http://127.0.0.1:8765/ || break; sleep 1; done
echo "ok: another program on the port is named and left alone"

# 6. The launcher starts it, and uninstalls it; the data stays.
"$LAUNCHER" start || fail "ensemble start"
answers || fail "ensemble start did not serve"
"$LAUNCHER" uninstall || fail "ensemble uninstall"
[ ! -e "$APPDIR" ] && [ ! -e "$LAUNCHER" ] && [ ! -e "$UNIT_FILE" ] || fail "the uninstall left the app, the launcher or the unit"
! systemctl --user is-active --quiet ensemble.service || fail "the service still runs"
[ -d "$HOME/.ensemble" ] || fail "the uninstall removed the data"
echo "ok: uninstalled; the data in ~/.ensemble is kept"
echo "all install checks passed for $VERSION"
