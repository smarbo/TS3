"""Pull verified completed development captures to a Windows archive."""
import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile


def publish(source, destination):
    if os.name != "nt":
        source.rename(destination)
        return
    import ctypes
    from ctypes import wintypes
    move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
    move.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    move.restype = wintypes.BOOL
    movefile_write_through = 0x8
    # Both paths are in the same archive directory. Never replace an existing
    # published copy or allow a cross-volume copy-and-delete.
    if not move(str(source), str(destination), movefile_write_through):
        raise ctypes.WinError(ctypes.get_last_error())


def verify(archive_path, index):
    seen = set()
    with tarfile.open(archive_path, "r|gz") as archive:
        for member in archive:
            expected = index["files"].get(member.name)
            if (expected is None or member.name in seen or not member.isfile()
                    or member.size != expected["bytes"]):
                raise ValueError(f"unexpected archive member {member.name}")
            with archive.extractfile(member) as stream:
                checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            if checksum != expected["sha256"]:
                raise ValueError(f"archive member failed SHA-256: {member.name}")
            seen.add(member.name)
    if seen != set(index["files"]):
        raise ValueError("archive is missing indexed files")
    # Read to the end to check the gzip stream footer, including tar padding.
    import gzip
    with gzip.open(archive_path, "rb") as stream:
        while stream.read(4 * 1024 * 1024):
            pass


def store_index(path, data):
    if path.exists():
        with path.open("r+b") as index:
            if index.read() != data:
                raise ValueError(f"local archive index is different: {path}")
            os.fsync(index.fileno())
        return
    partial = path.with_suffix(".partial")
    with partial.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    publish(partial, path)


def transfer(ssh, destination, run):
    if not re.fullmatch(r"kraken-v3-dev-\d{8}T\d{6}Z-[0-9a-f-]{36}", run):
        raise ValueError("invalid development run identity returned by server")
    data = subprocess.check_output(ssh + ["index", run])
    index = json.loads(data)
    if index["run"] != run or not index["files"]:
        raise ValueError("invalid index from archive server")
    index_sha = hashlib.sha256(data).hexdigest()
    final = destination / (run + ".tar.gz")
    partial = destination / (run + ".tar.gz.partial")
    store_index(destination / (run + ".index.json"), data)
    if not final.exists():
        source_bytes = sum(entry["bytes"] for entry in index["files"].values())
        if shutil.disk_usage(destination).free < source_bytes + 10 * 1024**3:
            raise OSError("Windows archive drive lacks the full transfer allowance and 10 GiB reserve")
        partial.unlink(missing_ok=True)
        with partial.open("xb") as stream:
            subprocess.run(ssh + ["pack", run, index_sha], stdout=stream, check=True)
            stream.flush()
            os.fsync(stream.fileno())
        verify(partial, index)
        publish(partial, final)
    else:
        verify(final, index)
    with final.open("r+b") as stream:
        archive_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        os.fsync(stream.fileno())
    logging.info("Verified %s archive_sha256=%s index_sha256=%s", run, archive_sha, index_sha)
    subprocess.run(ssh + ["release", run, index_sha, archive_sha], check=True)
    logging.info("Server acknowledged release of %s", run)


def pull(args):
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
           "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30",
           "-o", "ServerAliveCountMax=3", "-i", args.key, args.host,
           "python3", "~/prj/TS3-development/archive-server.py"]
    runs = subprocess.check_output(ssh + ["list"], text=True).split()
    if not runs:
        logging.info("No complete capture ready to archive")
    failed = []
    for run in runs:
        try:
            transfer(ssh, args.archive, run)
        except Exception:
            logging.exception("Transfer failed for %s", run)
            failed.append(run)
    subprocess.run(ssh + ["resume"], check=True)
    if failed:
        raise RuntimeError(f"{len(failed)} development runs could not be archived")


def main():
    import msvcrt
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--host", required=True)
    parser.add_argument("--key", required=True)
    args = parser.parse_args()
    args.archive.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=args.archive / "transfer.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
    with (args.archive / "transfer.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            logging.info("A transfer already holds the lock")
            return
        try:
            pull(args)
        except Exception:
            logging.exception("Development archive transfer failed")
            raise


if __name__ == "__main__":
    main()
