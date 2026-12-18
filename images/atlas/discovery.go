package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"strings"
	"time"

	apps "k8s.io/api/apps/v1"
	batch "k8s.io/api/batch/v1"
	core "k8s.io/api/core/v1"
	netv1 "k8s.io/api/networking/v1"
	"k8s.io/apimachinery/pkg/util/validation"
	"k8s.io/client-go/rest"
)

type inventory struct {
	manualRuns  bool
	cronjobs    []batch.CronJob
	jobs        []jobSummary
	deployments []apps.Deployment
	services    []core.Service
	ingresses   []netv1.Ingress
	policies    []netv1.NetworkPolicy
}

type cluster struct {
	manualOrigin     string
	metricsNamespace string
	host             string
	client           *http.Client
	namespaces       []string
}

func inCluster(scope string) (*cluster, error) {
	namespaces := strings.Split(scope, ",")
	if scope == "*" {
		namespaces = []string{""}
	} else {
		for _, ns := range namespaces {
			if len(validation.IsDNS1123Label(ns)) != 0 {
				return nil, fmt.Errorf("invalid ATLAS_NAMESPACES")
			}
		}
	}
	cfg, err := rest.InClusterConfig()
	if err != nil {
		return nil, err
	}
	cfg.Timeout = 10 * time.Second
	client, err := rest.HTTPClientFor(cfg)
	if err != nil {
		return nil, err
	}
	client.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	return &cluster{host: cfg.Host, client: client, namespaces: namespaces}, nil
}

// Decode only one page at a time. No Kubernetes objects are served to the UI.
func list[T any](ctx context.Context, c *cluster, base, ns, resource string, out *[]T) error {
	path := c.host + base
	if ns != "" {
		path += "/namespaces/" + ns
	}
	token := ""
	for {
		req, err := http.NewRequestWithContext(ctx, "GET", path+"/"+resource+"?limit=200&continue="+url.QueryEscape(token), nil)
		if err != nil {
			return err
		}
		resp, err := c.client.Do(req)
		if err != nil {
			return err
		}
		if resp.StatusCode != 200 {
			resp.Body.Close()
			return fmt.Errorf("list %s: HTTP %d", resource, resp.StatusCode)
		}
		var page struct {
			Metadata struct{ Continue string }
			Items    []T
		}
		err = json.NewDecoder(resp.Body).Decode(&page)
		resp.Body.Close()
		if err != nil || page.Items == nil {
			return fmt.Errorf("invalid %s list", resource)
		}
		*out = append(*out, page.Items...)
		token = page.Metadata.Continue
		if token == "" {
			return nil
		}
	}
}

func (c *cluster) discover(ctx context.Context) (graph, error) {
	inv := inventory{manualRuns: c.manualOrigin != ""}
	for _, ns := range c.namespaces {
		if err := list(ctx, c, "/apis/apps/v1", ns, "deployments", &inv.deployments); err != nil {
			return graph{}, err
		}
		if err := list(ctx, c, "/apis/batch/v1", ns, "cronjobs", &inv.cronjobs); err != nil {
			return graph{}, err
		}
		if err := list(ctx, c, "/apis/batch/v1", ns, "jobs", &inv.jobs); err != nil {
			return graph{}, err
		}
		if err := list(ctx, c, "/api/v1", ns, "services", &inv.services); err != nil {
			return graph{}, err
		}
		if err := list(ctx, c, "/apis/networking.k8s.io/v1", ns, "ingresses", &inv.ingresses); err != nil {
			return graph{}, err
		}
		if err := list(ctx, c, "/apis/networking.k8s.io/v1", ns, "networkpolicies", &inv.policies); err != nil {
			return graph{}, err
		}
	}
	g := inv.build()
	if c.metricsNamespace != "" {
		g.owners = inv.metricOwners()
	}
	return g, nil
}
