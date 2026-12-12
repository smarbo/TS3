"""Independently reconstruct a V3-002 checkpoint's provenance and fold membership."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path


def at(value):
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, description):
    if not condition:
        raise ValueError(description)


def membership(rows):
    return sha("".join(f"{row['run_id']}:{row['decision_ordinal']}\n" for row in rows).encode())


def effective(rows):
    last_exit = datetime.min.replace(tzinfo=timezone.utc)
    for row in rows:
        if row["decision"] >= last_exit:
            yield row
            last_exit = row["exit"]


def audit(result):
    data = (result / "dataset.json").read_bytes()
    dataset = json.loads(data)
    report = json.loads((result / "report.json").read_bytes())
    require(report["dataset_manifest_sha256"] == sha(data), "dataset manifest digest mismatch")
    start, end = at(dataset["start"]), at(dataset["end_exclusive"])
    days = (end - start).days
    require(start.isoformat() == "2026-12-13T00:00:00+00:00" and days in (7, 40)
            and end - start == timedelta(days=days), "unregistered checkpoint window")
    require(dataset["protocol"] == "v3.development.utc.v1", "unexpected protocol")
    runs, seen_hashes = {}, set()
    last_capture = datetime.min.replace(tzinfo=timezone.utc)
    for source in dataset["inputs"]:
        run, verified = source["run_id"], source["run"]
        first, last = at(verified["first_usable"]), at(verified["last_usable"])
        manifest = source["manifest_sha256"]
        require(run not in runs and manifest not in seen_hashes and last_capture < first < last,
                "duplicate/overlapping capture inventory")
        require(first < end and last >= start and verified["checkpoint_days"] == days
                and verified["capture"]["status"] == "COMPLETE", "capture outside checkpoint or incomplete")
        last_capture = last
        seen_hashes.add(manifest)
        runs[run] = first, last, manifest
    raw = (result / "rows.jsonl").read_bytes()
    require(sha(raw) == dataset["rows_sha256"], "joined row digest mismatch")
    rows, previous_minute, ordinals = [], None, {}
    for line in raw.splitlines():
        row = json.loads(line)
        decision, entry, exit_at = (at(row[k]) for k in ("decision_time", "entry_time", "exit_time"))
        run = row["run_id"]
        minute = decision.replace(second=0, microsecond=0)
        ordinal = int(row["decision_ordinal"])
        first, last, manifest = runs[run]
        require(row["source_manifest_sha256"] == manifest and first <= decision < exit_at <= last,
                "row does not bind its source or crosses a run")
        require(start <= decision and exit_at < end and
                (previous_minute is None or previous_minute < minute) and ordinal > ordinals.get(run, 0),
                "duplicate or out-of-window decision")
        require(0 < int(row["quote_book_ordinal"]) <= ordinal and int(row["quote_generation"]) > 0
                and 2 <= (entry - decision).total_seconds() <= 4
                and 300 <= (exit_at - entry).total_seconds() <= 302, "invalid quote or endpoint provenance")
        require(row["depth_up"] == (row["long_depth_bps"] > 0), "target label mismatch")
        row.update(decision=decision, exit=exit_at)
        rows.append(row)
        previous_minute, ordinals[run] = minute, ordinal
    selected = list(effective(rows))
    require(report["rows"] == len(rows) and report["effective_episodes"] == len(selected)
            and report["effective_days"] == len({row["decision"].date() for row in selected})
            and report["effective_positive"] == sum(row["depth_up"] for row in selected), "coverage mismatch")
    below_floor = days == 40 and (report["effective_days"] < 30 or len(selected) < 1000
                                  or min(report["effective_positive"], len(selected) - report["effective_positive"]) < 200)
    folds = report["folds"] or []
    if below_floor:
        require(not folds and report["disposition"] == "INSUFFICIENT_DEVELOPMENT_EPISODES_OR_CLASSES_NO_TRADE",
                "fit below registered sample floors")
        return
    require(len(folds) == days - 3, "fold calendar incomplete")
    embargoes = []
    for offset, fold in enumerate(folds, 3):
        val_start = start + timedelta(days=offset)
        val_end = val_start + timedelta(days=1)
        cutoff = val_start - timedelta(minutes=6)
        embargo_end = val_end + timedelta(minutes=30)
        require(fold["index"] == offset - 3 and at(fold["train_start"]) == start
                and at(fold["train_cutoff"]) == cutoff and at(fold["purge_start"]) == cutoff
                and at(fold["validation_start"]) == val_start and at(fold["validation_end"]) == val_end
                and at(fold["embargo_end"]) == embargo_end, "incorrect fold time boundary")
        train = [r for r in rows if r["decision"] < cutoff and r["exit"] < val_start
                 and not any(a <= r["decision"] < b for a, b in embargoes)]
        val = [r for r in rows if val_start <= r["decision"] < val_end]
        require(fold["train_membership_sha256"] == membership(train) and fold["train_rows"] == len(train)
                and fold["validation_membership_sha256"] == membership(val) and fold["validation_rows"] == len(val),
                "fold membership differs from independent purge/embargo")
        positives = sum(r["depth_up"] for r in train)
        require(fold["train_positive"] == positives, "training class count mismatch")
        if train:
            require(at(fold["train_max_exit"]) == max(r["exit"] for r in train), "training label cutoff mismatch")
        if val and 0 < positives < len(train):
            require(fold["status"] == "SCORED" and fold["effective_validation_rows"] == len(list(effective(val))),
                    "validation eligibility mismatch")
        else:
            require(fold["status"] == "UNAVAILABLE_EMPTY_VALIDATION_OR_SINGLE_CLASS_TRAINING",
                    "an unavailable fold was scored")
        embargoes.append((val_end, embargo_end))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    audit(parser.parse_args().result)
    print("V3-002 DATASET AND FOLD AUDIT PASSED")


if __name__ == "__main__":
    main()
