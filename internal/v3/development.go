package v3

import (
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
	"time"

	"ts3/internal/soakreport"
)

const DevelopmentProtocol = "v3.development.utc.v1"
const DevelopmentStartDate = "2026-12-13"

func OpenDevelopmentWindow(start time.Time, days int, now time.Time) (time.Time, error) {
	registered, _ := time.Parse(time.DateOnly, DevelopmentStartDate)
	if !registered.Equal(start) || (days != 7 && days != 40) {
		return time.Time{}, errors.New("only the registered V3-002 checkpoint windows can be opened")
	}
	end := registered.AddDate(0, 0, days)
	if now.Before(end) {
		return time.Time{}, errors.New("registered development checkpoint calendar window is still open")
	}
	return end, nil
}

type DayCounts struct {
	Decisions int `json:"decisions"`
	Eligible  int `json:"eligible"`
	Paired    int `json:"paired"`
}

type DevelopmentRun struct {
	CheckpointDays       int                  `json:"checkpoint_days"`
	FirstUsable          time.Time            `json:"first_usable"`
	LastUsable           time.Time            `json:"last_usable"`
	Capture              soakreport.Report    `json:"capture"`
	Days                 map[string]DayCounts `json:"days"`
	Censored             map[string]int       `json:"censored"`
	PairedButUnavailable int                  `json:"paired_but_feature_unavailable"`
}

func IsDevelopmentRun(id string) bool {
	return strings.HasPrefix(id, "kraken-v3-dev-") &&
		!strings.ContainsAny(id, "/\\:") && len(id) <= 100
}

func RevisionSHA(s string) bool {
	b, err := hex.DecodeString(s)
	return err == nil && len(b) == 20
}

// MultiDayFolds uses three initial training days and one validation fold per
// subsequent UTC date. Calendar windows stay fixed when recordings are absent.
func MultiDayFolds(rows []Row, start time.Time, days int) ([]Fold, error) {
	if start.IsZero() || !start.Equal(start.UTC().Truncate(24*time.Hour)) || (days != 7 && days != 40) {
		return nil, errors.New("development requires a UTC midnight and the registered 7- or 40-day checkpoint")
	}
	end := start.AddDate(0, 0, days)
	for i, row := range rows {
		if row.DecisionTime.Before(start) || !row.DecisionTime.Before(end) || !row.ExitTime.Before(end) ||
			!row.ExitTime.After(row.DecisionTime) ||
			(i > 0 && !row.DecisionTime.After(rows[i-1].DecisionTime)) {
			return nil, fmt.Errorf("invalid development chronology at row %d", i)
		}
	}
	folds := make([]Fold, 0, days-3)
	for day := 3; day < days; day++ {
		valStart := start.AddDate(0, 0, day)
		valEnd := valStart.AddDate(0, 0, 1)
		cutoff := valStart.Add(-6 * time.Minute)
		f := Fold{Index: day - 3, TrainStart: start, TrainCutoff: cutoff, PurgeStart: cutoff,
			ValidationStart: valStart, ValidationEnd: valEnd, EmbargoEnd: valEnd.Add(30 * time.Minute)}
		for i, row := range rows {
			t := row.DecisionTime
			if t.Before(cutoff) && row.ExitTime.Before(valStart) {
				date := t.UTC().Truncate(24 * time.Hour)
				// The first embargo starts after the first validation date.
				if !date.Before(start.AddDate(0, 0, 4)) && t.Before(date.Add(30*time.Minute)) {
					continue
				}
				f.Train = append(f.Train, i)
			} else if !t.Before(valStart) && t.Before(valEnd) {
				f.Validation = append(f.Validation, i)
			}
		}
		folds = append(folds, f)
	}
	return folds, nil
}

// NonoverlapIndices counts across run and day boundaries in decision-time
// order. Ordinals are meaningful only inside a capture.
func NonoverlapIndices(rows []Row) []int {
	var selected []int
	var lastExit time.Time
	for i, row := range rows {
		if !row.DecisionTime.Before(lastExit) {
			selected = append(selected, i)
			lastExit = row.ExitTime
		}
	}
	return selected
}
