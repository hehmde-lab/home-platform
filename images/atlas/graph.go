package main

import (
	"cmp"
	"slices"
	"strconv"
	"strings"

	apps "k8s.io/api/apps/v1"
	netv1 "k8s.io/api/networking/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/labels"
)

type node struct {
	ID, Name, Namespace, App, Instance, Kind string
	Ready, Desired                           *int32
}
type edge struct{ From, To, Kind, Label, Evidence string }
type graph struct {
	Nodes []node
	Edges []edge
	Demo  bool
}

const prefix = "app.kubernetes.io/"

func id(d apps.Deployment) string { return d.Namespace + "/" + d.Name }

func workload(d apps.Deployment) node {
	n := node{ID: id(d), Namespace: d.Namespace, Name: d.Name, Kind: "Deployment", Ready: &d.Status.ReadyReplicas, Desired: d.Spec.Replicas}
	name, instance, part := d.Labels[prefix+"name"], d.Labels[prefix+"instance"], d.Labels[prefix+"component"]
	if !(name == "traefik" && d.Namespace == "kube-system") && name != "" && instance != "" && part != "" {
		n.Name, n.App, n.Instance, n.Kind = part, name, instance, "Component"
		return n
	}
	if name == "" {
		name = d.Spec.Template.Labels[prefix+"name"]
	}
	switch name {
	case "postgres", "postgresql":
		n.Kind = "PostgreSQL"
	case "silo":
		n.Kind = "Silo"
	case "traefik":
		n.Kind = "Traefik"
	case "atlas", "platform-atlas":
		n.Kind = "Atlas"
	default:
		switch d.Spec.Template.Labels["app"] {
		case "platform-atlas":
			n.Kind = "Atlas"
		case "platform-authentik-worker":
			n.Kind = "Authentik worker"
		case "platform-authentik-server":
			n.Kind = "Authentik"
		}
	}
	return n
}

func matches(d apps.Deployment, s meta.LabelSelector) bool {
	selector, err := meta.LabelSelectorAsSelector(&s)
	return err == nil && selector.Matches(labels.Set(d.Spec.Template.Labels))
}

// Restrict attribution to explicit pod peers in one known namespace. Broad
// CIDRs, namespace-wide grants and wildcard rules aren't component links.
func peerMatches(d apps.Deployment, local string, p netv1.NetworkPolicyPeer) bool {
	if p.PodSelector == nil || len(p.PodSelector.MatchLabels)+len(p.PodSelector.MatchExpressions) == 0 {
		return false
	}
	if s := p.NamespaceSelector; s != nil {
		if len(s.MatchLabels) != 1 || len(s.MatchExpressions) > 0 {
			return false
		}
		local = s.MatchLabels["kubernetes.io/metadata.name"]
	}
	return d.Namespace == local && matches(d, *p.PodSelector)
}

// Pair only the base URL and its subtree within one Ingress host rule.
// The Service name and port must both agree, even for a shared Deployment.
func visitPaths(paths []netv1.HTTPIngressPath, visit func(netv1.IngressBackend, string, string)) {
	type key struct {
		path string
		svc  netv1.IngressServiceBackend
	}
	prefixes := map[key]bool{}
	for _, p := range paths {
		if p.Backend.Service != nil && p.PathType != nil && *p.PathType == netv1.PathTypePrefix {
			prefixes[key{p.Path, *p.Backend.Service}] = true
		}
	}
	for _, p := range paths {
		if p.Backend.Service == nil {
			continue
		}
		detail := ""
		if p.PathType != nil {
			detail = string(*p.PathType) + " " + p.Path
			if *p.PathType == netv1.PathTypePrefix {
				continue
			}
			subtree := key{p.Path + "/", *p.Backend.Service}
			if *p.PathType == netv1.PathTypeExact && !strings.HasSuffix(p.Path, "/") && prefixes[subtree] {
				detail += " · Prefix " + subtree.path
				delete(prefixes, subtree)
			}
		}
		visit(p.Backend, p.Path, detail)
	}
	for k := range prefixes {
		visit(netv1.IngressBackend{Service: &k.svc}, k.path, "Prefix "+k.path)
	}
}

func (i inventory) build() graph {
	nodes := map[string]node{}
	edges := map[edge]bool{}
	add := func(from, to, kind, label, source string) {
		if from != to {
			edges[edge{from, to, kind, label, source}] = true
		}
	}
	backends := map[string][]string{}
	for _, d := range i.deployments {
		n := workload(d)
		nodes[n.ID] = n
		for _, s := range i.services {
			if s.Namespace == d.Namespace && len(s.Spec.Selector) > 0 && labels.SelectorFromSet(s.Spec.Selector).Matches(labels.Set(d.Spec.Template.Labels)) {
				key := s.Namespace + "/" + s.Name
				backends[key] = append(backends[key], n.ID)
			}
		}
	}
	for _, ing := range i.ingresses {
		class := ing.Annotations["kubernetes.io/ingress.class"]
		if ing.Spec.IngressClassName != nil {
			class = *ing.Spec.IngressClassName
		}
		if class == "" {
			class = "Ingress"
		}
		source := "@ingress/" + class
		if class == "traefik" {
			var candidates []string
			for key, n := range nodes {
				if n.Kind == "Traefik" && n.Namespace == "kube-system" {
					candidates = append(candidates, key)
				}
			}
			if len(candidates) == 1 {
				source = candidates[0]
			}
		}
		ingress := ing.Namespace + "/" + ing.Name
		ruleName := ingress
		route := func(b netv1.IngressBackend, path, detail string) {
			if b.Service == nil {
				return
			}
			svc := ing.Namespace + "/" + b.Service.Name
			targets := backends[svc]
			if len(targets) == 0 {
				return
			}
			if _, ok := nodes[source]; !ok {
				nodes[source] = node{ID: source, Name: class, Kind: "Ingress class"}
			}
			evidence := ruleName + " via " + svc
			if port := b.Service.Port; port.Name != "" {
				evidence += ":" + port.Name
			} else if port.Number != 0 {
				evidence += ":" + strconv.Itoa(int(port.Number))
			}
			if detail != "" {
				evidence += " · " + detail
			}
			for _, to := range targets {
				add(source, to, "Route", path, evidence)
			}
		}
		if ing.Spec.DefaultBackend != nil {
			route(*ing.Spec.DefaultBackend, "Default", "")
		}
		for index, rule := range ing.Spec.Rules {
			if rule.HTTP == nil {
				continue
			}
			// Distinguish hosts without publishing their DNS names.
			if len(ing.Spec.Rules) > 1 {
				ruleName = ingress + " rule " + strconv.Itoa(index+1)
			}
			visitPaths(rule.HTTP.Paths, route)
		}
	}
	for _, policy := range i.policies {
		sel := policy.Spec.PodSelector
		if len(sel.MatchLabels)+len(sel.MatchExpressions) == 0 {
			continue
		}
		link := func(from, to apps.Deployment, ports []netv1.NetworkPolicyPort, dir string) {
			var names []string
			for _, p := range ports {
				if p.Port != nil {
					name := p.Port.String()
					if p.EndPort != nil {
						name += "–" + strconv.Itoa(int(*p.EndPort))
					}
					if p.Protocol != nil {
						name = string(*p.Protocol) + " " + name
					}
					names = append(names, name)
				}
			}
			if len(names) == 0 {
				names = []string{"Allowed"}
			}
			add(id(from), id(to), "Policy", strings.Join(names, ", "), policy.Namespace+"/"+policy.Name+" ("+dir+")")
		}
		for _, local := range i.deployments {
			if local.Namespace != policy.Namespace || !matches(local, sel) {
				continue
			}
			for _, remote := range i.deployments {
				for _, rule := range policy.Spec.Ingress {
					for _, peer := range rule.From {
						if peerMatches(remote, policy.Namespace, peer) {
							link(remote, local, rule.Ports, "ingress")
						}
					}
				}
				for _, rule := range policy.Spec.Egress {
					for _, peer := range rule.To {
						if peerMatches(remote, policy.Namespace, peer) {
							link(local, remote, rule.Ports, "egress")
						}
					}
				}
			}
		}
	}
	g := graph{Nodes: []node{}, Edges: []edge{}}
	for _, n := range nodes {
		g.Nodes = append(g.Nodes, n)
	}
	for e := range edges {
		g.Edges = append(g.Edges, e)
	}
	slices.SortFunc(g.Nodes, func(a, b node) int { return cmp.Compare(a.ID, b.ID) })
	slices.SortFunc(g.Edges, func(a, b edge) int {
		return cmp.Or(cmp.Compare(a.From, b.From), cmp.Compare(a.To, b.To), cmp.Compare(a.Kind, b.Kind), cmp.Compare(a.Label, b.Label), cmp.Compare(a.Evidence, b.Evidence))
	})
	return g
}
