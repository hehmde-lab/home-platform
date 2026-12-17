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
	g.Edges = []edge{
		{"entry", "proxy", "Route", "/", "Private ingress"},
		{"proxy", "auth", "Route", "/", "Identity portal"},
		{"proxy", "store", "Route", "/signed-media/gallery", "Signed media ingress"},
		{"proxy", "store", "Policy", "TCP 9000", "Object storage ingress"},
		{"proxy", "app/web", "Route", "/gallery", "Web ingress · Exact /gallery · Prefix /gallery/"},
		{"proxy", "app/api", "Route", "/gallery/api", "API ingress"},
		{"app/api", "db", "Policy", "TCP 5432", "Database ingress"},
		{"auth", "db", "Policy", "TCP 5432", "Identity egress"},
		{"app/api", "store", "Policy", "TCP 9000", "Object storage ingress"},
	}
	return g
}
