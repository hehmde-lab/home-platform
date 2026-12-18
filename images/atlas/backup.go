package main

import (
	"encoding/json"
	"time"

	batch "k8s.io/api/batch/v1"
)

const (
	backupName       = "home-platform-backup"
	backupExporter   = backupName + "-export"
	backupID         = "@cronjob/" + backupName + "/" + backupName
	backupAnnotation = "home-platform.hehmde.dev/backup-"
)

func isBackup(c batch.CronJob) bool {
	return c.Namespace == backupName && c.Name == backupName
}

func (d policyTarget) isBackupExporter() bool {
	return d.ID == backupID && d.Namespace == "platform"
}

type backupDrive struct {
	Status                    string
	ObservedAt                *time.Time `json:",omitempty"`
	TemperatureC              *int       `json:",omitempty"`
	TemperatureAt             *time.Time `json:",omitempty"`
	UsedBytes, AvailableBytes *uint64    `json:",omitempty"`
	CapacityAt                *time.Time `json:",omitempty"`
}

// The watcher and mounted volume update separate samples. Never forward raw
// annotations, and keep the last measurements even when presence is stale.
func (i inventory) backupDrive(now time.Time) *backupDrive {
	for _, policy := range i.policies {
		if policy.Namespace != backupName || policy.Name != backupName {
			continue
		}
		read := func(name string) backupDrive {
			var sample backupDrive
			raw := policy.Annotations[backupAnnotation+name]
			if len(raw) > 512 || json.Unmarshal([]byte(raw), &sample) != nil {
				return backupDrive{}
			}
			return sample
		}
		valid := func(at *time.Time) bool {
			return at != nil && at.Location() == time.UTC && !at.IsZero() && !at.After(now)
		}
		d := &backupDrive{Status: "Unknown"}
		if s := read("drive"); valid(s.ObservedAt) && (s.Status == "Connected" || s.Status == "Disconnected") {
			d.ObservedAt = s.ObservedAt
			if now.Sub(*s.ObservedAt) <= 15*time.Minute {
				d.Status = s.Status
			}
		}
		if s := read("temperature"); valid(s.TemperatureAt) && s.TemperatureC != nil && *s.TemperatureC >= -40 && *s.TemperatureC <= 125 {
			d.TemperatureAt, d.TemperatureC = s.TemperatureAt, s.TemperatureC
		}
		if s := read("capacity"); valid(s.CapacityAt) && s.UsedBytes != nil && s.AvailableBytes != nil &&
			(*s.UsedBytes > 0 || *s.AvailableBytes > 0) {
			d.CapacityAt, d.UsedBytes, d.AvailableBytes = s.CapacityAt, s.UsedBytes, s.AvailableBytes
		}
		if d.ObservedAt != nil || d.CapacityAt != nil || d.TemperatureAt != nil {
			return d
		}
	}
	return nil
}
