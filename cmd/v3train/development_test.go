package main

import (
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"ts3/internal/soakreport"
	"ts3/internal/v3"
)

func syntheticInput(day time.Time, index int) inputRows {
	run := fmt.Sprintf("kraken-v3-dev-fixture-%02d", index)
	revision := fmt.Sprintf("%040x", index+1)
	d := &v3.DevelopmentRun{FirstUsable: day, LastUsable: day.Add(24*time.Hour - time.Second),
		Capture: soakreport.Report{RunID: run, Status: soakreport.Complete, CodeRevision: revision, ConfigSHA256: "constant"}}
	var rows []v3.Row
	for i := range 42 {
		at := day.Add(2*time.Hour + time.Duration(i)*10*time.Minute)
		positive := (i+index)%3 != 0
		value := float64((i + index) % 5)
		if !positive {
			value = -value
		}
		rows = append(rows, v3.Row{RunID: run, DecisionOrdinal: uint64(i + 10), QuoteBookOrdinal: uint64(i + 9),
			QuoteGeneration: 1, DecisionTime: at, EntryTime: at.Add(2 * time.Second),
			ExitTime: at.Add(302 * time.Second), V1ConfigSHA: "v1", V2ConfigSHA: "v2",
			DepthUp: positive, LongDepthBps: valueForLabel(positive), LongNetBps: valueForLabel(positive) - 50,
			Features: [7]float64{value, float64(i % 4), float64(i % 6), float64(i % 2), float64(i % 3), 0, -1}})
	}
	return inputRows{datasetReport{SourceRunID: run, SourceManifestSHA: fmt.Sprintf("%064x", index+1),
		Development: d, AnalysisRevision: "1234567890123456789012345678901234567890"}, rows}
}

func valueForLabel(positive bool) float64 {
	if positive {
		return 1
	}
	return -1
}

func TestMultiDayDevelopment(t *testing.T) {
	start := time.Date(2026, 12, 13, 0, 0, 0, 0, time.UTC)
	end := start.AddDate(0, 0, 40)
	var inputs []inputRows
	for i := 39; i >= 0; i-- {
		inputs = append(inputs, syntheticInput(start.AddDate(0, 0, i), i))
	}
	rows, sources, err := joinDevelopment(inputs, start, end)
	if err != nil || len(rows) != 42*40 || len(sources) != 40 {
		t.Fatalf("join rows=%d sources=%d: %v", len(rows), len(sources), err)
	}
	if !rows[42].DecisionTime.After(rows[41].ExitTime) || rows[42].DecisionOrdinal >= rows[41].DecisionOrdinal {
		t.Fatal("fixture did not exercise reset ordinals")
	}
	folds, err := v3.MultiDayFolds(rows, start, 40)
	if err != nil || len(folds) != 37 {
		t.Fatalf("folds %d: %v", len(folds), err)
	}
	a, err := fitDevelopment(rows, folds, start.AddDate(0, 0, 10))
	if err != nil {
		t.Fatal(err)
	}
	b, err := fitDevelopment(rows, folds, start.AddDate(0, 0, 10))
	if err != nil || !reflect.DeepEqual(a, b) {
		t.Fatalf("nondeterministic multi-day report: %v", err)
	}
	if a.Effective != len(rows) || len(a.Improvement) != 2 || len(a.OOFEffective) != 15 ||
		!a.Calibration["lambda_1"].Eligible || len(a.Calibration["lambda_1"].Buckets) != 5 ||
		!a.Calibration["lambda_1"].FitUntil.Before(start.AddDate(0, 0, 10)) {
		t.Fatalf("unexpected coverage or calibration: %+v", a.Calibration)
	}
}

func TestJoinRejectsDuplicateOrContaminatedChronology(t *testing.T) {
	start := time.Date(2026, 12, 13, 0, 0, 0, 0, time.UTC)
	end := start.AddDate(0, 0, 7)
	a := syntheticInput(start, 0)
	b := syntheticInput(start.AddDate(0, 0, 1), 1)
	if _, _, err := joinDevelopment([]inputRows{a, a}, start, end); err == nil {
		t.Fatal("duplicate run accepted")
	}
	b.report.Development.FirstUsable = a.report.Development.LastUsable
	if _, _, err := joinDevelopment([]inputRows{b, a}, start, end); err == nil {
		t.Fatal("overlapping captures accepted")
	}
	b.report.Development.FirstUsable = start.AddDate(0, 0, 1)
	b.rows[0].ExitTime = b.report.Development.LastUsable.Add(time.Second)
	if _, _, err := joinDevelopment([]inputRows{a, b}, start, end); err == nil {
		t.Fatal("cross-run outcome accepted")
	}
}

func TestLegacyTrainerRejectsDevelopmentBeforeReadingRows(t *testing.T) {
	dir := t.TempDir()
	report := []byte(`{"full_committed_prefix":true,"source_run_id":"kraken-v3-dev-fixture"}`)
	if err := os.WriteFile(filepath.Join(dir, "report.json"), report, 0644); err != nil {
		t.Fatal(err)
	}
	_, _, err := readDataset(dir, 0)
	if err == nil || !strings.Contains(err.Error(), "require the multi-day checkpoint") {
		t.Fatalf("unscoped export reached the legacy row reader: %v", err)
	}
}
