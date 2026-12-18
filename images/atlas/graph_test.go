package main

import (
	"encoding/json"
	"strings"
	"testing"

	apps "k8s.io/api/apps/v1"
)

func TestAppIconPath(t *testing.T) {
	var d apps.Deployment
	d.Labels = map[string]string{prefix + "name": "photos", prefix + "instance": "gallery", prefix + "component": "api"}
	const path = "/family-photos/.well-known/app-icon.png"
	for _, tc := range []struct{ input, want string }{
		{path, path}, {"", ""}, {"https://external.invalid" + path, ""}, {"/" + path, ""},
		{"/../" + path, ""}, {path + "?redirect=1", ""}, {"/" + strings.Repeat("a", 49) + "/.well-known/app-icon.png", ""},
		{"/other%2fbase/.well-known/app-icon.png", ""}, {"data:image/png;base64,AAAA", ""},
	} {
		d.Annotations = map[string]string{"home-platform.hehmde.dev/app-icon-path": tc.input}
		if got := workload(d).IconPath; got != tc.want {
			t.Errorf("%q returned %q", tc.input, got)
		}
	}
	d.Labels = nil
	d.Spec.Template.Labels = map[string]string{"app": "platform-api-errors"}
	if workload(d).Kind != "Gateway helper" {
		t.Fatal("icon service must remain infrastructure")
	}
}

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

func TestAtlasIconIsNotAnApplicationRoute(t *testing.T) {
	var inv inventory
	for data, dst := range map[string]any{
		`[{"metadata":{"name":"platform-atlas","namespace":"platform"},"spec":{"template":{"metadata":{"labels":{"app":"platform-atlas"}}}}}]`: &inv.deployments,
		`[{"metadata":{"name":"platform-atlas","namespace":"platform"},"spec":{"selector":{"app":"platform-atlas"}}}]`:                         &inv.services,
	} {
		if err := json.Unmarshal([]byte(data), dst); err != nil {
			t.Fatal(err)
		}
	}
	const icon = `[{"metadata":{"namespace":"platform","name":"platform-app-icon","annotations":{
		"traefik.ingress.kubernetes.io/router.middlewares":"platform-platform-app-icon@kubernetescrd"}},
		"spec":{"ingressClassName":"traefik","rules":[{"http":{"paths":[{"path":"/atlas/.well-known/app-icon.png",
		"pathType":"Exact","backend":{"service":{"name":"platform-atlas","port":{"number":8080}}}}]}}]}}]`
	for _, tc := range []struct{ from, to string }{
		{"", ""}, {"Exact", "Prefix"}, {"app-icon.png", "other"}, {"8080", "8000"},
		{"platform-app-icon@", "unexpected@"}, {"platform-app-icon", "another-ingress"},
	} {
		input := strings.Replace(icon, tc.from, tc.to, 1)
		if err := json.Unmarshal([]byte(input), &inv.ingresses); err != nil {
			t.Fatal(err)
		}
		edges := inv.build().Edges
		if tc.from == "" {
			if len(edges) != 0 {
				t.Fatal("the exact static icon route changed the Atlas lock")
			}
		} else if len(edges) != 1 || edges[0].Authentik {
			t.Fatalf("expected an unprotected route for %s: %+v", tc.to, edges)
		}
	}
}

func TestAuthentikRoutes(t *testing.T) {
	const forward = "platform-platform-forward-auth@kubernetescrd"
	const atlas = "platform-atlas-auth@kubernetescrd"
	for _, tc := range []struct {
		name, namespace, class, chain string
		want                          bool
	}{
		{"application", "photos", "traefik", "clear, photos-platform-forward-auth@kubernetescrd ,rewrite", true},
		{"atlas", "platform", "traefik", atlas, true},
		{"missing", "photos", "traefik", "", false},
		{"access check alone", "photos", "traefik", "photos-platform-app-access@kubernetescrd", false},
		{"other namespace", "photos", "traefik", forward, false},
		{"atlas outside platform", "photos", "traefik", atlas, false},
		{"similar name", "platform", "traefik", "other-" + forward, false},
		{"other controller", "platform", "tailscale", forward, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var inv inventory
			for data, dst := range map[string]any{
				`[{"metadata":{"name":"app"},"spec":{"template":{"metadata":{"labels":{"app":"viewer"}}}}}]`: &inv.deployments,
				`[{"metadata":{"name":"web"},"spec":{"selector":{"app":"viewer"}}}]`:                         &inv.services,
				`[{"metadata":{"name":"first","annotations":{}},"spec":{"defaultBackend":{"service":{"name":"web"}}}},
				  {"metadata":{"name":"second"},"spec":{"ingressClassName":"traefik","rules":[{"http":{"paths":[{"path":"/other","backend":{"service":{"name":"web"}}}]}}]}}]`: &inv.ingresses,
			} {
				if err := json.Unmarshal([]byte(data), dst); err != nil {
					t.Fatal(err)
				}
			}
			inv.deployments[0].Namespace = tc.namespace
			inv.services[0].Namespace = tc.namespace
			for j := range inv.ingresses {
				inv.ingresses[j].Namespace = tc.namespace
			}
			ing := &inv.ingresses[0]
			ing.Spec.IngressClassName = &tc.class
			ing.Annotations["traefik.ingress.kubernetes.io/router.middlewares"] = tc.chain
			edges := inv.build().Edges
			if len(edges) != 2 {
				t.Fatal(edges)
			}
			for _, e := range edges {
				if e.Authentik != (tc.want && e.Label == "Default") {
					t.Fatalf("unexpected route protection: %+v", e)
				}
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
