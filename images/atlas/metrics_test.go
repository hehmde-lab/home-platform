package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	apps "k8s.io/api/apps/v1"
	batch "k8s.io/api/batch/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
)

func TestMetricsAccess(t *testing.T) {
	uid := strings.Repeat("a", 64)
	s := new(store)
	c := new(cluster)
	if c.enableMetrics("other/../team") == nil || c.metricsNamespace != "" {
		t.Fatal("invalid namespace accepted")
	}
	check := func(handler http.Handler, status int, headers ...string) string {
		t.Helper()
		r := httptest.NewRequest("GET", "/atlas/api/metrics", nil)
		for _, v := range headers {
			r.Header.Add("X-Authentik-Uid", v)
		}
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, r)
		if w.Code != status || w.Header().Get("Cache-Control") != "private, no-store" {
			t.Fatalf("status %d headers %v", w.Code, w.Header())
		}
		return w.Body.String()
	}
	check(s.handler(uid, false, c), 404, uid)
	if c.enableMetrics("") != nil || c.metricsNamespace != "platform" {
		t.Fatal("missing default metrics namespace")
	}
	handler := s.handler(uid, false, c)
	check(handler, 503, uid)
	now := time.Now().UTC()
	s.metrics.Store(exampleMetrics(now))
	for _, bad := range [][]string{nil, {uid, uid}, {strings.Repeat("b", 64)}} {
		if strings.Contains(check(handler, 403, bad...), "Workloads") {
			t.Fatal("unauthorized sample")
		}
	}
	for _, body := range []string{check(handler, 200, uid), check(new(store).handler("", true, nil), 200)} {
		var m measurements
		if err := json.Unmarshal([]byte(body), &m); err != nil || m.Server == nil || m.Workloads["db"].Memory == nil {
			t.Fatalf("missing metrics %s", body)
		}
	}
	old := exampleMetrics(now.Add(-3 * time.Minute))
	s.metrics.Store(old)
	check(handler, 503, uid)
	old.Updated = now
	var result measurements
	if err := json.Unmarshal([]byte(check(handler, 200, uid)), &result); err != nil || result.Server != nil || !result.Workloads["db"].Partial || result.Workloads["db"].CPU != nil {
		t.Fatal("stale sample returned")
	}
}

func TestCollectMetrics(t *testing.T) {
	inv := inventory{
		deployments: []apps.Deployment{{ObjectMeta: meta.ObjectMeta{Namespace: "team", Name: "api", UID: "app-uid"}}},
		cronjobs:    []batch.CronJob{{ObjectMeta: meta.ObjectMeta{Namespace: "team", Name: "scan", UID: "cron-uid"}}},
		jobs:        []jobSummary{{ObjectMeta: meta.ObjectMeta{Namespace: "team", Name: "manual", UID: "job-uid", Labels: map[string]string{sourceUID: "cron-uid", sourceName: "scan"}}}},
	}
	owners := inv.metricOwners()
	now := time.Now().UTC().Truncate(time.Second)
	updated := now.Format(time.RFC3339)
	host := fmt.Sprintf(`{"Updated":%q,"CPU":0.2,"CPUTotal":4,"Memory":100,"MemoryTotal":300,"Disks":[{"Name":"System","Used":500,"Available":400,"Total":1000}],"private":"hidden"}`, updated)
	pod := func(name, owner, kind, phase string) string {
		return fmt.Sprintf(`{"metadata":{"namespace":"team","name":%q,"ownerReferences":[{"kind":%q,"uid":%q,"controller":true}]},"status":{"phase":%q},"spec":{"containers":[{"name":"main","env":[{"value":"hidden"}],"resources":{"limits":{"cpu":"1","memory":"1Gi"},"requests":{"cpu":"50m","memory":"512Mi"}}}]}}`, name, kind, owner, phase)
	}
	usage := func(name, when string) string {
		return fmt.Sprintf(`{"metadata":{"namespace":"team","name":%q},"timestamp":%q,"containers":[{"name":"main","usage":{"cpu":"125000000n","memory":"65536Ki"}}]}`, name, when)
	}
	pods := strings.Join([]string{
		pod("a", "rs-uid", "ReplicaSet", "Running"), pod("b", "rs-uid", "ReplicaSet", "Running"),
		pod("other", "unrelated", "ReplicaSet", "Running"), pod("expired", "rs-uid", "ReplicaSet", "Failed"),
		pod("run", "job-uid", "Job", "Running"), pod("done", "job-uid", "Job", "Succeeded"),
	}, ",")
	metrics := usage("a", updated) + "," + usage("b", updated) + "," + usage("run", updated)
	client := &http.Client{Transport: transport(func(r *http.Request) (*http.Response, error) {
		if r.Method != "GET" {
			t.Errorf("unexpected method %s", r.Method)
		}
		switch r.URL.Path {
		case "/api/v1/namespaces/platform/configmaps/atlas-host-metrics":
			return reply(200, fmt.Sprintf(`{"data":{"snapshot.json":%q,"other":"hidden"}}`, host)), nil
		case "/apis/apps/v1/namespaces/team/replicasets":
			return reply(200, `{"items":[{"metadata":{"namespace":"team","uid":"rs-uid","ownerReferences":[{"kind":"Deployment","uid":"app-uid","controller":true}]}}]}`), nil
		case "/api/v1/namespaces/team/pods":
			return reply(200, `{"items":[`+pods+`]}`), nil
		case "/apis/metrics.k8s.io/v1beta1/namespaces/team/pods":
			if metrics == "" {
				return reply(403, "hidden"), nil
			}
			return reply(200, `{"items":[`+metrics+`]}`), nil
		default:
			t.Errorf("unexpected target %s", r.URL)
			return reply(404, ""), nil
		}
	})}
	c := cluster{host: "https://cluster", client: client, namespaces: []string{"team"}, metricsNamespace: "platform"}
	s := new(store)
	graph := &snapshot{Graph: inv.build(), Updated: now}
	s.current.Store(graph)
	s.collect(&c, owners)
	m := s.metrics.Load()
	out, _ := json.Marshal(m)
	if strings.Contains(string(out), "hidden") || strings.Contains(string(out), "-uid") || m.Server == nil || m.Server.TemperatureC != nil || *m.Server.CPU != 0.2 || len(m.Workloads) != 2 {
		t.Fatalf("unexpected metrics %s", out)
	}
	api := m.Workloads["team/api"]
	if api.Partial || *api.CPU != 0.25 || *api.Memory != 128<<20 || *api.CPULimit != 2 || *api.MemoryLimit != 2<<30 || *api.CPURequest != 0.1 || *api.MemoryRequest != 1<<30 {
		t.Fatalf("incorrect totals %s", out)
	}
	if run, ok := m.Workloads["@cronjob/team/scan"]; !ok || run.Partial || *run.CPU != 0.125 {
		t.Fatalf("unexpected active job %s", out)
	}
	metrics = ""
	s.collect(&c, owners)
	if s.metrics.Load().Server == nil || s.metrics.Load().Workloads != nil || s.current.Load() != graph {
		t.Fatal("metrics-server denial invalidated inventory or host readings")
	}
	validHost := host
	host = strings.Replace(host, updated, now.Add(-3*time.Minute).Format(time.RFC3339), 1)
	metrics = usage("a", updated) + "," + usage("run", now.Add(-3*time.Minute).Format(time.RFC3339))
	s.collect(&c, owners)
	m = s.metrics.Load()
	if m.Server != nil || len(m.Workloads) != 2 || s.current.Load() != graph {
		t.Fatal("host failure invalidated inventory or Pod data")
	}
	for _, sample := range m.Workloads {
		if !sample.Partial || sample.CPU != nil || sample.Memory != nil || sample.MemoryLimit == nil {
			t.Fatal("missing Pod sample appeared complete")
		}
	}
	for _, invalid := range []string{"{}", "bad", strings.Replace(validHost, "System", "private/path", 1)} {
		host = invalid
		if c.hostMetrics(context.Background()) != nil {
			t.Fatal("invalid snapshot returned")
		}
	}
}

func TestPodBudgets(t *testing.T) {
	var p podSpec
	if err := json.Unmarshal([]byte(`{"spec":{
		"resources":{"limits":{"memory":"2Gi"},"requests":{"memory":"500Mi"}},
		"containers":[{"name":"api","resources":{"limits":{"cpu":"2"},"requests":{"cpu":"500m"}}}],
		"initContainers":[{"name":"setup"},
			{"name":"proxy","restartPolicy":"Always","resources":{"requests":{"cpu":"100m"}}}]
	}}`), &p); err != nil {
		t.Fatal(err)
	}
	var usage podUsage
	if err := json.Unmarshal([]byte(`{"containers":[
		{"name":"api","usage":{"cpu":"210m","memory":"32Mi"}},
		{"name":"proxy","usage":{"cpu":"40m","memory":"16Mi"}}
	]}`), &usage); err != nil {
		t.Fatal(err)
	}
	usage.Timestamp = time.Now().UTC()
	s := emptySample()
	s.addPod(p, usage)
	if s.Partial || s.CPULimit != nil || *s.CPURequest != 0.6 || *s.MemoryLimit != 2<<30 || *s.MemoryRequest != 500<<20 ||
		*s.CPU != 0.25 || *s.Memory != 48<<20 {
		t.Fatal("Pod overrides, uncapped sidecar or running container accounting incorrect")
	}
	p.CreationTimestamp = meta.NewTime(usage.Timestamp.Add(time.Second))
	s.addPod(p, usage)
	if !s.Partial || s.CPU != nil || s.Updated != nil || *s.MemoryLimit != 4<<30 {
		t.Fatal("sample from a replaced Pod was reported")
	}
}
