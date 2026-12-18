package main

import (
	"bytes"
	"context"
	"encoding/json"
	"image/png"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type transport func(*http.Request) (*http.Response, error)

func (f transport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }
func reply(status int, body string) *http.Response {
	return &http.Response{StatusCode: status, Body: io.NopCloser(strings.NewReader(body))}
}

func TestDiscovery(t *testing.T) {
	const appLabels = `{"app.kubernetes.io/name":"notes","app.kubernetes.io/instance":"one","app.kubernetes.io/component":"worker"}`
	const deployment = `{"metadata":{"name":"writer","namespace":"team","labels":` + appLabels + `},"spec":{"replicas":2,"template":{"metadata":{"labels":` + appLabels + `},"spec":{"containers":[{"env":[{"value":"private-value"}]}]}}},"status":{"readyReplicas":1}}`
	const postgres = `{"metadata":{"name":"db","namespace":"platform"},"spec":{"template":{"metadata":{"labels":{"app.kubernetes.io/name":"postgres"}}}}}`
	const svc = `{"metadata":{"name":"app","namespace":"team"},"spec":{"selector":{"app.kubernetes.io/instance":"one"}}}`
	const ingress = `{"metadata":{"name":"entry","namespace":"team"},"spec":{"ingressClassName":"traefik","rules":[{"http":{"paths":[{"path":"/notes","backend":{"service":{"name":"app"}}}]}}]}}`
	const policy = `{"metadata":{"name":"allow","namespace":"platform"},"spec":{"podSelector":{"matchLabels":{"app.kubernetes.io/name":"postgres"}},"ingress":[{"from":[{"namespaceSelector":{"matchLabels":{"kubernetes.io/metadata.name":"team"}},"podSelector":{"matchLabels":{"app.kubernetes.io/component":"worker"}}}],"ports":[{"protocol":"TCP","port":5432}]}]}}`
	responses := map[string]string{
		"/apis/batch/v1/cronjobs":                    `{"metadata":{"name":"index","namespace":"team","uid":"one","labels":` + appLabels + `},"spec":{"schedule":"0 3 * * *","timeZone":"Etc/UTC","jobTemplate":{"spec":{"template":{"spec":{"containers":[{"env":[{"value":"private-value"}]}]}}}}}}`,
		"/apis/batch/v1/jobs":                        `{"metadata":{"namespace":"team","name":"index-1","ownerReferences":[{"kind":"CronJob","uid":"one","controller":true}]}}`,
		"/apis/apps/v1/deployments":                  deployment,
		"/api/v1/services":                           svc,
		"/apis/networking.k8s.io/v1/ingresses":       ingress,
		"/apis/networking.k8s.io/v1/networkpolicies": policy,
	}
	client := &http.Client{Transport: transport(func(r *http.Request) (*http.Response, error) {
		value, ok := responses[r.URL.Path]
		if !ok || r.Method != "GET" {
			t.Fatalf("unexpected request %v", r.URL)
		}
		if r.URL.Path == "/apis/apps/v1/deployments" {
			if r.URL.Query().Get("continue") == "" {
				return reply(200, `{"metadata":{"continue":"x+&"},"items":[`+deployment+`]}`), nil
			}
			if r.URL.Query().Get("continue") != "x+&" {
				t.Fatal("invalid continuation token")
			}
			value = postgres
		}
		return reply(200, `{"items":[`+value+`]}`), nil
	})}
	c := cluster{host: "https://cluster", client: client, namespaces: []string{""}}
	g, err := c.discover(context.Background())
	if err != nil || len(g.Nodes) != 4 || len(g.Edges) != 2 {
		t.Fatalf("%+v %v", g, err)
	}
	if g.Nodes[0].Kind != "CronJob" || g.Nodes[0].App != "notes" || g.Nodes[0].Desired != nil || g.Nodes[2].Kind != "PostgreSQL" || g.Nodes[3].App != "notes" || g.Nodes[3].Instance != "one" || g.Nodes[3].Name != "worker" || *g.Nodes[3].Ready != 1 {
		t.Fatal(g.Nodes)
	}
	if g.Edges[0].To != "team/writer" || g.Edges[0].Label != "/notes" || g.Edges[1].To != "platform/db" || g.Edges[1].Label != "TCP 5432" {
		t.Fatal(g.Edges)
	}
	data, _ := json.Marshal(g)
	if !g.Nodes[0].Cron.Active || len(g.Nodes[0].Cron.Runs) != 1 || g.Nodes[0].Cron.Runs[0].Trigger != "Scheduled" || g.Nodes[0].Cron.Zone != "Etc/UTC" {
		t.Fatalf("missing scheduled run: %s", data)
	}
	if strings.Contains(string(data), "private-value") {
		t.Fatal("deployment details leaked")
	}
	responses["/api/v1/services"] = strings.Replace(svc, "team", "other", 1)
	responses["/apis/networking.k8s.io/v1/networkpolicies"] = strings.Replace(policy, "team", "other", 1)
	g, err = c.discover(context.Background())
	if err != nil || len(g.Edges) != 0 {
		t.Fatalf("cross-namespace match: %v %v", g, err)
	}
}

func TestDiscoveryFailure(t *testing.T) {
	for _, status := range []int{200, 403} {
		client := &http.Client{Transport: transport(func(r *http.Request) (*http.Response, error) {
			if r.URL.Path != "/apis/apps/v1/namespaces/team/deployments" {
				t.Fatal(r.URL)
			}
			return reply(status, "{}"), nil
		})}
		c := cluster{host: "https://cluster", client: client, namespaces: []string{"team"}}
		if _, err := c.discover(context.Background()); err == nil {
			t.Fatal("failed list reported as empty cluster")
		}
	}
}

func TestDashboardIcon(t *testing.T) {
	handler := new(store).handler(strings.Repeat("a", 64), false, nil)
	const path = "/atlas/.well-known/app-icon.png"
	for _, method := range []string{"GET", "HEAD"} {
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, httptest.NewRequest(method, path, nil))
		if w.Code != 200 || w.Header().Get("Content-Type") != "image/png" ||
			w.Header().Get("X-Content-Type-Options") != "nosniff" || w.Header().Get("Cache-Control") != "no-store" ||
			w.Header().Get("Content-Security-Policy") != "default-src 'none'; sandbox" {
			t.Fatalf("unexpected icon response: %d %v", w.Code, w.Header())
		}
		if method == "HEAD" {
			if w.Body.Len() != 0 {
				t.Fatal("HEAD returned the icon body")
			}
			continue
		}
		img, err := png.Decode(bytes.NewReader(w.Body.Bytes()))
		if err != nil || img.Bounds().Dx() != 96 || img.Bounds().Dy() != 96 || w.Body.Len() > 32768 {
			t.Fatalf("invalid dashboard PNG: %v", err)
		}
	}
	for _, tc := range []struct{ method, path string }{
		{"POST", path}, {"GET", path + "/"}, {"GET", path + "/../../api/graph"},
		{"GET", "/atlas/%2ewell-known/app-icon.png"}, {"GET", "/atlas/mark.svg"},
		{"GET", "/atlas/platform-icon.png"}, {"GET", "/atlas/.well-known/"}, {"POST", "/atlas/api/runs"},
	} {
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, httptest.NewRequest(tc.method, tc.path, nil))
		if w.Code != 403 {
			t.Errorf("%s %s returned %d", tc.method, tc.path, w.Code)
		}
	}
}

func TestAccess(t *testing.T) {
	s := new(store)
	uid := strings.Repeat("a", 64)
	handler := s.handler(uid, false, nil)
	check := func(path string, headers []string, status int) {
		t.Helper()
		req := httptest.NewRequest("GET", path, nil)
		for _, h := range headers {
			req.Header.Add("X-Authentik-Uid", h)
		}
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, req)
		if w.Code != status {
			t.Fatalf("%s got %d, expected %d", path, w.Code, status)
		}
	}
	check("/healthz", nil, 204)
	for _, path := range []string{"/atlas", "/atlas/", "/atlas/app.js", "/atlas/api/graph", "/atlas/api/events"} {
		for _, bad := range [][]string{nil, {""}, {uid, uid}, {strings.Repeat("b", 64)}} {
			check(path, bad, 403)
		}
	}
	good := []string{uid}
	check("/atlas/api/graph", good, 503)
	s.current.Store(&snapshot{example(), time.Now()})
	for path, status := range map[string]int{"/atlas": 307, "/atlas/": 200, "/atlas/app.js": 200, "/atlas/api/graph": 200, "/atlas/api/config": 404, "/": 404} {
		check(path, good, status)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	w := httptest.NewRecorder()
	stream := httptest.NewRequestWithContext(ctx, "GET", "/atlas/api/events", nil)
	stream.Header.Set("X-Authentik-Uid", uid)
	handler.ServeHTTP(w, stream)
	if !strings.Contains(w.Body.String(), "data: refresh") {
		t.Fatal(w.Body.String())
	}
	req := httptest.NewRequest("POST", "/atlas/api/graph", nil)
	req.Header.Set("X-Authentik-Uid", uid)
	w = httptest.NewRecorder()
	handler.ServeHTTP(w, req)
	if w.Code != 405 {
		t.Fatalf("write method returned %d", w.Code)
	}
}
