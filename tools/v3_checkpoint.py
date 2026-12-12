"""Open one registered TS3 development checkpoint from verified Windows archives."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile
from v3_development_audit import at, audit


START = datetime(2026, 12, 13, tzinfo=timezone.utc)
RUN = re.compile(r"kraken-v3-dev-\d{8}T\d{6}Z-[0-9a-f-]{36}")


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def capture_start(run):
    if not RUN.fullmatch(run):
        raise ValueError(f"unexpected development identity: {run}")
    return datetime.strptime(run.split("-")[3], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def checkpoint_inventory(status, end):
    included, excluded = [], []
    for event in status["runs"]:
        started = capture_start(event["run"])
        if started >= end:
            continue
        if event["state"] == "ARCHIVED":
            first = datetime.fromisoformat(event["first_usable"])
            last = datetime.fromisoformat(event["last_usable"])
            if first < end and last >= START:
                included.append({key: event[key] for key in
                                 ("run", "state", "first_usable", "last_usable", "manifest_sha256",
                                  "index_sha256", "archive_sha256")})
        elif event["state"] in {"INCOMPLETE", "UNKNOWN"} and event["run"] != status["active_run"]:
            excluded.append({"run": event["run"], "reason": event["state"]})
        else:
            raise ValueError(f"capture {event['run']} is still pending closure or verified archival")
    if not included:
        raise ValueError("no verified archived capture intersects the checkpoint")
    return sorted(included, key=lambda event: event["run"]), sorted(excluded, key=lambda event: event["run"])


def store_plan(path, value):
    data = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError(f"{path.name} already recorded with different bytes")
        return
    temporary = path.with_suffix(".tmp")
    with temporary.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def audit_opening(destination, days):
    result = destination / "result"
    plan_bytes = (destination / "opening-plan.json").read_bytes()
    dataset_bytes = (result / "dataset.json").read_bytes()
    plan, dataset = json.loads(plan_bytes), json.loads(dataset_bytes)
    start = at(START.isoformat())
    end = at((START + timedelta(days=days)).isoformat())
    if (at(plan["start"]) != start or at(plan["end"]) != end
            or at(dataset["start"]) != start or at(dataset["end_exclusive"]) != end):
        raise ValueError("opening plan and result must bind the registered checkpoint")
    planned = {event["run"]: event for event in plan["included"]}
    sources = dataset["inputs"]
    ids = [source["run_id"] for source in sources]
    if (not planned or len(planned) != len(plan["included"]) or len(set(ids)) != len(ids)
            or set(ids) != set(planned)):
        raise ValueError("joined capture inventory differs from the opening plan")

    union = hashlib.sha256()
    for source in sources:
        run = source["run_id"]
        capture_start(run)
        event, coverage = planned[run], source["run"]
        if (source["manifest_sha256"] != event["manifest_sha256"]
                or any(at(coverage[key]) != at(event[key]) for key in ("first_usable", "last_usable"))):
            raise ValueError(f"joined capture provenance differs from the opening plan for {run}")
        export = destination / "exports" / run
        if sha(export / "report.json") != source["report_sha256"]:
            raise ValueError(f"joined source report differs from retained export for {run}")
        run_digest = hashlib.sha256()
        with (export / "rows.jsonl").open("rb") as rows:
            for block in iter(lambda: rows.read(1024 * 1024), b""):
                run_digest.update(block)
                union.update(block)
        if run_digest.hexdigest() != source["rows_sha256"]:
            raise ValueError(f"joined source rows differ from retained export for {run}")
    if union.hexdigest() != dataset["rows_sha256"]:
        raise ValueError("joined rows are not the exact ordered union of retained exports")
    receipt = {"opening_plan_sha256": hashlib.sha256(plan_bytes).hexdigest(),
               "dataset_manifest_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
               "result_report_sha256": sha(result / "report.json")}
    path = destination / "validation-receipt.json"
    if path.exists():
        store_plan(path, receipt)
    audit(result)
    store_plan(path, receipt)


def restore(archive, run, files, target):
    selected = set()
    seen = set()
    with tarfile.open(archive, "r|gz") as stream:
        for member in stream:
            if member.name in seen or member.name not in files or not member.isfile():
                raise ValueError(f"archive member differs from its index: {member.name}")
            expected = files[member.name]
            if member.size != expected["bytes"]:
                raise ValueError(f"archive member size mismatch: {member.name}")
            seen.add(member.name)
            if not (re.fullmatch(re.escape(run) + r"-\d{6}\.raw", member.name)
                    or member.name == f"{run}.manifest.json"
                    or member.name in {f"{run}/{name}" for name in
                                       ("normalized.jsonl", "state.jsonl", "progress.jsonl", "run-report.json")}):
                continue
            output = target.joinpath(*PurePosixPath(member.name).parts)
            output.parent.mkdir(parents=True, exist_ok=True)
            with stream.extractfile(member) as source, output.open("xb") as dest:
                shutil.copyfileobj(source, dest, 4 * 1024 * 1024)
            if sha(output) != expected["sha256"]:
                raise ValueError(f"restored SHA-256 mismatch for {member.name}")
            selected.add(member.name)
    required = {f"{run}.manifest.json", *(f"{run}/{name}" for name in
                 ("normalized.jsonl", "state.jsonl", "progress.jsonl", "run-report.json"))}
    if seen != set(files) or not required <= selected or len(selected) == len(required):
        raise ValueError("incomplete capture archive")


def execute(args):
    end = START + timedelta(days=args.days)
    if datetime.now(timezone.utc) < end:
        raise ValueError(f"checkpoint opens at {end.isoformat()}")
    destination = args.output / f"v3-002-{args.days}d"
    result = destination / "result"
    receipt = destination / "validation-receipt.json"
    if result.exists() or receipt.exists():
        if not all((result / name).is_file() for name in ("report.json", "dataset.json", "rows.jsonl")):
            raise ValueError("recorded checkpoint result is incomplete; recover its original files before reuse")
        audit_opening(destination, args.days)
        print(f"Checkpoint already recorded at {result}")
        return
    status = json.loads(subprocess.check_output(
        ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
         "-o", "ConnectTimeout=15", "-i", str(args.key), args.host,
         "python3", "~/prj/TS3-development/archive-server.py", "status"]))
    included, excluded = checkpoint_inventory(status, end)
    destination.mkdir(parents=True, exist_ok=True)
    store_plan(destination / "opening-plan.json",
               {"start": START.isoformat(), "end": end.isoformat(), "included": included,
                "excluded": excluded, "dataset_exe_sha256": sha(args.dataset), "trainer_exe_sha256": sha(args.trainer)})
    print(f"Opening plan verified for {len(included)} captures.", flush=True)
    exports = destination / "exports"
    exports.mkdir(exist_ok=True)
    options = []
    for number, event in enumerate(included, 1):
        run = event["run"]
        export = exports / run
        options.extend(["-dataset", str(export)])
        if (export / "report.json").exists():
            report = json.loads((export / "report.json").read_bytes())
            if (report["source_run_id"] != run or report["source_manifest_sha256"] != event["manifest_sha256"]
                    or report["development"]["checkpoint_days"] != args.days):
                raise ValueError(f"existing export disagrees with the opening plan for {run}")
            print(f"Capture {number}/{len(included)} export already saved for {run}.", flush=True)
            continue
        print(f"Capture {number}/{len(included)} restoration started for {run}.", flush=True)
        archive = args.archive / f"{run}.tar.gz"
        index_path = args.archive / f"{run}.index.json"
        data = index_path.read_bytes()
        if hashlib.sha256(data).hexdigest() != event["index_sha256"] or sha(archive) != event["archive_sha256"]:
            raise ValueError(f"checkpoint archive/index disagrees with server receipt for {run}")
        index = json.loads(data)
        if index["version"] != 2 or index["run"] != run or index["manifest_sha256"] != event["manifest_sha256"]:
            raise ValueError(f"archive does not carry a V0-only parity receipt for {run}")
        if shutil.disk_usage(destination).free < sum(entry["bytes"] for entry in index["files"].values()) + 10 * 1024**3:
            raise OSError("checkpoint restore needs the uncompressed run plus the 10 GiB local reserve")
        with tempfile.TemporaryDirectory(prefix="restore-", dir=destination) as directory:
            local = Path(directory)
            restore(archive, run, index["files"], local)
            staged = local / "export"
            print(f"Capture {number}/{len(included)} export started for {run}.", flush=True)
            subprocess.run([args.dataset, "-development", "-checkpoint-days", str(args.days),
                            "-dir", local, "-run", run, "-out", staged], check=True)
            staged.rename(export)
        print(f"Capture {number}/{len(included)} export saved for {run}.", flush=True)
    print("Training and validation started.", flush=True)
    subprocess.run([args.trainer, "-development-start", START.date().isoformat(),
                    "-development-days", str(args.days), *options, "-out", result], check=True)
    print("Independent checkpoint audit started.", flush=True)
    audit_opening(destination, args.days)
    print(f"Checkpoint recorded at {result}")


def main():
    import msvcrt
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, choices=(7, 40), required=True)
    for name in ("archive", "dataset", "trainer", "output", "key"):
        parser.add_argument("--" + name, required=True, type=lambda value: Path(value).resolve())
    parser.add_argument("--host", default="192.168.1.162")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / f"checkpoint-{args.days}.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        execute(args)


if __name__ == "__main__":
    main()
