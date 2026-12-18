{{- define "home-platform.labels" -}}
app.kubernetes.io/part-of: home-platform
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end }}
{{- define "home-platform.namespace" -}}
{{ .Values.platform.namespace.name }}
{{- end }}

{{/* Keep the dashboard launcher and the protected Ingress on the same lifecycle. */}}
{{- define "home-platform.atlasInstalled" -}}
{{- $atlas := .Values.atlas -}}
{{- if and $atlas.enabled (or $atlas.useManagedImage (ne $atlas.image "")) }}true{{ end -}}
{{- end -}}

{{/* Explicit digest overrides must not inherit the managed image's public icon. */}}
{{- define "home-platform.atlasTracksLatest" -}}
{{- $atlas := .Values.atlas -}}
{{- if and $atlas.useManagedImage (not $atlas.image) (kindIs "string" $atlas.managedImage)
    (eq $atlas.managedImage "ghcr.io/hehmde-lab/home-platform/atlas:latest") }}true{{ end -}}
{{- end -}}

{{- define "home-platform.atlasLaunchURL" -}}
{{- $ts := .Values.authorization.tailscale -}}
{{- if and (include "home-platform.atlasInstalled" .) (ne .Values.atlas.routing "disabled")
    .Values.authorization.enabled $ts.enabled $ts.httpsIngress $ts.isolationManaged $ts.isolationAcknowledged -}}
{{- printf "https://%s/atlas/" .Values.authorization.domain -}}
{{- end -}}
{{- end -}}

{{/* Only called when a workload has no explicit API endpoints.
     The caller supplies its discovery error and renders its own egress rules. */}}
{{- define "home-platform.discoverApiEndpoints" -}}
{{- $service := lookup "v1" "Service" "default" "kubernetes" -}}
{{- $endpoints := lookup "v1" "Endpoints" "default" "kubernetes" -}}
{{- if or (not $service) (not $endpoints) }}{{ fail . }}{{ end -}}
{{- $api := list -}}
{{- range $service.spec.ports -}}
  {{- $api = append $api (dict "address" $service.spec.clusterIP "port" .port) -}}
{{- end -}}
{{- range $subset := $endpoints.subsets -}}
  {{- range $address := $subset.addresses -}}
    {{- range $subset.ports -}}
      {{- $api = append $api (dict "address" $address.ip "port" .port) -}}
    {{- end -}}
  {{- end -}}
{{- end -}}
{{- toJson $api -}}
{{- end -}}
