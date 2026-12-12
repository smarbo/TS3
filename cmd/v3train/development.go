package main

import (
	"bufio"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"math"
	"math/rand/v2"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"time"

	"ts3/internal/domain"
	"ts3/internal/soakreport"
	"ts3/internal/v3"
)

type developmentInput struct {
	RunID       string            `json:"run_id"`
	ReportSHA   string            `json:"report_sha256"`
	ManifestSHA string            `json:"manifest_sha256"`
	RowsSHA     string            `json:"rows_sha256"`
	Run         v3.DevelopmentRun `json:"run"`
}

type inputRows struct {
	report datasetReport
	rows   []v3.Row
}

type developmentDataset struct {
	Protocol string             `json:"protocol"`
	Start    time.Time          `json:"start"`
	End      time.Time          `json:"end_exclusive"`
	RowsSHA  string             `json:"rows_sha256"`
	Inputs   []developmentInput `json:"inputs"`
}

func joinDevelopment(inputs []inputRows, start, end time.Time) ([]v3.Row, []developmentInput, error) {
	for _, input := range inputs {
		run := input.report.Development
		if run == nil || !v3.IsDevelopmentRun(input.report.SourceRunID) ||
			run.Capture.RunID != input.report.SourceRunID || run.Capture.Status != soakreport.Complete ||
			!v3.RevisionSHA(run.Capture.CodeRevision) || !v3.RevisionSHA(input.report.AnalysisRevision) ||
			run.Capture.ConfigSHA256 == "" || run.FirstUsable.IsZero() ||
			!run.LastUsable.After(run.FirstUsable) || run.FirstUsable.Before(time.Date(2026, 12, 12, 0, 0, 0, 0, time.UTC)) ||
			!run.FirstUsable.Before(end) || run.LastUsable.Before(start) {
			return nil, nil, fmt.Errorf("invalid or out-of-window development input %q", input.report.SourceRunID)
		}
	}
	sort.Slice(inputs, func(i, j int) bool {
		return inputs[i].report.Development.FirstUsable.Before(inputs[j].report.Development.FirstUsable)
	})
	var rows []v3.Row
	var sources []developmentInput
	seenRuns, seenManifests := map[string]bool{}, map[string]bool{}
	var lastCapture, lastDecisionMinute time.Time
	var schema v3.Row
	for _, input := range inputs {
		r := input.report
		d := r.Development
		if seenRuns[r.SourceRunID] || seenManifests[r.SourceManifestSHA] ||
			!d.FirstUsable.After(lastCapture) || d.Capture.ConfigSHA256 != inputs[0].report.Development.Capture.ConfigSHA256 ||
			r.AnalysisRevision != inputs[0].report.AnalysisRevision {
			return nil, nil, fmt.Errorf("duplicate/overlapping chronology or mixed analysis/capture config at %q", r.SourceRunID)
		}
		seenRuns[r.SourceRunID], seenManifests[r.SourceManifestSHA] = true, true
		lastCapture = d.LastUsable
		sources = append(sources, developmentInput{r.SourceRunID, r.ReportSHA, r.SourceManifestSHA, r.DatasetSHA, *d})
		var ordinal uint64
		for _, row := range input.rows {
			minute := row.DecisionTime.UTC().Truncate(time.Minute)
			if row.DecisionTime.Before(d.FirstUsable) || row.ExitTime.After(d.LastUsable) ||
				row.EntryTime.Before(row.DecisionTime.Add(2*time.Second)) ||
				row.EntryTime.After(row.DecisionTime.Add(4*time.Second)) ||
				row.ExitTime.Before(row.EntryTime.Add(300*time.Second)) ||
				row.ExitTime.After(row.EntryTime.Add(302*time.Second)) ||
				row.DecisionOrdinal <= ordinal || !minute.After(lastDecisionMinute) ||
				row.QuoteBookOrdinal == 0 || row.QuoteBookOrdinal > row.DecisionOrdinal ||
				row.QuoteGeneration == 0 || row.DepthUp != (row.LongDepthBps > 0) ||
				row.LongNetPositive != (row.LongNetBps > 0) {
				return nil, nil, fmt.Errorf("invalid or duplicate episode %s:%d", row.RunID, row.DecisionOrdinal)
			}
			ordinal, lastDecisionMinute = row.DecisionOrdinal, minute
			if schema.RunID == "" {
				schema = row
			}
			if row.V1ConfigSHA == "" || row.V2ConfigSHA == "" ||
				row.V1ConfigSHA != schema.V1ConfigSHA || row.V2ConfigSHA != schema.V2ConfigSHA ||
				row.V1FeatureVersion != schema.V1FeatureVersion || row.SignalVersions != schema.SignalVersions {
				return nil, nil, fmt.Errorf("mixed feature configuration in %q", row.RunID)
			}
			if !row.DecisionTime.Before(start) && row.ExitTime.Before(end) {
				rows = append(rows, row)
			}
		}
	}
	return rows, sources, nil
}

type dailyFit struct {
	v3.Fold
	TrainRows                int                      `json:"train_rows"`
	TrainPositive            int                      `json:"train_positive"`
	TrainSHA                 string                   `json:"train_membership_sha256"`
	TrainMaxExit             time.Time                `json:"train_max_exit,omitempty"`
	ValidationRows           int                      `json:"validation_rows"`
	ValidationSHA            string                   `json:"validation_membership_sha256"`
	EffectiveRows            int                      `json:"effective_validation_rows"`
	Status                   string                   `json:"status"`
	Metrics                  map[string]v3.Metrics    `json:"metrics,omitempty"`
	EffectiveNullImprovement map[string]float64       `json:"effective_null_minus_model_log_loss,omitempty"`
	Coefficients             map[string][8]float64    `json:"coefficients,omitempty"`
	Transforms               map[string]foldTransform `json:"fold_transforms,omitempty"`
	Controls                 map[string]control       `json:"effective_cost_controls_20_plus_5,omitempty"`
}

type foldTransform struct {
	Mean     [7]float64 `json:"mean"`
	Scale    [7]float64 `json:"scale"`
	Excluded int        `json:"excluded"`
}

func membershipSHA(rows []v3.Row) string {
	h := sha256.New()
	for _, row := range rows {
		fmt.Fprintf(h, "%s:%d\n", row.RunID, row.DecisionOrdinal)
	}
	return fmt.Sprintf("%x", h.Sum(nil))
}

type calibrationCheck struct {
	Reason   string              `json:"reason"`
	FitRows  int                 `json:"fit_rows"`
	LaterOOF int                 `json:"later_oof_rows"`
	Eligible bool                `json:"later_count_gate"`
	FitUntil time.Time           `json:"fit_until,omitempty"`
	Model    *v3.Platt           `json:"experimental_model,omitempty"`
	Buckets  []reliabilityBucket `json:"experimental_reliability_buckets,omitempty"`
	ECE      *float64            `json:"experimental_ece,omitempty"`
}

type developmentResult struct {
	DatasetManifestSHA string                      `json:"dataset_manifest_sha256"`
	Revision           string                      `json:"training_revision"`
	GoVersion          string                      `json:"go_version"`
	Rows               int                         `json:"rows"`
	DaysWithRows       int                         `json:"days_with_rows"`
	EffectiveDays      int                         `json:"effective_days"`
	Effective          int                         `json:"effective_episodes"`
	EffectivePositive  int                         `json:"effective_positive"`
	Folds              []dailyFit                  `json:"folds"`
	OOFAll             map[string]v3.Metrics       `json:"oof_all_metrics,omitempty"`
	OOFEffective       map[string]v3.Metrics       `json:"oof_effective_metrics,omitempty"`
	Improvement        map[string]improvement      `json:"effective_utc_day_bootstrap,omitempty"`
	CostScenarios      map[string]costScenario     `json:"effective_always_long_scenarios,omitempty"`
	Calibration        map[string]calibrationCheck `json:"calibration"`
	Disposition        string                      `json:"disposition"`
}

type improvement struct {
	Days int     `json:"days"`
	Mean float64 `json:"mean_null_minus_model_nats"`
	P025 float64 `json:"percentile_2_5"`
	P975 float64 `json:"percentile_97_5"`
}

type costScenario struct {
	Rows     int     `json:"rows"`
	Positive int     `json:"net_positive"`
	Mean     float64 `json:"mean_net_bps"`
}

func developmentDiagnostics(rows []v3.Row, scores map[string][]float64, selected []int) (map[string]improvement, map[string]costScenario) {
	type block struct {
		n    int
		loss map[string]float64
	}
	var blocks []block
	var date string
	scenarios := map[string]costScenario{}
	for _, j := range selected {
		row := rows[j]
		if d := row.DecisionTime.UTC().Format(time.DateOnly); d != date {
			blocks = append(blocks, block{loss: map[string]float64{}})
			date = d
		}
		current := &blocks[len(blocks)-1]
		current.n++
		null := v3.LogLoss(row.DepthUp, scores["null"][j])
		for _, name := range []string{"lambda_1", "lambda_10"} {
			current.loss[name] += null - v3.LogLoss(row.DepthUp, scores[name][j])
		}
		for _, fee := range []int{10, 20, 80} {
			key := fmt.Sprintf("%d_plus_5", fee)
			scenario := scenarios[key]
			// The paired long includes no borrow. Frozen depth minus net
			// is proportional to the combined fee and allowance rate.
			net := row.LongDepthBps - (row.LongDepthBps-row.LongNetBps)*float64(fee+5)/25
			scenario.Rows++
			if net > 0 {
				scenario.Positive++
			}
			scenario.Mean += net / float64(len(selected))
			scenarios[key] = scenario
		}
	}
	result := map[string]improvement{}
	for _, name := range []string{"lambda_1", "lambda_10"} {
		if len(blocks) < 2 {
			continue
		}
		total := 0.0
		for _, b := range blocks {
			total += b.loss[name]
		}
		rng := rand.New(rand.NewPCG(20261212, 3))
		draws := make([]float64, 10000)
		for i := range draws {
			sum, count := 0.0, 0
			for range blocks {
				b := blocks[rng.IntN(len(blocks))]
				sum += b.loss[name]
				count += b.n
			}
			draws[i] = sum / float64(count)
		}
		sort.Float64s(draws)
		result[name] = improvement{len(blocks), total / float64(len(selected)), draws[249], draws[9749]}
	}
	return result, scenarios
}

func developmentCoverage(rows []v3.Row) developmentResult {
	result := developmentResult{
		Revision: revision(), GoVersion: runtime.Version(), Rows: len(rows),
		Calibration: map[string]calibrationCheck{},
		Disposition: "DEVELOPMENT_ONLY_NO_PROMOTION_NO_TRADE",
	}
	dates := map[string]bool{}
	for _, row := range rows {
		dates[row.DecisionTime.UTC().Format(time.DateOnly)] = true
	}
	result.DaysWithRows = len(dates)
	effectiveDates := map[string]bool{}
	for _, i := range v3.NonoverlapIndices(rows) {
		result.Effective++
		effectiveDates[rows[i].DecisionTime.UTC().Format(time.DateOnly)] = true
		if rows[i].DepthUp {
			result.EffectivePositive++
		}
	}
	result.EffectiveDays = len(effectiveDates)
	return result
}

func fitDevelopment(rows []v3.Row, folds []v3.Fold, calibrationStart time.Time) (developmentResult, error) {
	result := developmentCoverage(rows)
	var allValidation []v3.Row
	allScores := map[string][]float64{}
	oof := map[string][]v3.OOFPrediction{}
	for _, fold := range folds {
		train, val := v3.Select(rows, fold.Train), v3.Select(rows, fold.Validation)
		daily := dailyFit{Fold: fold, TrainRows: len(train), ValidationRows: len(val),
			TrainPositive: countPositive(train), TrainSHA: membershipSHA(train),
			ValidationSHA: membershipSHA(val), Status: "SCORED"}
		for _, row := range train {
			if row.ExitTime.After(daily.TrainMaxExit) {
				daily.TrainMaxExit = row.ExitTime
			}
		}
		if len(val) == 0 || daily.TrainPositive == 0 || daily.TrainPositive == len(train) {
			daily.Status = "UNAVAILABLE_EMPTY_VALIDATION_OR_SINGLE_CLASS_TRAINING"
			result.Folds = append(result.Folds, daily)
			continue
		}
		null, err := v3.BaseRateScore(train)
		if err != nil {
			return result, err
		}
		scores := map[string][]float64{"null": predict(val, func(v3.Row) float64 { return null })}
		daily.Coefficients = map[string][8]float64{}
		daily.Transforms = map[string]foldTransform{}
		for _, lambda := range []float64{1, 10} {
			name := fmt.Sprintf("lambda_%g", lambda)
			standardizer, beta, err := v3.FitLogisticFold(train, fold.ValidationStart, lambda, -1)
			if err != nil {
				return result, fmt.Errorf("fold %d %s: %w", fold.Index, name, err)
			}
			daily.Coefficients[name] = beta
			daily.Transforms[name] = foldTransform{standardizer.Mean, standardizer.Scale, -1}
			scores[name] = predict(val, func(r v3.Row) float64 { return v3.Score(beta, standardizer, r, -1) })
			for i, row := range val {
				oof[name] = append(oof[name], v3.OOFPrediction{RunID: row.RunID,
					DecisionOrdinal: row.DecisionOrdinal, DecisionTime: row.DecisionTime, ExitTime: row.ExitTime,
					ValidationStart: fold.ValidationStart, ValidationEnd: fold.ValidationEnd,
					TrainMaxExit: daily.TrainMaxExit, Fold: fold.Index, Score: scores[name][i], Label: row.DepthUp})
			}
			for _, excluded := range []int{0, 1, 4, 5, 6, 3} {
				s, b, err := v3.FitLogisticFold(train, fold.ValidationStart, lambda, excluded)
				if err != nil {
					return result, fmt.Errorf("fold %d %s ablation %s: %w", fold.Index, name, v3.FeatureNames[excluded], err)
				}
				variant := name + "_without_" + v3.FeatureNames[excluded]
				daily.Coefficients[variant] = b
				daily.Transforms[variant] = foldTransform{s.Mean, s.Scale, excluded}
				scores[variant] = predict(val, func(r v3.Row) float64 {
					return v3.Score(b, s, r, excluded)
				})
			}
		}
		effective := v3.NonoverlapIndices(val)
		effectiveRows := v3.Select(val, effective)
		daily.EffectiveRows = len(effectiveRows)
		daily.Controls = controls(effectiveRows)
		allValidation = append(allValidation, val...)
		for name, values := range scores {
			allScores[name] = append(allScores[name], values...)
		}
		daily.Metrics, err = cohortMetrics(val, scores, nil)
		if err != nil {
			return result, err
		}
		metrics, err := cohortMetrics(val, scores, effective)
		if err != nil {
			return result, err
		}
		daily.EffectiveNullImprovement = map[string]float64{}
		for name, m := range metrics {
			if name != "null" {
				daily.EffectiveNullImprovement[name] = metrics["null"].LogLoss - m.LogLoss
			}
		}
		result.Folds = append(result.Folds, daily)
	}
	if len(allValidation) > 0 {
		var err error
		result.OOFAll, err = cohortMetrics(allValidation, allScores, nil)
		if err != nil {
			return result, err
		}
		selected := v3.NonoverlapIndices(allValidation)
		result.OOFEffective, err = cohortMetrics(allValidation, allScores, selected)
		if err != nil {
			return result, err
		}
		result.Improvement, result.CostScenarios = developmentDiagnostics(allValidation, allScores, selected)
	}
	for _, name := range []string{"lambda_1", "lambda_10"} {
		result.Calibration[name] = checkCalibration(oof[name], calibrationStart)
	}
	return result, nil
}

func cohortMetrics(rows []v3.Row, scores map[string][]float64, indices []int) (map[string]v3.Metrics, error) {
	cohort := rows
	if indices != nil {
		cohort = v3.Select(rows, indices)
	}
	result := map[string]v3.Metrics{}
	for name, values := range scores {
		scoresForCohort := values
		if indices != nil {
			scoresForCohort = make([]float64, len(indices))
			for i, j := range indices {
				scoresForCohort[i] = values[j]
			}
		}
		m, err := v3.Evaluate(cohort, scoresForCohort)
		if err != nil {
			return nil, err
		}
		result[name] = m
	}
	return result, nil
}

type reliabilityBucket struct {
	Count    int     `json:"count"`
	Mean     float64 `json:"mean_predicted"`
	Observed float64 `json:"observed_rate"`
}

func checkCalibration(oof []v3.OOFPrediction, boundary time.Time) calibrationCheck {
	var fit, later []v3.OOFPrediction
	for _, p := range oof {
		if !p.DecisionTime.Before(boundary) {
			later = append(later, p)
		} else if p.DecisionTime.Before(boundary.Add(-6*time.Minute)) && p.ExitTime.Before(boundary) {
			fit = append(fit, p)
		}
	}
	result := calibrationCheck{FitRows: len(fit), LaterOOF: len(later)}
	result.Eligible, result.Reason = v3.CalibrationEligible(later)
	if !result.Eligible {
		return result
	}
	p, err := v3.FitPlatt(fit, boundary)
	if err != nil {
		result.Reason = err.Error()
		return result
	}
	result.FitUntil = p.FitUntil
	result.Model = &p
	var selected []v3.OOFPrediction
	var lastExit time.Time
	for _, pred := range later {
		if !pred.DecisionTime.Before(lastExit) {
			selected = append(selected, pred)
			lastExit = pred.ExitTime
		}
	}
	sort.SliceStable(selected, func(i, j int) bool {
		return p.Slope*selected[i].Score < p.Slope*selected[j].Score
	})
	ece := 0.0
	for i := 0; i < 5; i++ {
		bucket := selected[i*len(selected)/5 : (i+1)*len(selected)/5]
		b := reliabilityBucket{Count: len(bucket)}
		for _, row := range bucket {
			b.Mean += 1 / (1 + math.Exp(-(p.Intercept + p.Slope*row.Score)))
			if row.Label {
				b.Observed++
			}
		}
		b.Mean /= float64(b.Count)
		b.Observed /= float64(b.Count)
		ece += math.Abs(b.Mean-b.Observed) * float64(b.Count) / float64(len(selected))
		result.Buckets = append(result.Buckets, b)
	}
	result.ECE = &ece
	result.Reason = "exploratory chronologically evaluated calibration; uncertainty and promotion review remain required"
	return result
}

func runDevelopment(dirs []string, start time.Time, days int, out string) error {
	end, err := v3.OpenDevelopmentWindow(start, days, time.Now())
	if err != nil {
		return err
	}
	var inputs []inputRows
	for _, dir := range dirs {
		rows, report, err := readDataset(dir, days)
		if err != nil {
			return fmt.Errorf("%s: %w", dir, err)
		}
		inputs = append(inputs, inputRows{report, rows})
	}
	rows, sources, err := joinDevelopment(inputs, start, end)
	if err != nil {
		return err
	}
	folds, err := v3.MultiDayFolds(rows, start, days)
	if err != nil {
		return err
	}
	result := developmentCoverage(rows)
	if days == 40 && (result.EffectiveDays < 30 || result.Effective < 1000 ||
		result.EffectivePositive < 200 || result.Effective-result.EffectivePositive < 200) {
		result.Disposition = "INSUFFICIENT_DEVELOPMENT_EPISODES_OR_CLASSES_NO_TRADE"
	} else {
		result, err = fitDevelopment(rows, folds, start.AddDate(0, 0, 10))
		if err != nil {
			return err
		}
	}
	staging, err := os.MkdirTemp(filepath.Dir(out), ".v3-development-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(staging)
	f, err := os.OpenFile(filepath.Join(staging, "rows.jsonl"), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0644)
	if err != nil {
		return err
	}
	h := sha256.New()
	w := bufio.NewWriter(io.MultiWriter(f, h))
	for _, row := range rows {
		b, err := domain.CanonicalJSON(row)
		if err != nil {
			f.Close()
			return err
		}
		if _, err := w.Write(append(b, '\n')); err != nil {
			f.Close()
			return err
		}
	}
	if err := errors.Join(w.Flush(), f.Sync(), f.Close()); err != nil {
		return err
	}
	manifest := developmentDataset{v3.DevelopmentProtocol, start, end, fmt.Sprintf("%x", h.Sum(nil)), sources}
	b, err := domain.CanonicalJSON(manifest)
	if err != nil {
		return err
	}
	b = append(b, '\n')
	if err := os.WriteFile(filepath.Join(staging, "dataset.json"), b, 0644); err != nil {
		return err
	}
	result.DatasetManifestSHA = fmt.Sprintf("%x", sha256.Sum256(b))
	b, err = domain.CanonicalJSON(result)
	if err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(staging, "report.json"), append(b, '\n'), 0644); err != nil {
		return err
	}
	return os.Rename(staging, out)
}
