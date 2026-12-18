package main

import (
	"time"

	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
)

// Standalone UI fixture. This path never opens a Kubernetes connection.
func example() graph {
	one := int32(1)
	g := graph{Demo: true}
	for _, n := range []node{
		{ID: "entry", Name: "tailscale", Kind: "Ingress class"},
		{ID: "proxy", Name: "traefik", Kind: "Traefik", Namespace: "kube-system"},
		{ID: "auth", Name: "identity", Kind: "Authentik", Namespace: "platform"},
		{ID: "app/api", App: "gallery", Instance: "gallery", Namespace: "photos", Name: "backend", Kind: "Component"},
		{ID: "app/web", App: "gallery", Instance: "gallery", Namespace: "photos", Name: "frontend", Kind: "Component"},
		{ID: "db", Name: "postgres", Kind: "PostgreSQL", Namespace: "platform"},
		{ID: "store", Name: "silo", Kind: "Silo", Namespace: "platform"},
	} {
		if n.Namespace != "" {
			n.Ready = &one
			n.Desired = &one
		}
		g.Nodes = append(g.Nodes, n)
	}
	g.Nodes = append(g.Nodes, node{ID: "@cronjob/photos/gallery-index", App: "gallery", Instance: "gallery", Namespace: "photos", Name: "index", Kind: "CronJob", Cron: &schedule{Name: "gallery-index", Expression: "0 3 * * *", Zone: "Etc/UTC", Runs: []run{}}})
	now := time.Now().UTC().Truncate(time.Second)
	at := now.Add(-time.Hour)
	start := meta.NewTime(at.Add(-time.Minute))
	temperature, used, available := 26, uint64(345000000000), uint64(635000000000)
	g.Nodes = append(g.Nodes, node{ID: backupID, Namespace: backupName, Name: "Backup", Kind: "CronJob", Cron: &schedule{
		Name: backupName, Expression: "30 0 * * *", Zone: "Etc/UTC",
		LastSuccess: &meta.Time{Time: at},
		Runs:        []run{{Name: backupName + "-attach-1", Trigger: "Connected", State: "Succeeded", Created: start}},
		Drive:       &backupDrive{Status: "Connected", ObservedAt: &now, TemperatureC: &temperature, TemperatureAt: &at, UsedBytes: &used, AvailableBytes: &available, CapacityAt: &at},
	}})
	g.Edges = []edge{
		{From: backupID, To: "db", Kind: "Policy", Label: "TCP 5432", Evidence: "platform/postgres-clients (ingress) via platform/" + backupExporter},
		{From: backupID, To: "db", Kind: "Policy", Label: "TCP 5432", Evidence: "platform/" + backupExporter + " (egress)"},
		{From: backupID, To: "store", Kind: "Policy", Label: "TCP 9000", Evidence: "platform/silo-clients (ingress) via platform/" + backupExporter},
		{From: backupID, To: "store", Kind: "Policy", Label: "TCP 9000", Evidence: "platform/" + backupExporter + " (egress)"},
		{From: "entry", To: "proxy", Kind: "Route", Label: "/", Evidence: "Private ingress"},
		{From: "proxy", To: "auth", Kind: "Route", Label: "/", Evidence: "Identity portal"},
		{From: "proxy", To: "store", Kind: "Route", Label: "/signed-media/gallery", Evidence: "Signed media ingress"},
		{From: "proxy", To: "store", Kind: "Policy", Label: "TCP 9000", Evidence: "Object storage ingress"},
		{From: "proxy", To: "app/web", Kind: "Route", Label: "/gallery", Evidence: "Web ingress · Exact /gallery · Prefix /gallery/", Authentik: true},
		{From: "proxy", To: "app/api", Kind: "Route", Label: "/gallery/api", Evidence: "API ingress", Authentik: true},
		{From: "app/api", To: "db", Kind: "Policy", Label: "TCP 5432", Evidence: "Database ingress"},
		{From: "auth", To: "db", Kind: "Policy", Label: "TCP 5432", Evidence: "Identity egress"},
		{From: "app/api", To: "store", Kind: "Policy", Label: "TCP 9000", Evidence: "Object storage ingress"},
	}
	return g
}

func exampleMetrics(now time.Time) *measurements {
	const mib = 1 << 20
	sample := func(cpu, limit, request, memory, cap, reserve float64) workloadSample {
		return workloadSample{
			Updated: &now, CPU: &cpu, CPULimit: &limit, CPURequest: &request,
			Memory: new(memory * mib), MemoryLimit: new(cap * mib), MemoryRequest: new(reserve * mib),
		}
	}
	auth := sample(0.09, 0, 0.1, 380, 1024, 256)
	auth.CPULimit = nil
	return &measurements{
		Updated: now,
		Server: &hostSample{
			Updated: now, CPU: new(1.32), CPUTotal: new(4.0), TemperatureC: new(52.4),
			Memory: new(uint64(3820 * mib)), MemoryTotal: new(uint64(8192 * mib)), UptimeSeconds: new(uint64(427200)),
			Disks: []diskSample{{Name: "System", Used: 820000000000, Available: 1160000000000, Total: 2000000000000}},
		},
		Workloads: map[string]workloadSample{
			"proxy":   sample(0.04, 0.5, 0.05, 70, 256, 64),
			"auth":    auth,
			"app/api": sample(0.41, 2, 0.25, 635, 1024, 512),
			"app/web": sample(0.018, 0.1, 0.025, 36, 128, 32),
			"db":      sample(0.23, 1, 0.25, 925, 2048, 512),
			"store":   sample(0.16, 1, 0.25, 761, 2048, 1024),
		},
	}
}
