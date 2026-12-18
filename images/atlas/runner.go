package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net/http"
	"net/url"
	"slices"
	"time"

	batch "k8s.io/api/batch/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/util/validation"
)

type runRequest struct {
	Namespace, Name, Revision string
}

func (c *cluster) enableManualRuns(origin string) error {
	u, err := url.Parse(origin)
	if err != nil || u.Scheme != "https" || u.Hostname() == "" || origin != "https://"+u.Host {
		return errors.New("invalid ATLAS_ORIGIN")
	}
	c.manualOrigin = origin
	return nil
}

func (c *cluster) manualRun(uid string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if len(r.Header.Values("Origin")) != 1 || r.Header.Get("Origin") != c.manualOrigin ||
			r.Header.Get("X-Atlas-Action") != "run" || r.Header.Get("Content-Type") != "application/json" {
			http.Error(w, "request denied", 403)
			return
		}
		var target runRequest
		decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1024))
		decoder.DisallowUnknownFields()
		if decoder.Decode(&target) != nil || decoder.Decode(new(any)) != io.EOF ||
			len(validation.IsDNS1123Label(target.Namespace)) > 0 || len(validation.IsDNS1123Label(target.Name)) > 0 || len(target.Revision) != 32 {
			http.Error(w, "invalid target", 400)
			return
		}
		ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
		defer cancel()
		name, status := c.start(ctx, target)
		actor := sha256.Sum256([]byte(uid))
		log.Printf("manual run actor=%x target=%s/%s job=%s status=%d", actor[:8], target.Namespace, target.Name, name, status)
		if status != http.StatusCreated {
			http.Error(w, http.StatusText(status), status)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		json.NewEncoder(w).Encode(struct{ Name string }{name})
	}
}

func (c *cluster) start(ctx context.Context, target runRequest) (string, int) {
	if !slices.Contains(c.namespaces, "") && !slices.Contains(c.namespaces, target.Namespace) {
		return "", 403
	}
	base := c.host + "/apis/batch/v1/namespaces/" + target.Namespace
	req, err := http.NewRequestWithContext(ctx, "GET", base+"/cronjobs/"+target.Name, nil)
	if err != nil {
		return "", 503
	}
	resp, err := c.client.Do(req)
	if err != nil {
		return "", 503
	}
	defer resp.Body.Close()
	if resp.StatusCode == 403 || resp.StatusCode == 404 {
		return "", 403
	}
	var cron batch.CronJob
	if resp.StatusCode != 200 || json.NewDecoder(resp.Body).Decode(&cron) != nil {
		return "", 503
	}
	if cron.Namespace != target.Namespace || cron.Name != target.Name || cron.Annotations[optIn] != "true" || cron.UID == "" {
		return "", 403
	}
	var jobs []jobSummary
	if list(ctx, c, "/apis/batch/v1", target.Namespace, "jobs", &jobs) != nil {
		return "", 503
	}
	revision := summarize(cron, jobs).Revision
	if revision == "" || revision != target.Revision {
		return "", 409
	}
	ttl := int32(86400)
	job := batch.Job{
		TypeMeta:   meta.TypeMeta{Kind: "Job", APIVersion: "batch/v1"},
		ObjectMeta: meta.ObjectMeta{Namespace: cron.Namespace, Name: "atlas-" + revision, Labels: map[string]string{sourceUID: string(cron.UID), sourceName: cron.Name}},
		Spec:       cron.Spec.JobTemplate.Spec,
	}
	job.Spec.TTLSecondsAfterFinished = &ttl
	body, err := json.Marshal(job)
	if err != nil {
		return "", 503
	}
	submit, err := http.NewRequestWithContext(ctx, "POST", base+"/jobs", bytes.NewReader(body))
	if err != nil {
		return "", 503
	}
	submit.Header.Set("Content-Type", "application/json")
	result, err := c.client.Do(submit)
	if err != nil {
		return job.Name, 503
	}
	defer result.Body.Close()
	switch result.StatusCode {
	case 201, 403, 409:
		return job.Name, result.StatusCode
	default:
		return job.Name, 503
	}
}
