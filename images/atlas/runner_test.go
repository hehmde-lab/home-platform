package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"testing"

	batch "k8s.io/api/batch/v1"
	core "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
)

func fixtureCron() batch.CronJob {
	var cron batch.CronJob
	cron.Name = "nightly"
	cron.Namespace = "team"
	cron.UID = "fixture"
	cron.ResourceVersion = "1"
	cron.Annotations = map[string]string{optIn: "true"}
	cron.Spec.JobTemplate.Spec.Template.Spec.Containers = []core.Container{{Name: "worker", Image: "approved", Env: []core.EnvVar{{Name: "FIXTURE", Value: "sensitive"}}}}
	return cron
}

func TestRunner(t *testing.T) {
	uid := strings.Repeat("a", 64)
	const origin = "https://example.test"
	source := fixtureCron()
	revision := summarize(source, nil).Revision
	valid := runRequest{"team", "nightly", revision}
	job := jobSummary{ObjectMeta: meta.ObjectMeta{Namespace: "team", Name: "atlas-" + revision, Labels: map[string]string{sourceName: source.Name, sourceUID: string(source.UID)}}}
	for _, tc := range []struct {
		name string
		want int
	}{
		{"create", 201}, {"wrong user", 403}, {"duplicate user", 403}, {"foreign origin", 403}, {"no action", 403}, {"other namespace", 403}, {"invalid name", 400}, {"overrides", 400}, {"opt out", 403}, {"suspended", 409}, {"changed", 409}, {"busy", 409}, {"no inventory", 503}, {"race", 409}, {"admission denied", 403}, {"api error", 503},
	} {
		t.Run(tc.name, func(t *testing.T) {
			reads, writes := 0, 0
			cron := fixtureCron()
			switch tc.name {
			case "opt out":
				cron.Annotations = nil
			case "suspended":
				v := true
				cron.Spec.Suspend = &v
			case "changed":
				cron.ResourceVersion = "2"
			}
			client := &http.Client{Transport: transport(func(r *http.Request) (*http.Response, error) {
				switch r.Method + " " + r.URL.Path {
				case "GET /apis/batch/v1/namespaces/team/cronjobs/nightly":
					reads++
					raw, _ := json.Marshal(cron)
					return reply(200, string(raw)), nil
				case "GET /apis/batch/v1/namespaces/team/jobs":
					reads++
					if tc.name == "no inventory" {
						return reply(403, ""), nil
					}
					var items = []jobSummary{}
					if tc.name == "busy" {
						items = append(items, job)
					}
					raw, _ := json.Marshal(items)
					return reply(200, `{"items":`+string(raw)+"}"), nil
				case "POST /apis/batch/v1/namespaces/team/jobs":
					writes++
					var got batch.Job
					if err := json.NewDecoder(r.Body).Decode(&got); err != nil {
						t.Fatal(err)
					}
					if got.Name != job.Name || got.Namespace != "team" || !reflect.DeepEqual(got.Labels, job.Labels) || *got.Spec.TTLSecondsAfterFinished != 86400 || len(got.OwnerReferences) != 0 {
						t.Fatal("unexpected manual Job metadata")
					}
					got.Spec.TTLSecondsAfterFinished = nil
					if !reflect.DeepEqual(got.Spec, source.Spec.JobTemplate.Spec) {
						t.Fatal("changed Job template")
					}
					return reply(tc.want, "sensitive"), nil
				default:
					t.Fatalf("unexpected %s %s", r.Method, r.URL)
					return nil, nil
				}
			})}
			c := cluster{host: "https://cluster", client: client, namespaces: []string{"team"}}
			if err := c.enableManualRuns(origin); err != nil {
				t.Fatal(err)
			}
			input := valid
			if tc.name == "other namespace" {
				input.Namespace = "another"
			}
			if tc.name == "invalid name" {
				input.Name = "../other"
			}
			data, _ := json.Marshal(input)
			payload := string(data)
			if tc.name == "overrides" {
				payload = payload[:len(payload)-1] + `,"image":"other"}`
			}
			req := httptest.NewRequest("POST", "/atlas/api/runs", strings.NewReader(payload))
			req.Header.Set("X-Authentik-Uid", uid)
			req.Header.Set("Origin", origin)
			req.Header.Set("Content-Type", "application/json")
			req.Header.Set("X-Atlas-Action", "run")
			switch tc.name {
			case "wrong user":
				req.Header.Set("X-Authentik-Uid", strings.Repeat("b", 64))
			case "duplicate user":
				req.Header.Add("X-Authentik-Uid", uid)
			case "foreign origin":
				req.Header.Set("Origin", "https://other.test")
			case "no action":
				req.Header.Del("X-Atlas-Action")
			}
			w := httptest.NewRecorder()
			new(store).handler(uid, false, &c).ServeHTTP(w, req)
			if w.Code != tc.want || strings.Contains(w.Body.String(), "sensitive") {
				t.Fatalf("status=%d, response=%s", w.Code, w.Body)
			}
			switch tc.name {
			case "create", "race", "api error", "admission denied":
				if writes != 1 || reads != 2 {
					t.Fatal("expected one submit")
				}
			case "opt out", "suspended", "changed", "busy", "no inventory":
				if writes != 0 {
					t.Fatal("submitted rejected request")
				}
			default:
				if writes+reads != 0 {
					t.Fatal("unauthorized API access")
				}
			}
		})
	}
}

func TestCombinedRoutes(t *testing.T) {
	uid := strings.Repeat("a", 64)
	s := new(store)
	s.current.Store(&snapshot{Graph: example()})
	for _, tc := range []struct {
		name          string
		enabled, demo bool
		want          int
	}{
		{"disabled", false, false, 404},
		{"demo", true, true, 404},
		{"enabled", true, false, 400},
	} {
		t.Run(tc.name, func(t *testing.T) {
			c := new(cluster)
			if tc.enabled {
				if err := c.enableManualRuns("https://example.test"); err != nil {
					t.Fatal(err)
				}
			}
			h := s.handler(uid, tc.demo, c)
			check := func(method, path, user string, want int) {
				t.Helper()
				r := httptest.NewRequest(method, path, nil)
				r.Header.Set("Origin", "https://example.test")
				r.Header.Set("Content-Type", "application/json")
				r.Header.Set("X-Atlas-Action", "run")
				if user != "" {
					r.Header.Set("X-Authentik-Uid", user)
				}
				w := httptest.NewRecorder()
				h.ServeHTTP(w, r)
				if w.Code != want {
					t.Fatalf("%s %s got %d want %d", method, path, w.Code, want)
				}
			}
			check("GET", "/atlas/api/graph", uid, 200)
			// An empty body reaches validation only on the combined admin server.
			check("POST", "/atlas/api/runs", uid, tc.want)
			if !tc.demo {
				check("GET", "/atlas/api/graph", "", 403)
				check("POST", "/atlas/api/runs", "", 403)
			}
			if tc.enabled && !tc.demo {
				check("GET", "/atlas/api/runs", uid, 405)
			}
		})
	}
}

func TestInvalidManualOrigin(t *testing.T) {
	for _, origin := range []string{"", "http://example.test", "https://", "https://example.test/path", "https://user@example.test"} {
		c := new(cluster)
		if c.enableManualRuns(origin) == nil || c.manualOrigin != "" {
			t.Errorf("accepted %q", origin)
		}
	}
}

func TestRunHistory(t *testing.T) {
	c := fixtureCron()
	initial := summarize(c, nil)
	done := jobSummary{ObjectMeta: meta.ObjectMeta{Name: "manual", Namespace: c.Namespace, Labels: map[string]string{sourceUID: string(c.UID), sourceName: c.Name}}, Status: batch.JobStatus{Conditions: []batch.JobCondition{{Type: batch.JobComplete, Status: core.ConditionTrue}}}}
	unrelated := done
	unrelated.Namespace = "other"
	unrelated.Status = batch.JobStatus{}
	s := summarize(c, []jobSummary{done, unrelated})
	if s.Active || len(s.Runs) != 1 || s.Runs[0].Trigger != "Manual" || s.Runs[0].State != "Succeeded" || s.Revision == initial.Revision || s.Revision == "" {
		t.Fatal(s)
	}
	inv := inventory{}
	if inv.scheduledWorkload(c).Cron.Revision != "" {
		t.Fatal("manual controls enabled by default")
	}
	inv.manualRuns = true
	if inv.scheduledWorkload(c).Cron.Revision == "" {
		t.Fatal("approved control missing")
	}
}
