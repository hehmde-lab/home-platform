{{/* Deployments and scheduled Jobs share the same Pod identity, image and access. */}}
{{- define "application.componentPod" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- $app := .app -}}
{{- $component := .component -}}
{{- $cron := .cron -}}
{{- $probes := dict -}}
{{- if and (not $cron) $component.probes -}}
{{- $probes = required (printf "unknown probe profile %v" $component.probes) (index $root.Values.probeProfiles $component.probes) -}}
{{- end -}}
metadata:
  {{- $annotations := deepCopy ($component.podAnnotations | default dict) }}
  {{- if .configDigest }}{{ $_ := set $annotations "home-platform.hehmde.dev/config-sha256" .configDigest }}{{ end }}
  {{- with $annotations }}
  annotations: {{- toYaml . | nindent 4 }}
  {{- end }}
  labels:
    app.kubernetes.io/name: {{ $app | quote }}
    app.kubernetes.io/instance: {{ $root.Release.Name | quote }}
    app.kubernetes.io/component: {{ $name | quote }}
    {{- with $component.podLabels }}
    {{- toYaml . | nindent 4 }}
    {{- end }}
spec:
  {{- if $cron }}
  restartPolicy: Never
  {{- end }}
  automountServiceAccountToken: false
  {{- $pullSecrets := include "application.imagePullSecrets" (dict "root" $root "value" $root.Values.imagePullSecrets) | fromYamlArray }}
  {{- with $pullSecrets }}
  imagePullSecrets: {{- toYaml . | nindent 4 }}
  {{- end }}
  containers:
    - name: {{ $name | quote }}
      {{- $security := mustMergeOverwrite (deepCopy $root.Values.containerSecurityContext) ($component.securityContext | default dict) }}
      {{- if and $security.runAsNonRoot (eq (toString $security.runAsUser) "0") }}
      {{- fail (printf "%s: runAsUser 0 conflicts with runAsNonRoot" $name) }}
      {{- end }}
      securityContext: {{- toYaml $security | nindent 8 }}
      {{- $repository := $component.image.repository }}
      {{- if and (not $repository) $root.Values.imageRepositoryRoot }}
      {{- if not (regexMatch `^[a-z0-9][a-z0-9.-]*(/[a-z0-9]+([._-][a-z0-9]+)*)*$` $root.Values.imageRepositoryRoot) }}{{ fail "imageRepositoryRoot must be a registry and optional lowercase namespace without a scheme" }}{{ end }}
      {{- if not (regexMatch `^[a-z0-9]+(-[a-z0-9]+)*$` $app) }}{{ fail "invalid application name for derived image repository" }}{{ end }}
      {{- $repository = printf "%s/%s/%s" $root.Values.imageRepositoryRoot $app $name }}
      {{- end }}
      {{- $repository = required "image.repository or imageRepositoryRoot is required" $repository }}
      {{- if $component.image.digest }}
      {{- if not (regexMatch "^sha256:[a-f0-9]{64}$" $component.image.digest) }}{{ fail (printf "invalid image digest for %s" $name) }}{{ end }}
      image: {{ printf "%s@%s" $repository $component.image.digest | quote }}
      {{- else }}
      image: {{ printf "%s:%s" $repository (required "image.tag is required when digest is absent" $component.image.tag) | quote }}
      {{- end }}
      imagePullPolicy: {{ $component.image.pullPolicy | default "IfNotPresent" }}
      {{- if not $cron }}
      ports:
        - name: http
          containerPort: {{ $component.service.targetPort }}
      {{- end }}
      {{- with $component.envFrom }}
      {{- $envFrom := deepCopy . }}
      {{- range $item := $envFrom }}
      {{- if and (hasKey $item "configMapRef") (not (hasKey $item.configMapRef "name")) }}
      {{- if not $root.Values.applicationConfig.enabled }}{{ fail "unnamed configMapRef requires applicationConfig.enabled" }}{{ end }}
      {{- $_ := set $item.configMapRef "name" (default (printf "%s-platform-contract" $app) $root.Values.applicationConfig.name) }}
      {{- end }}
      {{- end }}
      envFrom: {{- toYaml $envFrom | nindent 8 }}
      {{- end }}
      {{- with include "application.environment" (dict "root" $root "name" $name "component" $component "infra" .infra) }}
      env: {{- . | nindent 8 }}
      {{- end }}
      {{- if not $cron }}
      {{- with ($component.readinessProbe | default $probes.readinessProbe) }}
      readinessProbe: {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- with ($component.livenessProbe | default $probes.livenessProbe) }}
      livenessProbe: {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- end }}
      {{- with $component.resources }}
      resources: {{- toYaml . | nindent 8 }}
      {{- end }}
  {{- with $component.nodeSelector }}
  nodeSelector: {{- toYaml . | nindent 4 }}
  {{- end }}
  {{- with $component.affinity }}
  affinity: {{- toYaml . | nindent 4 }}
  {{- end }}
  {{- with $component.tolerations }}
  tolerations: {{- toYaml . | nindent 4 }}
  {{- end }}
{{- end }}
