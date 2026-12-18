package main

import (
	"context"
	"time"

	core "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
)

type ownerKey struct {
	namespace, kind string
	uid             types.UID
}

func (i inventory) metricOwners() map[ownerKey]string {
	owners := map[ownerKey]string{}
	for _, d := range i.deployments {
		if d.UID != "" {
			owners[ownerKey{d.Namespace, "Deployment", d.UID}] = id(d)
		}
	}
	for _, cron := range i.cronjobs {
		for _, job := range i.jobs {
			if job.UID != "" && job.trigger(cron) != "" {
				owners[ownerKey{job.Namespace, "Job", job.UID}] = "@cronjob/" + cron.Namespace + "/" + cron.Name
			}
		}
	}
	return owners
}

// Keep only the fields needed to associate running Pods and their declared budgets.
type podSpec struct {
	meta.ObjectMeta `json:"metadata"`
	Spec            struct {
		Containers, InitContainers []containerSpec
		Resources                  *core.ResourceRequirements
	}
	Status struct{ Phase core.PodPhase }
}

type containerSpec struct {
	Name          string
	Resources     core.ResourceRequirements
	RestartPolicy *core.ContainerRestartPolicy
}

type podUsage struct {
	Metadata   struct{ Namespace, Name string }
	Timestamp  time.Time
	Containers []struct {
		Name  string
		Usage core.ResourceList
	}
}

func (c *cluster) workloadMetrics(ctx context.Context, owners map[ownerKey]string) map[string]workloadSample {
	var sets []meta.PartialObjectMetadata
	var pods []podSpec
	var samples []podUsage
	for _, ns := range c.namespaces {
		if list(ctx, c, "/apis/apps/v1", ns, "replicasets", &sets) != nil ||
			list(ctx, c, "/api/v1", ns, "pods", &pods) != nil ||
			list(ctx, c, "/apis/metrics.k8s.io/v1beta1", ns, "pods", &samples) != nil {
			return nil
		}
	}
	// Deployment -> ReplicaSet -> Pod. Use controller UIDs, never overlapping selectors.
	replicas := map[ownerKey]string{}
	for _, rs := range sets {
		if ref := meta.GetControllerOf(&rs); ref != nil && ref.Kind == "Deployment" && rs.UID != "" {
			replicas[ownerKey{rs.Namespace, "ReplicaSet", rs.UID}] = owners[ownerKey{rs.Namespace, ref.Kind, ref.UID}]
		}
	}
	byPod := map[string]podUsage{}
	for _, sample := range samples {
		byPod[sample.Metadata.Namespace+"/"+sample.Metadata.Name] = sample
	}
	result := map[string]workloadSample{}
	for _, p := range pods {
		ref := meta.GetControllerOf(&p)
		if p.Status.Phase != core.PodRunning || ref == nil {
			continue
		}
		key := ownerKey{p.Namespace, ref.Kind, ref.UID}
		id := replicas[key]
		if ref.Kind == "Job" {
			id = owners[key]
		}
		if id == "" {
			continue
		}
		total, ok := result[id]
		if !ok {
			total = emptySample()
		}
		total.addPod(p, byPod[p.Namespace+"/"+p.Name])
		result[id] = total
	}
	return result
}

func emptySample() workloadSample {
	return workloadSample{
		CPU: new(0.0), CPULimit: new(0.0), CPURequest: new(0.0),
		Memory: new(0.0), MemoryLimit: new(0.0), MemoryRequest: new(0.0),
	}
}

func (m *workloadSample) markPartial() {
	m.Partial = true
	m.CPU, m.Memory, m.Updated = nil, nil, nil
}

func (m *workloadSample) addPod(p podSpec, usage podUsage) {
	containers := p.Spec.Containers
	for _, init := range p.Spec.InitContainers {
		if init.RestartPolicy != nil && *init.RestartPolicy == core.ContainerRestartPolicyAlways {
			containers = append(containers, init)
		}
	}
	addBudget(&m.CPULimit, m.CPURequest, core.ResourceCPU, containers, p.Spec.Resources)
	addBudget(&m.MemoryLimit, m.MemoryRequest, core.ResourceMemory, containers, p.Spec.Resources)
	// Metrics Server keys by namespace/name. Reject old readings after Pod replacement.
	if m.Partial || usage.Timestamp.Before(p.CreationTimestamp.Time) || !fresh(usage.Timestamp, time.Now()) {
		m.markPartial()
		return
	}
	readings := map[string]core.ResourceList{}
	for _, sample := range usage.Containers {
		readings[sample.Name] = sample.Usage
	}
	for _, ctr := range containers {
		values := readings[ctr.Name]
		cpu, cpuOK := values[core.ResourceCPU]
		memory, memoryOK := values[core.ResourceMemory]
		if !cpuOK || !memoryOK || cpu.Sign() < 0 || memory.Sign() < 0 {
			m.markPartial()
			return
		}
		*m.CPU += cpu.AsApproximateFloat64()
		*m.Memory += memory.AsApproximateFloat64()
	}
	if m.Updated == nil || usage.Timestamp.Before(*m.Updated) {
		m.Updated = &usage.Timestamp
	}
}

// A Pod-level budget overrides individual container values for that resource.
// A single uncapped replica means there is no finite workload limit.
func addBudget(limit **float64, request *float64, name core.ResourceName, containers []containerSpec, pod *core.ResourceRequirements) {
	var sum, requested float64
	bounded := true
	for _, ctr := range containers {
		maximum := ctr.Resources.Limits[name]
		minimum := ctr.Resources.Requests[name]
		bounded = bounded && maximum.Sign() > 0
		sum += maximum.AsApproximateFloat64()
		requested += minimum.AsApproximateFloat64()
	}
	if pod != nil {
		if maximum, ok := pod.Limits[name]; ok {
			sum, bounded = maximum.AsApproximateFloat64(), maximum.Sign() > 0
		}
		if minimum, ok := pod.Requests[name]; ok {
			requested = minimum.AsApproximateFloat64()
		}
	}
	*request += requested
	if !bounded {
		*limit = nil
	} else if *limit != nil {
		**limit += sum
	}
}
