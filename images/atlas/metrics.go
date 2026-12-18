package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"time"

	"k8s.io/apimachinery/pkg/util/validation"
)

type measurements struct {
	Updated   time.Time
	Server    *hostSample
	Workloads map[string]workloadSample
}

type hostSample struct {
	Updated                            time.Time
	CPU, CPUTotal, TemperatureC        *float64
	Memory, MemoryTotal, UptimeSeconds *uint64
	Disks                              []diskSample
}

type diskSample struct {
	Name                   string
	Used, Available, Total uint64
}

type workloadSample struct {
	Updated                            *time.Time
	CPU, CPULimit, CPURequest          *float64
	Memory, MemoryLimit, MemoryRequest *float64
	Partial                            bool
}

func (c *cluster) enableMetrics(namespace string) error {
	if namespace == "" {
		namespace = "platform"
	}
	if len(validation.IsDNS1123Label(namespace)) > 0 {
		return errors.New("invalid ATLAS_METRICS_NAMESPACE")
	}
	c.metricsNamespace = namespace
	return nil
}

func fresh(at, now time.Time) bool {
	return now.Sub(at) <= 2*time.Minute && at.Sub(now) <= 10*time.Second
}

func (c *cluster) hostMetrics(ctx context.Context) *hostSample {
	path := c.host + "/api/v1/namespaces/" + c.metricsNamespace + "/configmaps/atlas-host-metrics"
	req, err := http.NewRequestWithContext(ctx, "GET", path, nil)
	if err != nil {
		return nil
	}
	resp, err := c.client.Do(req)
	if err != nil {
		return nil
	}
	defer resp.Body.Close()
	var cm struct{ Data map[string]string }
	if resp.StatusCode != http.StatusOK || json.NewDecoder(resp.Body).Decode(&cm) != nil {
		return nil
	}
	var h hostSample
	if json.Unmarshal([]byte(cm.Data["snapshot.json"]), &h) != nil || !fresh(h.Updated, time.Now()) {
		return nil
	}
	if h.CPUTotal == nil || *h.CPUTotal <= 0 || (h.CPU != nil && (*h.CPU < 0 || *h.CPU > *h.CPUTotal)) ||
		h.MemoryTotal == nil || *h.MemoryTotal == 0 || h.Memory == nil || *h.Memory > *h.MemoryTotal {
		return nil
	}
	if h.TemperatureC != nil && (*h.TemperatureC < -50 || *h.TemperatureC > 150) {
		h.TemperatureC = nil
	}
	seen := map[string]bool{}
	for _, d := range h.Disks {
		if (d.Name != "System" && d.Name != "PostgreSQL" && d.Name != "Silo") ||
			seen[d.Name] || d.Total == 0 || d.Used > d.Total || d.Available > d.Total-d.Used {
			return nil
		}
		seen[d.Name] = true
	}
	return &h
}

// One bounded read per successful inventory refresh, independent of browser count.
func (s *store) collect(c *cluster, owners map[ownerKey]string) {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	host := make(chan *hostSample, 1)
	go func() { host <- c.hostMetrics(ctx) }()
	workloads := c.workloadMetrics(ctx, owners)
	server := <-host
	s.metrics.Store(&measurements{Updated: time.Now().UTC(), Server: server, Workloads: workloads})
}

func (s *store) serveMetrics(demo bool) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		now := time.Now().UTC()
		m := s.metrics.Load()
		if demo {
			m = exampleMetrics(now)
		}
		if m == nil || !fresh(m.Updated, now) {
			http.Error(w, "metrics unavailable", http.StatusServiceUnavailable)
			return
		}
		result := measurements{Updated: m.Updated, Server: m.Server}
		if result.Server != nil && !fresh(result.Server.Updated, now) {
			result.Server = nil
		}
		if m.Workloads != nil {
			result.Workloads = make(map[string]workloadSample, len(m.Workloads))
			for id, sample := range m.Workloads {
				if sample.Updated != nil && !fresh(*sample.Updated, now) {
					sample.markPartial()
				}
				result.Workloads[id] = sample
			}
		}
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(result)
	}
}
