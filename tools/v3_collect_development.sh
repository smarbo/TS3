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
rotate_bytes=$((8 * 1024 * 1024 * 1024))
exec 9>"$root/collection.lock"
flock -n 9 || { echo "another development supervisor holds the lock" >&2; exit 1; }
echo "$$" >"$root/supervisor.pid"
child=
stop() {
    if [[ -n "$child" ]]; then
        kill -TERM "$child" 2>/dev/null || true
        wait "$child" || true
        child=
    fi
    exit "$1"
}
trap 'stop 0' INT TERM HUP
trap 'stop $?' EXIT

while :; do
    if [[ -f "$root/maintenance" ]]; then
        echo "$(date -u -Is) collection paused for maintenance" >&2
        stop 0
    fi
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
    echo "$(date -u -Is) starting $run for ${seconds}s" >&2
    "$collector" -dir "$root" -run "$run" -duration "${seconds}s" >"$root/$run.log" 2>&1 &
    child=$!
    while kill -0 "$child" 2>/dev/null; do
        sleep 10
        if [[ -f "$root/maintenance" ]]; then
            echo "$(date -u -Is) closing $run for maintenance" >&2
            stop 0
        fi
        free_kib=$(df -Pk "$root" | awk 'NR == 2 {print $4}')
        if (( free_kib < reserve_kib )); then
            echo "$(date -u -Is) closing $run at the development disk reserve" >&2
            stop 1
        fi
        report="$root/$run/run-report.json"
        if [[ -f "$report" ]]; then
            run_bytes=$(python3 -c 'import json, sys
with open(sys.argv[1], encoding="utf-8") as stream:
    print(sum(json.load(stream)["evidence_files_bytes"].values()))' "$report")
            if (( run_bytes >= rotate_bytes )); then
                echo "$(date -u -Is) closing $run at the 8 GiB archive rotation threshold" >&2
                kill -TERM "$child" 2>/dev/null || true
                break
            fi
        fi
    done
    if wait "$child"; then
        echo "$(date -u -Is) $run closed" >&2
    else
        echo "$(date -u -Is) $run failed, preserving files before retry" >&2
        sleep 60
    fi
    child=
done
