{{- define "home-platform.registrationMounted" -}}
{{- $worker := .worker -}}{{- $suffix := .suffix -}}{{- $mounted := false -}}
{{- range $volume := $worker.spec.template.spec.volumes -}}
{{- $slot := false -}}
{{- if $volume.projected }}{{ range $source := $volume.projected.sources }}
{{- if and $source.configMap (eq ($source.configMap.name | default "") (printf "platform-application-registration%s" $suffix)) (eq ($source.configMap.optional | default false) true) (eq (toJson ($source.configMap.items | default list)) (printf `[{"key":"application.yaml","path":"application-registered%s.yaml"}]` $suffix)) }}{{ $slot = true }}{{ end -}}
{{- end }}{{ end -}}
{{- if $slot }}{{ range $container := $worker.spec.template.spec.containers }}{{ if eq $container.name "authentik" }}{{ range $mount := $container.volumeMounts }}{{ if and (eq $mount.name $volume.name) (eq $mount.mountPath "/blueprints/custom") (not $mount.subPath) }}{{ $mounted = true }}{{ end }}{{ end }}{{ end }}{{ end }}{{ end -}}
{{- end -}}
{{- if $mounted }}true{{ else }}false{{ end -}}
{{- end -}}

{{- define "home-platform.registrationCapacity" -}}
{{- $id := .Values.identity.authentik -}}
{{- if $id.registrationGuardUpgrade -}}1
{{- else -}}
{{- if not (regexMatch "^[1-9][0-9]{0,2}$" (toString $id.registrationCapacity)) }}{{ fail "registrationCapacity must be a positive integer up to 999" }}{{ end -}}
{{- $id.registrationCapacity -}}
{{- end -}}
{{- end -}}
