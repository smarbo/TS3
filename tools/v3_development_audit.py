"""Independently reconstruct V3-002 checkpoint provenance, folds and scores."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path

MODELS = ("lambda_1", "lambda_10")
FEATURES = ("return60", "displacement300", "rms900", "spread", "book_pressure30", "volatile", "disagreement")
VARIANTS = {model: -1 for model in MODELS}
VARIANTS.update({f"{model}_without_{FEATURES[i]}": i for model in MODELS for i in (0, 1, 4, 5, 6, 3)})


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


def close(reported, expected, name):
    require(math.isclose(reported, expected, rel_tol=1e-9, abs_tol=1e-10), f"metric mismatch: {name}")


def probability(score):
    magnitude = math.exp(-abs(score))
    return 1 / (1 + magnitude) if score >= 0 else magnitude / (1 + magnitude)


def loss(label, score):
    return math.log1p(math.exp(-abs(score))) + max(0, -score if label else score)


def audit_fold_scores(fold, train, val, positives):
    baseline = math.log((positives + 1) / (len(train) - positives + 1))
    for row in val:
        row["scores"] = {"null": baseline}
    require(set(fold["coefficients"]) == set(VARIANTS) == set(fold["fold_transforms"]),
            "model/ablation inventory mismatch")
    # Recreate the trainer's ordered sums, including constant-column fallback,
    # without reading any validation data into the standardization.
    means, variances = [0.0] * 7, [0.0] * 7
    for row in train:
        for i, value in enumerate(row["features"]):
            means[i] += value / len(train)
    for row in train:
        for i, value in enumerate(row["features"]):
            delta = value - means[i]
            variances[i] += delta * delta / len(train)
    scales = [math.sqrt(value) or 1.0 for value in variances]
    for name, excluded in VARIANTS.items():
        transform = fold["fold_transforms"][name]
        beta = fold["coefficients"][name]
        require(len(beta) == 8 and all(map(math.isfinite, beta))
                and transform["excluded"] == excluded, f"wrong coefficient shape or ablation: {name}")
        require(len(transform["mean"]) == len(transform["scale"]) == 7 and
                all(math.isfinite(s) and s > 0 for s in transform["scale"]), f"invalid scale: {name}")
        for i in range(7):
            close(transform["mean"][i], 0 if i == excluded else means[i], f"{name} training mean {i}")
            require(math.isclose(transform["scale"][i], 1 if i == excluded else scales[i],
                                 rel_tol=1e-9), f"metric mismatch: {name} training scale {i}")
        for row in val:
            z = beta[0]
            for i, value in enumerate(row["features"]):
                if i != excluded:
                    z += beta[i + 1] * ((value - transform["mean"][i]) / transform["scale"][i])
            row["scores"][name] = z
    audit_metrics(fold["metrics"], val)
    selected = list(effective(val))
    require(set(fold["effective_null_minus_model_log_loss"]) == set(VARIANTS), "daily improvement inventory mismatch")
    for name in VARIANTS:
        improvement = sum(loss(r["depth_up"], r["scores"]["null"]) - loss(r["depth_up"], r["scores"][name])
                          for r in selected) / len(selected)
        close(fold["effective_null_minus_model_log_loss"][name], improvement, f"{name} daily improvement")


def audit_metrics(reported, rows):
    require(set(reported) == {"null", *VARIANTS}, "metric variant inventory mismatch")
    count = len(rows)
    positive = sum(row["depth_up"] for row in rows)
    nonoverlap = sum(1 for _ in effective(rows))
    for name, value in reported.items():
        require(value["rows"] == count and value["positive"] == positive and value["negative"] == count - positive
                and value["nonoverlapping_episodes"] == nonoverlap, f"{name} metric denominator mismatch")
        close(value["log_loss"], sum(loss(r["depth_up"], r["scores"][name]) for r in rows) / count,
              f"{name} log loss")
        close(value["brier"], sum((probability(r["scores"][name]) - r["depth_up"]) ** 2 for r in rows) / count,
              f"{name} Brier score")


def audit_calibration(calibration, rows, boundary):
    later = [row for row in rows if row["decision"] >= boundary]
    fit = [row for row in rows if row["decision"] < boundary - timedelta(minutes=6) and row["exit"] < boundary]
    selected = list(effective(later))
    n = len(selected)
    positive = sum(row["depth_up"] for row in selected)
    eligible = n >= 1000 and len({r["decision"].date() for r in selected}) >= 30 and min(positive, n - positive) >= 200
    require(set(calibration) == set(MODELS), "calibration model inventory mismatch")
    for name, result in calibration.items():
        require(result["fit_rows"] == len(fit) and result["later_oof_rows"] == len(later)
                and result["later_count_gate"] == eligible, "chronological calibration count mismatch")
        model = result.get("experimental_model")
        if model is None:
            require("experimental_ece" not in result and not result.get("experimental_reliability_buckets"),
                    "unfitted calibration published diagnostics")
            continue
        require(eligible and fit and at(model["fit_until"]) == at(result["fit_until"]) == max(r["exit"] for r in fit),
                "calibration crosses the registered training cutoff")
        a, b = model["intercept"], model["slope"]
        ordered = sorted(selected, key=lambda r: b * r["scores"][name])
        reliability = result["experimental_reliability_buckets"]
        require(len(reliability) == 5, "wrong reliability bucket count")
        ece = 0.0
        for i, bucket in enumerate(reliability):
            sample = ordered[i * n // 5:(i + 1) * n // 5]
            count = len(sample)
            predicted = sum(probability(a + b * row["scores"][name]) for row in sample) / count
            observed = sum(row["depth_up"] for row in sample) / count
            require(bucket["count"] == count >= 200, "reliability count mismatch")
            close(bucket["mean_predicted"], predicted, "bucket predicted mean")
            close(bucket["observed_rate"], observed, "bucket observed rate")
            ece += abs(predicted - observed) * count / n
        close(result["experimental_ece"], ece, "calibration ECE")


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
    scored = []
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
            audit_fold_scores(fold, train, val, positives)
            scored.extend(val)
        else:
            require(fold["status"] == "UNAVAILABLE_EMPTY_VALIDATION_OR_SINGLE_CLASS_TRAINING",
                    "an unavailable fold was scored")
        embargoes.append((val_end, embargo_end))
    if scored:
        audit_metrics(report["oof_all_metrics"], scored)
        audit_metrics(report["oof_effective_metrics"], list(effective(scored)))
    else:
        require("oof_all_metrics" not in report and "oof_effective_metrics" not in report,
                "OOF metrics exist without validation")
    audit_calibration(report["calibration"], scored, start + timedelta(days=10))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    audit(parser.parse_args().result)
    print("V3-002 DATASET, FOLD AND SCORE AUDIT PASSED")


if __name__ == "__main__":
    main()
