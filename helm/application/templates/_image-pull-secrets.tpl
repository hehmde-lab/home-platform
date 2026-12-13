{{- define "application.imagePullSecrets" -}}
{{- $value := .value -}}
{{- if kindIs "invalid" $value -}}
{{- if .root.Values.registryPullSecret.enabled -}}
{{- $name := required "registryPullSecret.name is required when enabled" .root.Values.registryPullSecret.name -}}
{{- if gt (len $name) 253 -}}{{ fail "invalid registryPullSecret.name" }}{{- end -}}
{{- range $label := splitList "." $name -}}
{{- if or (gt (len $label) 63) (not (regexMatch `^[a-z0-9]([-a-z0-9]*[a-z0-9])?$` $label)) -}}{{ fail "invalid registryPullSecret.name" }}{{- end -}}
{{- end -}}
{{- toYaml (list (dict "name" $name)) -}}
{{- else -}}[]{{- end -}}
{{- else -}}
{{- if not (kindIs "slice" $value) -}}{{ fail "imagePullSecrets must be a list or null" }}{{- end -}}
{{- toYaml $value -}}
{{- end -}}
{{- end -}}
