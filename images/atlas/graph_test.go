package main

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestRoutePairs(t *testing.T) {
	var inv inventory
	if err := json.Unmarshal([]byte(`[{"metadata":{"name":"viewer","namespace":"platform"},"spec":{"template":{"metadata":{"labels":{"app":"viewer"}}}}}]`), &inv.deployments); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal([]byte(`[{"metadata":{"name":"web","namespace":"platform"},"spec":{"selector":{"app":"viewer"}}}]`), &inv.services); err != nil {
		t.Fatal(err)
	}
	const exact = `{"path":"/map","pathType":"Exact","backend":{"service":{"name":"web","port":{"number":80}}}}`
	const prefix = `{"path":"/map/","pathType":"Prefix","backend":{"service":{"name":"web","port":{"number":80}}}}`
	rule := func(host, paths string) string {
		return `{"host":"` + host + `","http":{"paths":[` + paths + `]}}`
	}
	for _, tc := range []struct {
		name, rules string
		want        int
	}{
		{"pair", rule("one", exact+","+prefix), 1},
		{"reverse order", rule("one", prefix+","+exact), 1},
		{"different host", rule("one", exact) + "," + rule("two", prefix), 2},
		{"two hosts with matching pairs", rule("one", exact+","+prefix) + "," + rule("two", exact+","+prefix), 2},
		{"same prefix on two ports", rule("one", prefix+","+strings.Replace(prefix, "80", "81", 1)), 2},
		{"different port", rule("one", exact+","+strings.Replace(prefix, "80", "81", 1)), 2},
		{"different path", rule("one", exact+","+strings.Replace(prefix, "/map/", "/map/api/", 1)), 2},
		{"two exacts", rule("one", exact+","+strings.Replace(prefix, "Prefix", "Exact", 1)), 2},
	} {
		t.Run(tc.name, func(t *testing.T) {
			input := `[{"metadata":{"namespace":"platform","name":"entry"},"spec":{"rules":[` + tc.rules + `]}}]`
			if err := json.Unmarshal([]byte(input), &inv.ingresses); err != nil {
				t.Fatal(err)
			}
			edges := inv.build().Edges
			if len(edges) != tc.want {
				t.Fatalf("want %d connections, got %+v", tc.want, edges)
			}
			if tc.want == 1 && (edges[0].Label != "/map" || !strings.Contains(edges[0].Evidence, "Exact /map") || !strings.Contains(edges[0].Evidence, "Prefix /map/")) {
				t.Fatalf("missing path details: %+v", edges)
			}
		})
	}
}

func TestStoragePolicyPeers(t *testing.T) {
	var inv inventory
	const deployments = `[
		{"metadata":{"namespace":"platform","name":"silo"},"spec":{"template":{"metadata":{"labels":{"app.kubernetes.io/name":"silo"}}}}},
		{"metadata":{"namespace":"kube-system","name":"traefik","labels":{"app.kubernetes.io/name":"traefik"}},"spec":{"template":{"metadata":{"labels":{"app.kubernetes.io/name":"traefik"}}}}},
		{"metadata":{"namespace":"photos","name":"api","labels":{"app.kubernetes.io/name":"photos","app.kubernetes.io/instance":"photos","app.kubernetes.io/component":"api"}},"spec":{"template":{"metadata":{"labels":{"app.kubernetes.io/component":"api"}}}}},
		{"metadata":{"namespace":"other","name":"api"},"spec":{"template":{"metadata":{"labels":{"app.kubernetes.io/component":"api"}}}}}
	]`
	const policies = `[{"metadata":{"namespace":"platform","name":"storage"},"spec":{
		"podSelector":{"matchLabels":{"app.kubernetes.io/name":"silo"}},
		"ingress":[{"from":[
			{"namespaceSelector":{"matchLabels":{"kubernetes.io/metadata.name":"photos"}},"podSelector":{"matchLabels":{"app.kubernetes.io/component":"api"}}},
			{"namespaceSelector":{"matchLabels":{"kubernetes.io/metadata.name":"kube-system"}},"podSelector":{"matchLabels":{"app.kubernetes.io/name":"traefik"}}}
		],"ports":[{"protocol":"TCP","port":9000}]}]
	}}]`
	if err := json.Unmarshal([]byte(deployments), &inv.deployments); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal([]byte(policies), &inv.policies); err != nil {
		t.Fatal(err)
	}
	g := inv.build()
	if len(g.Edges) != 2 || g.Edges[0].From != "kube-system/traefik" || g.Edges[1].From != "photos/api" {
		t.Fatal(g.Edges)
	}
	for _, e := range g.Edges {
		if e.To != "platform/silo" || e.Kind != "Policy" || e.Label != "TCP 9000" {
			t.Fatal(e)
		}
	}
	inv.deployments = inv.deployments[:1]
	if edges := inv.build().Edges; len(edges) != 0 {
		t.Fatalf("invented hidden peers: %v", edges)
	}
}
