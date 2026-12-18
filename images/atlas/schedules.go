package main

import (
	"cmp"
	"crypto/sha256"
	"fmt"
	"slices"
	"strings"
	"time"

	batch "k8s.io/api/batch/v1"
	core "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
)

const (
	optIn      = "home-platform.hehmde.dev/manual-run"
	sourceUID  = "home-platform.hehmde.dev/manual-source"
	sourceName = "home-platform.hehmde.dev/manual-cronjob"
)

// Avoid retaining Job templates for the entire cluster.
type jobSummary struct {
	meta.ObjectMeta `json:"metadata"`
	Status          batch.JobStatus
}
type run struct {
	Name, Trigger, State string
	Created              meta.Time
}
type schedule struct {
	Name, Expression, Zone     string
	Suspended, Active          bool
	LastScheduled, LastSuccess *meta.Time
	Runs                       []run
	Revision                   string       `json:",omitempty"`
	Drive                      *backupDrive `json:",omitempty"`
}

func (j jobSummary) trigger(c batch.CronJob) string {
	if j.Namespace != c.Namespace || c.UID == "" {
		return ""
	}
	if owner := meta.GetControllerOf(&j); owner != nil {
		if owner.Kind == "CronJob" && owner.UID == c.UID {
			if isBackup(c) && strings.HasPrefix(j.Name, backupName+"-attach-") {
				return "Connected"
			}
			return "Scheduled"
		}
	} else if j.Labels[sourceUID] == string(c.UID) && j.Labels[sourceName] == c.Name {
		return "Manual"
	}
	return ""
}

func (j jobSummary) state() string {
	for _, condition := range j.Status.Conditions {
		if condition.Status == core.ConditionTrue {
			switch condition.Type {
			case batch.JobComplete:
				return "Succeeded"
			case batch.JobFailed:
				return "Failed"
			}
		}
	}
	if j.Status.Active > 0 {
		return "Running"
	}
	return "Pending"
}

func summarize(c batch.CronJob, jobs []jobSummary) *schedule {
	s := &schedule{Name: c.Name, Expression: c.Spec.Schedule, Zone: "Controller local time", LastScheduled: c.Status.LastScheduleTime, LastSuccess: c.Status.LastSuccessfulTime, Active: len(c.Status.Active) > 0, Suspended: c.Spec.Suspend != nil && *c.Spec.Suspend, Runs: []run{}}
	if c.Spec.TimeZone != nil {
		s.Zone = *c.Spec.TimeZone
	}
	for _, j := range jobs {
		trigger := j.trigger(c)
		if trigger == "" {
			continue
		}
		state := j.state()
		if completed := j.Status.CompletionTime; isBackup(c) && state == "Succeeded" && completed != nil &&
			(s.LastSuccess == nil || completed.After(s.LastSuccess.Time)) {
			s.LastSuccess = completed
		}
		if state == "Pending" || state == "Running" {
			s.Active = true
		}
		s.Runs = append(s.Runs, run{j.Name, trigger, state, j.CreationTimestamp})
	}
	slices.SortFunc(s.Runs, func(a, b run) int {
		return cmp.Or(b.Created.Time.Compare(a.Created.Time), cmp.Compare(a.Name, b.Name))
	})
	// Compare the confirmed snapshot with fresh cluster state. Identical
	// submissions derive the same Job name, even across runner replicas.
	if c.Annotations[optIn] == "true" && c.UID != "" && c.DeletionTimestamp == nil && !s.Active && !s.Suspended {
		hash := sha256.New()
		fmt.Fprintf(hash, "%s/%s", c.UID, c.ResourceVersion)
		for _, r := range s.Runs {
			fmt.Fprintf(hash, "/%s", r.Name)
		}
		s.Revision = fmt.Sprintf("%x", hash.Sum(nil)[:16])
	}
	s.Runs = s.Runs[:min(5, len(s.Runs))]
	return s
}

func (i inventory) scheduledWorkload(c batch.CronJob) node {
	n := node{ID: "@cronjob/" + c.Namespace + "/" + c.Name, Name: c.Name, Namespace: c.Namespace, Kind: "CronJob", Cron: summarize(c, i.jobs)}
	if !i.manualRuns {
		n.Cron.Revision = ""
	}
	if isBackup(c) {
		n.Name = "Backup"
		n.Cron.Drive = i.backupDrive(time.Now())
		return n
	}
	app, instance, part := c.Labels[prefix+"name"], c.Labels[prefix+"instance"], c.Labels[prefix+"component"]
	if app != "" && instance != "" && part != "" {
		n.Name, n.App, n.Instance = part, app, instance
	}
	return n
}
