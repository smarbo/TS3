"""SSH endpoint for archiving completed TS3 development runs."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime, timezone


RUN = re.compile(r"kraken-v3-dev-\d{8}T\d{6}Z-[0-9a-f-]{36}")
SHA = re.compile(r"[0-9a-f]{64}")
JOURNALS = {"metrics.json", "normalized.jsonl", "progress.jsonl", "run-report.json", "state.jsonl"}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def atomic_write(path, data):
    temporary = path.with_suffix(".tmp")
    with temporary.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    sync_directory(path.parent)


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def receipt_path(root, run):
    return root / "archive-receipts" / (run + ".json")


def parity_name(run):
    return f"archive-receipts/{run}.parity.json"


def validate_index(data, run):
    index = json.loads(data)
    if index["version"] != 2 or index["run"] != run:
        raise ValueError("archive index identity or version mismatch")
    fixed = {f"{run}/{name}" for name in JOURNALS}
    fixed.update({f"{run}.manifest.json", f"{run}.log", parity_name(run)})
    names = index["files"]
    raw = set(names) - fixed
    if (not fixed <= set(names) or not raw or
            any(not re.fullmatch(re.escape(run) + r"-\d{6}\.raw", name) for name in raw)):
        raise ValueError("archive index contains unexpected member paths")
    for entry in names.values():
        if not SHA.fullmatch(entry["sha256"]) or type(entry["bytes"]) is not int or entry["bytes"] < 0:
            raise ValueError("invalid archive member metadata")
    return index


def eligible(root, run):
    if not RUN.fullmatch(run):
        return False
    current = (root / "current-run").read_text().strip()
    if run == current:
        # The disk guard can leave the last clean run as current. Only allow
        # it once the supervisor releases its exclusive collection lock.
        import fcntl
        with (root / "collection.lock").open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
    manifest_path = root / (run + ".manifest.json")
    run_dir = root / run
    report_path = run_dir / "run-report.json"
    if (run_dir.is_symlink() or manifest_path.is_symlink() or report_path.is_symlink()
            or not manifest_path.is_file() or not report_path.is_file()):
        return False
    manifest = json.loads(manifest_path.read_text())
    report = json.loads(report_path.read_text())
    return (manifest["clean"] and manifest["run_id"] == report["run_id"] == run
            and report["status"] == "COMPLETE")


def index_run(root, run):
    if not eligible(root, run):
        raise ValueError("run is not a closed, complete development capture")
    index_path = root / "archive-receipts" / (run + ".index")
    if index_path.exists():
        data = index_path.read_bytes()
        validate_index(data, run)
        return data
    manifest_path = root / (run + ".manifest.json")
    manifest = json.loads(manifest_path.read_text())
    source_sha = digest(manifest_path)
    live = json.loads((root / run / "run-report.json").read_text())
    provenance = manifest["provenance"]
    committed = manifest["committed_ordinal"]
    if (provenance["source_endpoint"] != "wss://ws.kraken.com/v2"
            or provenance["product_id"] != "BTC/USD"
            or provenance["channels"] != ["book:100", "heartbeat:auto"]
            or not re.fullmatch(r"[0-9a-f]{40}", provenance["code_revision"])
            or any(live[key] != provenance[key] for key in ("code_revision", "config_sha256", "source_endpoint"))
            or any(int(live[key]) != committed for key in ("committed_ordinal", "applied_ordinal", "published_ordinal"))
            or any(int(provenance[key]) != committed for key in ("applied_ordinal", "published_ordinal"))):
        raise ValueError("capture provenance or live high-water marks mismatch")
    replay = subprocess.check_output([root / "v0-parity", "-hash-only", "-dir", root, "-run", run])
    report = json.loads(replay)
    if (report["run_id"] != run or not committed or report["processed_ordinal"] != committed
            or report["raw"]["incomplete"] or report["raw"]["committed_ordinal"] != committed
            or not report.get("live_parity", {}).get("equal")
            or report["live_parity"]["compared_ordinal"] != committed
            or manifest_path.is_symlink() or digest(manifest_path) != source_sha):
        raise ValueError("V0 parity does not bind the completed capture")
    audit = root / parity_name(run)
    atomic_write(audit, (json.dumps({"manifest_sha256": source_sha, "replay": report},
                                   sort_keys=True) + "\n").encode())
    files = [manifest_path, root / (run + ".log")]
    derived = sorted((root / run).iterdir())
    if {path.name for path in derived} != JOURNALS:
        raise ValueError("unexpected collector journal inventory")
    files.extend(derived)
    files.append(audit)
    segment_checks = {}
    for segment in manifest["segments"]:
        name = segment["name"]
        if not re.fullmatch(re.escape(run) + r"-\d{6}\.raw", name) or name in segment_checks:
            raise ValueError("invalid segment inventory")
        segment_checks[name] = segment["sha256"]
        files.append(root / name)
    expected = {
        **segment_checks,
        f"{run}/normalized.jsonl": report["normalized_sha256"],
        f"{run}/state.jsonl": report["state_sha256"],
    }
    items = {}
    for path in files:
        name = path.relative_to(root).as_posix()
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"expected regular archive member {name}")
        checksum = digest(path)
        if name in expected and checksum != expected[name]:
            raise ValueError(f"checksum mismatch for {name}")
        items[name] = {"bytes": path.stat().st_size, "sha256": checksum}
    data = (json.dumps({"version": 2, "run": run, "files": items, "manifest_sha256": source_sha,
                       "first_usable": report["first_usable"], "last_usable": report["last_usable"]},
                      sort_keys=True) + "\n").encode()
    validate_index(data, run)
    atomic_write(index_path, data)
    return data


def pack(root, run, expected):
    data = index_run(root, run)
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("archive index changed before transfer")
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz", compresslevel=1) as archive:
        for name in validate_index(data, run)["files"]:
            archive.add(root / name, arcname=name, recursive=False)


def release(root, run, index_sha, archive_sha):
    if not SHA.fullmatch(index_sha) or not SHA.fullmatch(archive_sha):
        raise ValueError("invalid archive acknowledgment")
    receipt = receipt_path(root, run)
    run_dir = root / run
    if run_dir.is_symlink():
        raise ValueError("refusing to release a linked capture directory")
    index = root / "archive-receipts" / (run + ".index")
    data = index.read_bytes()
    files = validate_index(data, run)["files"]
    if hashlib.sha256(data).hexdigest() != index_sha:
        raise ValueError("archive acknowledgment does not match source index")
    expected_receipt = {"run": run, "index_sha256": index_sha, "archive_sha256": archive_sha}
    acknowledged = receipt.exists()
    if acknowledged:
        if json.loads(receipt.read_bytes()) != expected_receipt:
            raise ValueError("different archive already acknowledged")
    elif not eligible(root, run):
        raise ValueError("refusing to release non-complete capture")
    remaining = []
    for name, entry in files.items():
        path = root / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"archive source is no longer a regular file: {name}")
        if not path.exists():
            if acknowledged and name != parity_name(run):
                continue
            raise ValueError(f"source disappeared before acknowledgment: {name}")
        if digest(path) != entry["sha256"]:
            raise ValueError(f"source changed after archive index: {name}")
        if name != parity_name(run):
            remaining.append(path)
    if not acknowledged:
        atomic_write(receipt, (json.dumps(expected_receipt, sort_keys=True) + "\n").encode())
    for path in remaining:
        path.unlink()
    if run_dir.exists():
        run_dir.rmdir()
    sync_directory(root)
    atomic_write(receipt.with_suffix(".released"), b"complete\n")


def resume(root):
    if (root / "maintenance").exists():
        print("Collection is paused for maintenance")
        return
    session = "ts3-v3-development"
    if subprocess.run(["tmux", "has-session", "-t", session], stderr=subprocess.DEVNULL).returncode == 0:
        return
    if shutil.disk_usage(root).free < 14 * 1024**3:
        print("Collection awaits 14 GiB free before restart")
        return
    support = [root / "supervise.sh", root / "collector"]
    if not all(path.is_file() for path in support):
        raise ValueError("collector supervisor is not installed")
    command = shlex.join(["bash", *map(str, support), str(root)])
    command += " >>" + shlex.quote(str(root / "supervisor.log")) + " 2>&1"
    subprocess.run(["tmux", "new-session", "-d", "-s", session, "exec " + command],
                   cwd=Path.home() / "prj/TS3-v3", check=True)


def inventory(root):
    receipts = root / "archive-receipts"
    names = {path.name.removesuffix(".manifest.json") for path in root.glob("kraken-v3-dev-*.manifest.json")}
    names.update(path.name for path in root.glob("kraken-v3-dev-*") if path.is_dir())
    names.update(path.stem for path in root.glob("kraken-v3-dev-*.log"))
    names.update(path.stem for path in receipts.glob("kraken-v3-dev-*.index"))
    names.update(path.name[:-11] for path in root.glob("kraken-v3-dev-*-??????.raw"))
    events = []
    for run in sorted(name for name in names if RUN.fullmatch(name)):
        event = {"run": run, "state": "UNKNOWN"}
        try:
            report_bytes = (root / run / "run-report.json").read_bytes()
        except FileNotFoundError:
            # A concurrent archive release may have removed this hot file.
            report_bytes = None
        if report_bytes is not None:
            report = json.loads(report_bytes)
            for key in ("status", "current_health", "committed_ordinal", "capture_gaps", "reconnects", "updated_at"):
                event[key] = report[key]
            event.update(state=report["status"], evidence_bytes=sum(report["evidence_files_bytes"].values()))
        index_path = receipts / f"{run}.index"
        if index_path.is_file():
            data = index_path.read_bytes()
            index = validate_index(data, run)
            event.update(first_usable=index["first_usable"], last_usable=index["last_usable"],
                         manifest_sha256=index["manifest_sha256"],
                         index_sha256=hashlib.sha256(data).hexdigest())
        receipt = receipt_path(root, run)
        if receipt.is_file():
            ack = json.loads(receipt.read_bytes())
            if ack["run"] != run or ack["index_sha256"] != event.get("index_sha256"):
                raise ValueError(f"archive receipt/index mismatch for {run}")
            event.update(archive_sha256=ack["archive_sha256"],
                         state="ARCHIVED" if receipt.with_suffix(".released").is_file() else "RELEASING")
        events.append(event)
    return events


def status(root):
    now = datetime.now(timezone.utc)
    runs = inventory(root)
    current_path = root / "current-run"
    current = current_path.read_text().strip() if current_path.exists() else None
    usage = shutil.disk_usage(root)
    tmux_live = subprocess.run(["tmux", "has-session", "-t", "ts3-v3-development"],
                               stderr=subprocess.DEVNULL).returncode == 0
    return {"as_of": now.isoformat(), "active_run": current, "tmux_live": tmux_live,
            "maintenance": (root / "maintenance").exists(), "free_bytes": usage.free,
            "rotation_bytes": 8 * 1024**3,
            "close_reserve_bytes": 10 * 1024**3, "resume_free_bytes": 14 * 1024**3,
            "checkpoints": {day: max(0, (datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
                                        - now).total_seconds()) for day in ("2026-12-20", "2027-01-22")},
            "runs": runs}


def lower_archive_priority():
    # Archive workers use a separate invocation for each operation. Keeping
    # resume at normal priority prevents the recorder inheriting these hints.
    os.nice(10)
    ionice = shutil.which("ionice")
    if ionice:
        subprocess.run([ionice, "-c", "3", "-p", str(os.getpid())], stdout=subprocess.DEVNULL, check=False)


def main():
    import fcntl
    root = Path(__file__).resolve().parent
    receipts = root / "archive-receipts"
    receipts.mkdir(exist_ok=True)
    command, *args = sys.argv[1:]
    if command == "status" and not args:
        print(json.dumps(status(root), sort_keys=True))
        return
    if command in {"index", "pack", "release"}:
        lower_archive_priority()
    with (receipts / "archive.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if command == "resume" and not args:
            resume(root)
        elif command == "list" and not args:
            names = {path.name.removesuffix(".manifest.json")
                     for path in root.glob("kraken-v3-dev-*.manifest.json")}
            names.update(path.stem for path in receipts.glob("kraken-v3-dev-*.json")
                         if RUN.fullmatch(path.stem) and not path.with_suffix(".released").is_file())
            print("\n".join(sorted(name for name in names if RUN.fullmatch(name)
                                   and (receipt_path(root, name).exists() or eligible(root, name)))))
        elif args and RUN.fullmatch(args[0]):
            if command == "index" and len(args) == 1:
                path = receipts / (args[0] + ".index")
                data = path.read_bytes() if path.exists() else index_run(root, *args)
                validate_index(data, args[0])
                sys.stdout.buffer.write(data)
            elif command == "pack" and len(args) == 2:
                pack(root, *args)
            elif command == "release" and len(args) == 3:
                release(root, *args)
            else:
                raise ValueError("unsupported archive command")
        else:
            raise ValueError("invalid archive command or run identity")


if __name__ == "__main__":
    main()
