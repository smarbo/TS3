package v3

import (
	"slices"
	"testing"
	"time"
)

func TestMultiDayFoldGlobalPurgeAndEmbargo(t *testing.T) {
	start := time.Date(2026, 12, 13, 0, 0, 0, 0, time.UTC)
	first := start.AddDate(0, 0, 3)
	second := first.AddDate(0, 0, 1)
	rows := []Row{
		{DecisionTime: first.Add(-8 * time.Minute), ExitTime: first.Add(-time.Minute)},
		{DecisionTime: first.Add(-7 * time.Minute), ExitTime: first},
		{DecisionTime: first.Add(-6 * time.Minute), ExitTime: first.Add(-time.Second)},
		{DecisionTime: first.Add(time.Minute), ExitTime: first.Add(6 * time.Minute)},
		{DecisionTime: second, ExitTime: second.Add(5 * time.Minute)},
		{DecisionTime: second.Add(30*time.Minute - time.Second), ExitTime: second.Add(36 * time.Minute)},
		{DecisionTime: second.Add(30 * time.Minute), ExitTime: second.Add(36 * time.Minute)},
	}
	folds, err := MultiDayFolds(rows, start, 7)
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(folds[0].Train, []int{0}) || !slices.Equal(folds[0].Validation, []int{3}) {
		t.Fatalf("first fold admitted a purged row: %+v", folds[0])
	}
	if !slices.Equal(folds[2].Train, []int{0, 1, 2, 3, 6}) || len(folds[2].Validation) != 0 {
		t.Fatalf("embargo or missing date misrepresented: %+v", folds[2])
	}
}

func TestOpenDevelopmentWindowRejectsEarlyOrUnregisteredOpening(t *testing.T) {
	start := time.Date(2026, 12, 13, 0, 0, 0, 0, time.UTC)
	for _, days := range []int{7, 40} {
		end := start.AddDate(0, 0, days)
		if _, err := OpenDevelopmentWindow(start, days, end.Add(-time.Nanosecond)); err == nil {
			t.Fatalf("%d-day gate opened early", days)
		}
		got, err := OpenDevelopmentWindow(start, days, end)
		if err != nil || !got.Equal(end) {
			t.Fatalf("checkpoint %d failed at its UTC boundary: %v", days, err)
		}
	}
	if _, err := OpenDevelopmentWindow(start.AddDate(0, 0, -1), 7, start.AddDate(0, 0, 7)); err == nil {
		t.Fatal("backdated checkpoint was accepted")
	}
}
