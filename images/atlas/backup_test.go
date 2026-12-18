package main

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	batch "k8s.io/api/batch/v1"
	core "k8s.io/api/core/v1"
	netv1 "k8s.io/api/networking/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
)

func TestBackupDriveSamples(t *testing.T) {
	now := time.Date(2026, 1, 1, 0, 10, 0, 0, time.UTC)
	a := map[string]string{
		backupAnnotation + "drive":       `{"ObservedAt":"2026-01-01T00:00:00Z","Status":"Connected","Extra":"private"}`,
		backupAnnotation + "temperature": `{"TemperatureAt":"2025-12-31T01:00:00Z","TemperatureC":0}`,
		backupAnnotation + "capacity":    `{"CapacityAt":"2025-12-31T01:00:00Z","UsedBytes":1024,"AvailableBytes":0}`,
	}
	p := netv1.NetworkPolicy{ObjectMeta: meta.ObjectMeta{Name: backupName, Namespace: backupName, Annotations: a}}
	i := inventory{policies: []netv1.NetworkPolicy{p}}
	d := i.backupDrive(now)
	if d == nil || d.Status != "Connected" || *d.TemperatureC != 0 || *d.UsedBytes != 1024 || *d.AvailableBytes != 0 {
		t.Fatal(d)
	}
	raw, err := json.Marshal(d)
	if err != nil || strings.Contains(string(raw), "private") || !strings.Contains(string(raw), `"AvailableBytes":0`) {
		t.Fatalf("unexpected fields %s: %v", raw, err)
	}
	if d = i.backupDrive(now.Add(6 * time.Minute)); d.Status != "Unknown" || d.ObservedAt == nil || d.TemperatureC == nil || d.CapacityAt == nil {
		t.Fatal("stale heartbeat must leave last readings available", d)
	}
	a[backupAnnotation+"drive"] = `{"Status":"Disconnected","ObservedAt":"2026-01-01T00:01:00Z"}`
	a[backupAnnotation+"temperature"] = `{"TemperatureC":999,"TemperatureAt":"2025-12-31T01:00:00Z"}`
	a[backupAnnotation+"capacity"] = `{"UsedBytes":-1,"AvailableBytes":0,"CapacityAt":"2025-12-31T01:00:00Z"}`
	if d = i.backupDrive(now); d.Status != "Disconnected" || d.TemperatureC != nil || d.UsedBytes != nil {
		t.Fatal("malformed samples should not affect connection status", d)
	}
	for _, invalid := range []string{`{"Status":"private","ObservedAt":"2026-01-01T00:00:00Z"}`, `{"Status":"Connected","ObservedAt":"2099-01-01T00:00:00Z"}`, "bad json", ""} {
		a[backupAnnotation+"drive"] = invalid
		if i.backupDrive(now) != nil {
			t.Fatal("accepted invalid sample")
		}
	}
	a[backupAnnotation+"drive"] = `{"Status":"Connected","ObservedAt":"2026-01-01T00:01:00Z"}`
	i.policies[0].Namespace = "elsewhere"
	if i.backupDrive(now) != nil {
		t.Fatal("accepted another namespace's policy")
	}
}

func TestBackupSchedule(t *testing.T) {
	c := fixtureCron()
	c.Namespace, c.Name = backupName, backupName
	owner := meta.NewControllerRef(&c, batch.SchemeGroupVersion.WithKind("CronJob"))
	completed := meta.NewTime(time.Now().UTC().Truncate(time.Second))
	old := meta.NewTime(completed.Add(-time.Hour))
	c.Status.LastSuccessfulTime = &old
	j := jobSummary{ObjectMeta: meta.ObjectMeta{Name: backupName + "-attach-123", Namespace: backupName, OwnerReferences: []meta.OwnerReference{*owner}},
		Status: batch.JobStatus{CompletionTime: &completed, Conditions: []batch.JobCondition{{Type: batch.JobComplete, Status: core.ConditionTrue}}}}
	i := inventory{manualRuns: true, jobs: []jobSummary{j}}
	n := i.scheduledWorkload(c)
	if n.Name != "Backup" || n.ID != backupID || n.Cron.Name != backupName || n.Cron.Revision == "" || n.Cron.Runs[0].Trigger != "Connected" || !n.Cron.LastSuccess.Equal(&completed) {
		t.Fatal("backup identity, run history or manual trigger lost", n)
	}
	i.jobs[0].OwnerReferences[0].UID = "other"
	if s := i.scheduledWorkload(c).Cron; len(s.Runs) > 0 || !s.LastSuccess.Equal(&old) {
		t.Fatal("unrelated job changed history")
	}
	c.Namespace = "elsewhere"
	if n := i.scheduledWorkload(c); n.Name == "Backup" || n.Cron.Drive != nil {
		t.Fatal("other schedule identified as backup")
	}
}

func TestBackupExporterPolicies(t *testing.T) {
	var i inventory
	for data, dst := range map[string]any{
		`[{"metadata":{"name":"home-platform-backup","namespace":"home-platform-backup"}}]`: &i.cronjobs,
		`[{"metadata":{"name":"postgres","namespace":"platform"},"spec":{"template":{"metadata":{"labels":{"app.kubernetes.io/name":"postgres"}}}}},
		{"metadata":{"name":"silo","namespace":"platform"},"spec":{"template":{"metadata":{"labels":{"app.kubernetes.io/name":"silo"}}}}}]`: &i.deployments,
		`[{"metadata":{"name":"postgres-clients","namespace":"platform"},"spec":{
			"podSelector":{"matchLabels":{"app.kubernetes.io/name":"postgres"}},
			"ingress":[{"from":[{"podSelector":{"matchLabels":{"app.kubernetes.io/name":"home-platform-backup-export"}}}],"ports":[{"protocol":"TCP","port":5432}]}]}},
		{"metadata":{"name":"home-platform-backup-export","namespace":"platform"},"spec":{
			"podSelector":{"matchLabels":{"app.kubernetes.io/name":"home-platform-backup-export"}},
			"egress":[{"to":[{"podSelector":{"matchLabels":{"app.kubernetes.io/name":"silo"}}}],"ports":[{"protocol":"TCP","port":9000}]}]}}]`: &i.policies,
	} {
		if err := json.Unmarshal([]byte(data), dst); err != nil {
			t.Fatal(err)
		}
	}
	edges := i.build().Edges
	if len(edges) != 2 || edges[0].To != "platform/postgres" || edges[0].Label != "TCP 5432" || edges[1].To != "platform/silo" || edges[1].Label != "TCP 9000" {
		t.Fatal(edges)
	}
	for _, e := range edges {
		if e.From != backupID || e.Kind != "Policy" || strings.Count(e.Evidence, "platform/home-platform-backup-export") != 1 {
			t.Fatal(e)
		}
	}
	i.cronjobs[0].Namespace = "elsewhere"
	if len(i.build().Edges) != 0 {
		t.Fatal("unrelated CronJob acquired exporter permissions")
	}
	i.cronjobs[0].Namespace = backupName
	i.policies = nil
	if len(i.build().Edges) != 0 {
		t.Fatal("invented access without policy")
	}
}
