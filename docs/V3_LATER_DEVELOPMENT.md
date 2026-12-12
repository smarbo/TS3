# Later V3 development protocol

Registered 2026-12-12 before opening outcomes from the new public Kraken capture. V3-002 uses only the later `kraken-v3-dev-*` cohort. The September acceptance tape, historical replays and engineering smokes remain outside this cohort.

## Methodology audit

- Retain `depth_up_300_v1`: a positive side-correct long depth return before fees and adverse allowance. This asks whether a delayed hypothesis predicts the sign of the executable price component. It can reflect spread/liquidity state as well as movement. The paired midpoint, depth and net fields distinguish those effects. A directional score supplies neither conditional return magnitude nor a cost-clearing forecast.
- Keep five minutes for this replication. Its earlier gross movement was much smaller than friction. The limited exposed sample gives little grounds to pick an alternative horizon. A later horizon test requires a separate prospective hypothesis and comparable causal information.
- Retain paired binary log loss and the Laplace-smoothed base-rate null fitted on exactly the purged model training rows. Log loss rewards predictive probabilities and penalizes confident errors. Brier score, daily coefficients, six predeclared ablations per penalty, and non-overlapping measures show sensitivity to regime and dependence. The null is an unconditional comparator. An improvement over it could still reflect predictable changes in base rate that a simpler causal comparator can capture.
- Reuse the V0 processor and fixed V1/V2 features. The offline join occurs downstream of the recorded tick and quote availability barrier. Each run starts with independent book and feature state. A generation change, unhealthy path, tick gap, missing entry/exit, or missing depth censors the outcome. Pending decisions at the end of a run remain censored, even if another run starts immediately.
- Retain the six-minute decision purge and strict actual exit before validation. The 30-minute embargo after each validation window excludes those rows if they later become eligible for training. Carry both rules across all run boundaries. Ordinals reset per run. Use UTC decisions for sorting and episode selection and preserve the source identity on each row.
- Effective episodes reduce direct horizon overlap. Volatility clustering and common shocks can still correlate them across hours and days. The existing 30-date, 1,000-episode, 200-per-class and five-bucket count floors remain gating criteria. They are sample counts rather than evidence of power. Day resampling gives descriptive development uncertainty. Prospective sealed requirements remain in [the sealed protocol](V3_SEALED_TEST_PROTOCOL.md).
- The Kraken Pro Tier 1 spot schedule still lists 80 bp taker per side as of 2026-12-12. Keep the archived 20+5 long comparison and report the predeclared 10+5 and 80+5 cases. All allowances and fees apply to hypothetical side-correct fill notionals. The V1 evaluator requires a freshly available healthy book after the two-second entry boundary and uses fixed USD 100 reference sizing, displayed depth and a fixed latency. Unobserved queue loss, canceled liquidity, transport delays and feedback can worsen realization. Bearish spot forecasts remain research diagnostics. Recheck the public schedule at any future sealed freeze. [Kraken Pro fees](https://www.kraken.com/pro/fees)

## Frozen calendar

The cohort began with a partial UTC run at 22:27 on 2026-12-12. Use **2026-12-13 00:00 UTC** as the first checkpoint boundary. The first **seven calendar days** close at **2026-12-20 00:00 UTC**. The checkpoint is exploratory. The second checkpoint covers **40 calendar days**, closing at **2027-01-22 00:00 UTC**. Outages stay on the calendar and insufficient coverage can make a checkpoint inconclusive. No daily tuning and no interim opening of labels, returns, scores or class counts. Operational archive verification can replay and hash completed runs without opening its output as research evidence.

Use three initial fit days and one validation fold per following UTC day. Expand training strictly backward in time. For each fold, exclude the six minutes before validation, every training label exiting at/after validation start, and intervals from earlier validation ends through 30 minutes after. Include empty/unusable validation dates in the report. Discard decisions before the checkpoint start and labels exiting at/after the checkpoint end. The first eligible OOF day is December 16. The seven OOF dates from December 16 through December 22 are reserved for fitting a diagnostic Platt calibrator separately for each fixed penalty. Purge the final six minutes and require an actual exit strictly before December 23 00:00 UTC. Later OOF calibration evaluation uses the 30 dates from December 23 through January 21. Use greedily non-overlapping predictions, strict out-of-fold provenance and five equal-count buckets sorted by the fitted score with chronological ties. Do not select a model from calibration results. This evaluates a sequence of expanding refits and cannot substitute for evaluating a single frozen candidate on later data.

Report the existing null and both L2 models on identical paired rows. Use UTC-day blocks for 10,000 paired bootstrap draws with PCG seed pair `(20261212, 3)`. Calculate the all-row and effective metrics for both penalties and all six ablations. Use effective rows for the development cost sensitivities and daily fixed controls. The report is exploratory at both checkpoints. Multi-day training emits no deployable artifact. Any promotion requires a separate frozen artifact and availability binding for **all** source run IDs, an independently justified economic opportunity mapping, and the later unopened sealed period. `NO_TRADE` remains the disposition.

## Capture, archive and audit

Use the clean server checkout `~/prj/TS3-v3` and separate root `~/prj/TS3-development`. The deployed Linux collector was built from `c2b6d3c76e192eaad2d3601f60c4df048c46d877` with Go 1.27.4 and SHA-256 `959637e06aa5cbb00be369596daf78a2b151cf4df36cb70d64fc419540622709`. Initial run ID is `kraken-v3-dev-20261212T222709Z-7cb738a0-b00f-4098-aa45-0c23ebbd1dc3`. The tmux session is `ts3-v3-development`. Check it on the server with:

```sh
d="$HOME/prj/TS3-development"
run=$(cat "$d/current-run")
tmux has-session -t ts3-v3-development
cat "$d/$run/run-report.json"
tail -n 10 "$d/supervisor.log"
df -h "$d"
```

Target UTC midnight with graceful daily rotation and allow the recorder its normal shutdown. Rotations incur a short gap and fresh warm-up. An interrupt triggers a clean close where possible. An unexpected collector failure is retried with a fresh identity after 60 seconds. Interrupted files remain for recovery and incident reporting. The disk guard polls every ten seconds and closes capture around 10 GiB free. The Windows archive job checks for completed clean captures and can resume the supervisor once at least 14 GiB is free.

The server archive helper independently verifies the committed prefix, manifest, durable high-water marks, normalized/state parity and exact row hashes using `v3dataset -development`. Hash-only replay keeps the canonical processing path and avoids writing a second large set of V0 journals. A compressed archive preserves raw segments, live journals, manifest, collector log, and the small audited dataset. Every member is checked against its indexed length and SHA-256 on Windows before the server acknowledges the archive and releases the indexed hot copies. The server retains receipts, run indexes and audited dataset exports in `~/prj/TS3-development/archive-receipts/`. Incomplete or audit-failing captures stay on the server for investigation.

The deployed analysis binary and archive helper come from `2aa264c625bd7b41a3ada01ab767fd468c9e8b15`. On the Windows PC, the archive is in `data/windows-development-archive` relative to the fresh checkout. Task Scheduler runs **TS3 V3 Development Archive** every 30 minutes when the PC is awake, signed in and able to reach the server. The task's initial invocation completed successfully while the first production run was still active. An isolated 20-second public smoke passed server replay, Windows transfer, per-file hash verification and acknowledged hot-file release. That engineering smoke is outside V3-002. Check status in PowerShell:

```powershell
Get-ScheduledTaskInfo -TaskName 'TS3 V3 Development Archive'
Get-Content data/windows-development-archive/transfer.log -Tail 20
```

To intentionally stop collection for maintenance, pause the Windows archive task first so it cannot restart the supervisor, then send TERM to the supervisor PID inside tmux. For an incomplete recording, follow the recovery path in [the V0 runbook](V0_RUNBOOK.md) before attempting manual recovery. Keep the accepted September capture at its existing path.

## Reproduce a development checkpoint

Use a common clean analysis revision for all exports. Include every closed clean run intersecting the checkpoint window for which the archive audit passes. Keep missing/incomplete dates visible in the report, and reconcile any omitted run against the server capture and archive ledger. Multiple input directories may be supplied in any order. The trainer rejects capture overlap, repeated run identities or manifest hashes, duplicated paired decision minutes, incompatible configs and boundary-crossing rows.

```sh
go build -o /path/to/v3dataset ./cmd/v3dataset
go build -o /path/to/v3train ./cmd/v3train
/path/to/v3dataset -development -dir /path/to/captured -run RUN_ID -out /path/to/new-export
/path/to/v3train -development-start 2026-12-13 -development-days 7 \
  -dataset /path/to/first-export -dataset /path/to/second-export -out /path/to/new-checkpoint
```

`rows.jsonl` contains the canonical chronological union. `dataset.json` binds its exact bytes and the ordered source report, manifest and row hashes to the checkpoint boundaries. `report.json` binds the exact union manifest SHA, toolchain and training revision. Reports carry per-run health, per-UTC-date decision/eligibility/paired counts and censor reasons. The historical single-run CLI remains available for the archived V3-001 replication.
