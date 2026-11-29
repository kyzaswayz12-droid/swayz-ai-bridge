#!/usr/bin/env bash
set -euo pipefail
umask 022
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
rev=${1:?pass the source commit SHA}
[[ $rev =~ ^[0-9a-f]{40}$ && $(id -u) == 0 ]]
systemctl is-active --quiet swayz-market-capture.service
test -d /var/lib/swayz-market-capture
base=/opt/swayz
app=$base/continuous-learning
mkdir -p "$base"
exec 9>/run/lock/swayz-continuous-learning-install.lock
flock -x 9
release=$base/continuous-learning-$rev
if [[ -e "$app" && ! -L "$app" ]]; then
    echo "An unmanaged installation exists at $app" >&2
    exit 1
fi
if [[ ! -e "$release/.ready" ]]; then
    mkdir -p "$release"
    cp -R "$src/trading" "$release/"
    install -m 0644 "$src/ops/learner_reboot_check.py" "$release/learner_reboot_check.py"
    python3 -m venv "$release/.venv"
    "$release/.venv/bin/python" -m pip install -r "$src/requirements-scenario-research.txt"
    (cd "$release" && .venv/bin/python -B -m trading.scenarios.continuous --help >/dev/null)
    touch "$release/.ready"
fi
install -d -m 0700 /var/lib/swayz-scenario-inbox /var/lib/swayz-continuous-learning
ln -sfnT "$release" "$app.next"
mv -Tf "$app.next" "$app"
for u in swayz-learning-watchdog.{service,timer} swayz-continuous-learning@.service swayz-continuous-learning-{tick,train}.timer; do
    install -m 0644 "$src/ops/$u" "/etc/systemd/system/$u"
done
systemd-analyze verify swayz-learning-watchdog.{service,timer} swayz-continuous-learning@{tick,train}.service swayz-continuous-learning-{tick,train}.timer
systemctl daemon-reload
bash "$src/ops/update_capture_trade_side.sh"
systemctl start swayz-continuous-learning@tick.service
systemctl enable --now swayz-learning-watchdog.timer swayz-continuous-learning-{tick,train}.timer
systemctl is-active swayz-learning-watchdog.timer swayz-continuous-learning-{tick,train}.timer
systemctl list-timers --all 'swayz-continuous-learning-*' --no-pager
journalctl -u swayz-continuous-learning@tick.service -n 5 -o cat --no-pager
