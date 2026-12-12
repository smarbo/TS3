#!/usr/bin/env bash
# Run inside tmux on Linux. The data and binary paths are outside the checkout.
set -euo pipefail

if [[ $# != 2 || ! -x "$1" || ! -d "$2" || "$1" != /* || "$2" != /* ]]; then
    echo "usage: $0 /absolute/path/to/collector /absolute/path/to/development-data" >&2
    exit 2
fi
collector=$1
root=$2
reserve_kib=10485760
exec 9>"$root/collection.lock"
flock -n 9 || { echo "another development supervisor holds the lock" >&2; exit 1; }
echo "$$" >"$root/supervisor.pid"
child=
stop() {
    if [[ -n "$child" ]]; then
        kill -TERM "$child" 2>/dev/null || true
        wait "$child" || true
    fi
    exit "$1"
}
trap 'stop 0' INT TERM HUP

while :; do
    free_kib=$(df -Pk "$root" | awk 'NR == 2 {print $4}')
    if (( free_kib < reserve_kib )); then
        echo "$(date -u -Is) stopped at the development disk reserve" >&2
        stop 1
    fi
    run="kraken-v3-dev-$(date -u +%Y%m%dT%H%M%SZ)-$(cat /proc/sys/kernel/random/uuid)"
    seconds=$(( $(date -u -d 'tomorrow 00:00' +%s) - $(date -u +%s) ))
    if (( seconds <= 0 )); then
        continue
    fi
    echo "$run" >"$root/current-run.tmp"
    mv "$root/current-run.tmp" "$root/current-run"
    "$collector" -dir "$root" -run "$run" -duration "${seconds}s" >"$root/$run.log" 2>&1 &
    child=$!
    while kill -0 "$child" 2>/dev/null; do
        sleep 10
        free_kib=$(df -Pk "$root" | awk 'NR == 2 {print $4}')
        if (( free_kib < reserve_kib )); then
            echo "$(date -u -Is) closing $run at the development disk reserve" >&2
            stop 1
        fi
    done
    if ! wait "$child"; then
        echo "$(date -u -Is) $run failed, preserving files before retry" >&2
        sleep 60
    fi
    child=
done
