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


RUN = re.compile(r"kraken-v3-dev-\d{8}T\d{6}Z-[0-9a-f-]{36}")
SHA = re.compile(r"[0-9a-f]{64}")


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
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def receipt_path(root, run):
    return root / "archive-receipts" / (run + ".json")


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
        return index_path.read_bytes()
    audit = root / "archive-receipts" / (run + ".dataset")
    if not (audit / "report.json").exists():
        if audit.exists():
            # A bounded failed export is retained outside the raw namespace.
            import uuid
            audit.rename(audit.with_name(audit.name + ".failed-" + uuid.uuid4().hex))
        subprocess.run([root / "v3dataset", "-development", "-dir", root,
                        "-run", run, "-out", audit], check=True, stdout=sys.stderr)
    manifest_path = root / (run + ".manifest.json")
    manifest = json.loads(manifest_path.read_text())
    report = json.loads((audit / "report.json").read_text())
    if (report["source_manifest_sha256"] != digest(manifest_path)
            or report["source_run_id"] != run or not report["full_committed_prefix"]
            or report.get("development", {}).get("capture", {}).get("status") != "COMPLETE"):
        raise ValueError("dataset report does not bind the completed capture")
    files = [manifest_path, root / (run + ".log")]
    derived = sorted((root / run).iterdir())
    if set(path.name for path in derived) != {
            "metrics.json", "normalized.jsonl", "progress.jsonl", "run-report.json", "state.jsonl"}:
        raise ValueError("unexpected collector journal inventory")
    files.extend(derived)
    files.extend([audit / "report.json", audit / "rows.jsonl"])
    segment_checks = {}
    for segment in manifest["segments"]:
        name = segment["name"]
        if not re.fullmatch(re.escape(run) + r"-\d{6}\.raw", name) or name in segment_checks:
            raise ValueError("invalid segment inventory")
        segment_checks[name] = segment["sha256"]
        files.append(root / name)
    expected = {
        **segment_checks,
        f"{run}/normalized.jsonl": report["v0_normalized_sha256"],
        f"{run}/state.jsonl": report["v0_state_sha256"],
        (audit / "rows.jsonl").relative_to(root).as_posix(): report["dataset_sha256"],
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
    data = (json.dumps({"run": run, "files": items}, sort_keys=True) + "\n").encode()
    atomic_write(index_path, data)
    return data


def pack(root, run, expected):
    data = index_run(root, run)
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("archive index changed before transfer")
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz", compresslevel=1) as archive:
        for name in json.loads(data)["files"]:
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
    if hashlib.sha256(data).hexdigest() != index_sha:
        raise ValueError("archive acknowledgment does not match source index")
    expected_receipt = {"run": run, "index_sha256": index_sha, "archive_sha256": archive_sha}
    if receipt.exists():
        if json.loads(receipt.read_bytes()) != expected_receipt:
            raise ValueError("different archive already acknowledged")
    else:
        if not eligible(root, run):
            raise ValueError("refusing to release non-complete capture")
        atomic_write(receipt, (json.dumps(expected_receipt, sort_keys=True) + "\n").encode())
    # Retain the index, receipt and small replayed research export on the server.
    # No glob deletion and no historical namespace is reachable.
    for name, entry in json.loads(data)["files"].items():
        if name.startswith("archive-receipts/"):
            continue
        path = root / name
        if path.is_file():
            if path.is_symlink() or digest(path) != entry["sha256"]:
                raise ValueError(f"source changed after archive index: {name}")
            path.unlink()
    if run_dir.exists():
        run_dir.rmdir()


def resume(root):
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


def main():
    import fcntl
    root = Path(__file__).resolve().parent
    receipts = root / "archive-receipts"
    receipts.mkdir(exist_ok=True)
    command, *args = sys.argv[1:]
    with (receipts / "archive.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if command == "resume" and not args:
            resume(root)
        elif command == "list" and not args:
            names = {path.name.removesuffix(".manifest.json")
                     for path in root.glob("kraken-v3-dev-*.manifest.json")}
            names.update(path.stem for path in receipts.glob("kraken-v3-dev-*.json")
                         if (root / path.stem).exists()
                         or next(root.glob(path.stem + "-*.raw"), None))
            print("\n".join(sorted(name for name in names if RUN.fullmatch(name)
                                   and (receipt_path(root, name).exists() or eligible(root, name)))))
        elif args and RUN.fullmatch(args[0]):
            if command == "index" and len(args) == 1:
                path = receipts / (args[0] + ".index")
                sys.stdout.buffer.write(path.read_bytes() if path.exists() else index_run(root, *args))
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
