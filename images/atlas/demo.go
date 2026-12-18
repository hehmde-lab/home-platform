package main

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
	g.Edges = []edge{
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
