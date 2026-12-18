package main

import (
	"context"
	"crypto/subtle"
	"embed"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"net/http"
	"os"
	"regexp"
	"sync/atomic"
	"time"
)

//go:embed web
var assets embed.FS

type snapshot struct {
	Graph   graph
	Updated time.Time
}
type store struct {
	current atomic.Pointer[snapshot]
	metrics atomic.Pointer[measurements]
}

func (s *store) refresh(c *cluster) {
	for {
		ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
		g, err := c.discover(ctx)
		cancel()
		if err != nil {
			log.Printf("discovery failed: %v", err)
			s.current.Store(nil)
			s.metrics.Store(nil)
		} else {
			s.current.Store(&snapshot{g, time.Now().UTC()})
			if c.metricsNamespace != "" {
				go s.collect(c, g.owners)
			}
		}
		time.Sleep(30 * time.Second)
	}
}

// Notify clients of revisions, then periodically force a new gateway check.
func (s *store) events(w http.ResponseWriter, r *http.Request) {
	f, ok := w.(http.Flusher)
	if !ok {
		http.Error(w, "stream unavailable", 503)
		return
	}
	w.Header().Set("Content-Type", "text/event-stream")
	ticker := time.NewTicker(5 * time.Second)
	defer ticker.Stop()
	timeout := time.NewTimer(time.Minute)
	defer timeout.Stop()
	var previous *snapshot
	first := true
	for {
		current := s.current.Load()
		if first || current != previous {
			fmt.Fprint(w, "data: refresh\n\n")
			previous = current
			first = false
		} else {
			fmt.Fprint(w, ": keepalive\n\n")
		}
		f.Flush()
		select {
		case <-timeout.C:
			return
		case <-r.Context().Done():
			return
		case <-ticker.C:
		}
	}
}

var uidFormat = regexp.MustCompile("^[a-f0-9]{64}$")

const atlasIconPath = "/atlas/.well-known/app-icon.png"

func (s *store) handler(uid string, demo bool, c *cluster) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /atlas", func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, "/atlas/", http.StatusTemporaryRedirect)
	})
	mux.HandleFunc("GET /atlas/api/graph", func(w http.ResponseWriter, r *http.Request) {
		snap := s.current.Load()
		if snap == nil {
			http.Error(w, "inventory unavailable", 503)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(snap)
	})
	mux.HandleFunc("GET /atlas/api/events", s.events)
	if demo || (c != nil && c.metricsNamespace != "") {
		mux.HandleFunc("GET /atlas/api/metrics", s.serveMetrics(demo))
	}
	if !demo && c != nil && c.manualOrigin != "" {
		mux.HandleFunc("POST /atlas/api/runs", c.manualRun(uid))
	}
	for _, name := range []string{"index.html", "style.css", "topology.js", "app.js", "schedules.js", "metrics.js", "mark.svg", "traefik.svg", "tailscale.svg", "postgres.svg", "authentik.svg"} {
		path := "/atlas/" + name
		if name == "index.html" {
			path = "/atlas/{$}"
		}
		mux.HandleFunc("GET "+path, func(w http.ResponseWriter, r *http.Request) { http.ServeFileFS(w, r, assets, "web/"+name) })
	}
	return protect(mux, uid, demo)
}

func protect(mux http.Handler, uid string, demo bool) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "private, no-store")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
		if r.URL.Path == "/healthz" && r.Method == "GET" {
			w.WriteHeader(204)
			return
		}
		// The dashboard can fetch only this embedded file without a session.
		if r.URL.EscapedPath() == atlasIconPath && (r.Method == http.MethodGet || r.Method == http.MethodHead) {
			w.Header().Set("Cache-Control", "no-store")
			w.Header().Set("Content-Security-Policy", "default-src 'none'; sandbox")
			w.Header().Set("Content-Type", "image/png")
			http.ServeFileFS(w, r, assets, "web/platform-icon.png")
			return
		}
		values := r.Header.Values("X-Authentik-Uid")
		if !demo && (!uidFormat.MatchString(uid) || len(values) != 1 || subtle.ConstantTimeCompare([]byte(values[0]), []byte(uid)) != 1) {
			http.Error(w, "administrator access required", 403)
			return
		}
		mux.ServeHTTP(w, r)
	})
}
func main() {
	demo := flag.Bool("demo", false, "serve sample data on loopback only")
	flag.Parse()
	s := new(store)
	addr := ":8080"
	uid := os.Getenv("ATLAS_ADMIN_UID")
	var c *cluster
	if *demo {
		addr = "127.0.0.1:3000"
		s.current.Store(&snapshot{example(), time.Now().UTC()})
	} else {
		if !uidFormat.MatchString(uid) {
			log.Fatal("invalid or missing ATLAS_ADMIN_UID")
		}
		var err error
		c, err = inCluster(os.Getenv("ATLAS_NAMESPACES"))
		if err != nil {
			log.Fatal(err)
		}
		if os.Getenv("ATLAS_MANUAL_RUNS") == "true" {
			if err := c.enableManualRuns(os.Getenv("ATLAS_ORIGIN")); err != nil {
				log.Fatal(err)
			}
		}
		if os.Getenv("ATLAS_METRICS") == "true" {
			if err := c.enableMetrics(os.Getenv("ATLAS_METRICS_NAMESPACE")); err != nil {
				log.Fatal(err)
			}
		}
		go s.refresh(c)
	}
	handler := s.handler(uid, *demo, c)
	server := http.Server{Addr: addr, Handler: handler, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, WriteTimeout: 75 * time.Second, IdleTimeout: 90 * time.Second}
	log.Printf("Atlas listening on %s/atlas/", addr)
	log.Fatal(server.ListenAndServe())
}
