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

Rotate gracefully at UTC midnight or when the active run's reported evidence reaches 8 GiB. The size threshold makes chunks available to the archive worker during a busy day, before one large active run consumes the hot volume. Rotations incur a short gap and fresh warm-up. An interrupt triggers a clean close where possible. An unexpected collector failure is retried with a fresh identity after 60 seconds. Interrupted files remain for recovery and incident reporting. The disk guard polls every ten seconds and closes capture around 10 GiB free. The Windows archive job checks for completed clean captures and can resume the supervisor once at least 14 GiB is free.

The archive helper uses **V0-only** `replay -hash-only`. It verifies the full committed prefix, manifest, durable high-water marks, and normalized/state parity. No label or feature export runs during collection or archival. Each compressed archive preserves the raw segments, live journals, manifest, collector log, and a parity stamp. The Windows worker verifies the indexed length and SHA-256 of every member. The server validates the member allowlist and rehashes every hot file before writing the acknowledgment and releasing the hot files. The server syncs the capture root before marking release complete. A replay failure or incomplete capture leaves its files on the hot volume for investigation. The server retains receipts, indexes and parity stamps in `~/prj/TS3-development/archive-receipts/`.

On the Windows PC, the archive is in `data/windows-development-archive` relative to the fresh checkout. Task Scheduler runs **TS3 V3 Development Archive** every 30 minutes while the PC is awake, signed in, and able to reach the server. If the PC is offline, the collector continues on server storage until the disk guard closes it. Capture can resume with a fresh run ID after archives release enough storage to reach 14 GiB free. Disk stops and reconnects are recorded and can reduce checkpoint coverage.

The server runs archive verification, packing, and release at lower CPU priority and requests idle I/O priority. This gives capture work precedence where the Linux scheduler supports it. The recorder, status requests, and resume command retain their normal priority. Windows flushes the verified archive and index and publishes them with a same-directory write-through move before requesting release. A failed move or flush keeps the server copy. Status includes the active run's evidence-byte total and the three storage thresholds. Check status in PowerShell from the checkout:

```powershell
Get-ScheduledTaskInfo -TaskName 'TS3 V3 Development Archive'
Get-Content data/windows-development-archive/transfer.log -Tail 20
$key = Join-Path $env:USERPROFILE '.ssh/dispatch_ai_elitedesk_ed25519'
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -i $key 192.168.1.162 python3 '~/prj/TS3-development/archive-server.py' status |
  ConvertFrom-Json | ConvertTo-Json -Depth 5
```

To pause collection, create `~/prj/TS3-development/maintenance`. The supervisor closes the collector on its next disk check and the archive worker can still drain completed runs. Remove the marker to allow the next Windows archive task to resume capture. For an incomplete recording, follow the recovery path in [the V0 runbook](V0_RUNBOOK.md). Keep the accepted September capture at its existing path.

## Reproduce a development checkpoint

Use the Windows checkpoint runner from a clean analysis build to capture the full server archive inventory before labels are generated. It waits for any intersecting completed capture still being archived, records incomplete omissions, binds selected inputs to their receipts and the binaries to exact digests, and restores one run at a time. The exporter and trainer separately refuse unregistered or premature openings. The exporter only forms decisions on or after the first registered UTC date and processes research ticks strictly before the checkpoint end. The 40-day trainer checks the effective-day, episode and class floors before fitting a model. Multiple input directories may be supplied in any order. The trainer rejects capture overlap, repeated run identities or manifest hashes, duplicated paired decision minutes, incompatible configs and boundary-crossing rows.

```powershell
$key = Join-Path $env:USERPROFILE '.ssh/dispatch_ai_elitedesk_ed25519'
$python = Join-Path $env:USERPROFILE 'AppData/Local/Python/bin/python.exe'
& $python tools/v3_checkpoint.py --days 7 --key $key --archive data/windows-development-archive `
  --dataset data/checkpoint-tools/v3dataset.exe --trainer data/checkpoint-tools/v3train.exe --output data/checkpoints
```

Use `--days 40` only for the registered January checkpoint. Before accepting a completed result, the runner checks its capture inventory against the frozen opening plan and verifies that the joined row hash equals the exact chronological union of the retained per-run exports. After the independent audit passes, `validation-receipt.json` binds the opening plan, dataset manifest and result report. Repeated invocations verify those commitments and reuse the audited result. A surviving result directory or validation receipt with missing result files stops before fitting. Recover the original result files before retrying. On Linux the lower-level commands are:

```sh
go build -o /path/to/v3dataset ./cmd/v3dataset
go build -o /path/to/v3train ./cmd/v3train
/path/to/v3dataset -development -checkpoint-days 7 -dir /path/to/captured -run RUN_ID -out /path/to/new-export
/path/to/v3train -development-start 2026-12-13 -development-days 7 \
  -dataset /path/to/first-export -dataset /path/to/second-export -out /path/to/new-checkpoint
```

`rows.jsonl` contains the canonical chronological union. `dataset.json` binds its exact bytes and the ordered source report, manifest and row hashes to the checkpoint boundaries. `report.json` binds the exact union manifest SHA, toolchain and training revision. Reports carry per-run health, per-UTC-date decision/eligibility/paired counts and censor reasons. The historical single-run CLI remains available for the archived V3-001 replication.

The checkpoint runner audits the saved output independently after fitting. To repeat verification without fitting, use the Windows Python path above and run `& $python tools/v3_development_audit.py data/checkpoints/v3-002-7d/result`. The auditor checks joined bytes, source and endpoint provenance to nanosecond precision, effective sample counts and UTC fold membership. It recomputes training-only feature means and scales, checks that the fitted parameters are stationary under their registered penalties, and reproduces OOF log loss, Brier scores and diagnostic calibration buckets. The saved parameters serve reproducibility and remain development-only.

The device has checkpoint follow-ups for December 20 and January 22. They check the archive inventory before opening and stop after the respective audited result. The 40-day follow-ups can continue through January 31, allowing time for the per-run replay exports. A simulated UTC rollover fixture verifies a five-second end-of-day close followed by a fresh identity and a 24-hour duration. Separate fixtures verify low-disk close and the restart threshold.

### Run a long checkpoint in the background

From the Windows checkout, first check archive readiness and the registered UTC deadline. Use the same capture and checkpoint options as the foreground invocation. The worker takes an exclusive per-checkpoint lock and can retain completed exports between attempts. Each attempt uses fresh log files.

```powershell
$days = 40
$key = Join-Path $env:USERPROFILE '.ssh/dispatch_ai_elitedesk_ed25519'
$python = Join-Path $env:USERPROFILE 'AppData/Local/Python/bin/python.exe'
$script = (Get-Item tools/v3_checkpoint.py).FullName
$argsText = '-B "{0}" --days {1} --key "{2}" --archive data/windows-development-archive --dataset data/checkpoint-tools/v3dataset.exe --trainer data/checkpoint-tools/v3train.exe --output data/checkpoints' -f $script,$days,$key
$pattern = '--days\s+{0}(?:\s|$)' -f $days
$running = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
  Where-Object { $_.CommandLine -like "*$script*" -and $_.CommandLine -match $pattern }
if ($running) {
  $running | Select-Object ProcessId,CreationDate
} else {
  $logs = New-Item -ItemType Directory -Force data/checkpoints/logs
  $stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ')
  $log = Join-Path $logs.FullName "v3-002-${days}d-$stamp"
  Start-Process -FilePath $python -ArgumentList $argsText -WorkingDirectory (Get-Location).Path -WindowStyle Hidden `
    -RedirectStandardOutput "$log.out" -RedirectStandardError "$log.err" -PassThru
}
```

Use the process lookup above and read the latest attempt logs with `Get-ChildItem data/checkpoints/logs -Filter "v3-002-${days}d-*" | Sort-Object LastWriteTime -Descending | Select-Object -First 2 | ForEach-Object { Get-Content -LiteralPath $_.FullName -Tail 10 }`. A live worker can take time to restore and replay a full capture between progress lines. A completed, audited result has `validation-receipt.json` under its checkpoint directory.

During the pre-checkpoint rollout at 22:56 UTC on December 12, the initial partial run closed at ordinal 195,109. Its V0-only parity replay passed, Windows verified the archive, and the server acknowledged and synced hot-file release. An independent restore and Windows V0 replay reproduced the Linux result. The successor `kraken-v3-dev-20261212T225652Z-6e20a150-c812-4d41-8baa-f5a8de009904` started from a fresh epoch. The initial partial run ended before the V3-002 calendar window. Operational rollouts and parity audits do not open development outcomes.

At 23:18 UTC that successor's availability watchdog withdrew the gate after tick lag reached 2.09 seconds. It stopped with an incomplete manifest and 369,114 committed ordinals. Its files remain in the server development root. The size-aware supervisor was verified in place, and `kraken-v3-dev-20261212T231952Z-42da9b94-4064-42e1-a7a5-53fcdf120e4b` restarted at 23:19:52 UTC. It admitted the predecessor gap before entering a new healthy epoch at 23:20:03 UTC. Both events preceded the registered development window.
