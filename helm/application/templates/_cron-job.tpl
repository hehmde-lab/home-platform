{{- define "application.validateCronJob" -}}
{{- $job := .values.cronJob -}}
{{- $field := printf "components.%s.cronJob" .name -}}
{{- $resource := printf "%s-%s" .root.Release.Name .name -}}
{{- if gt (len $resource) 52 }}{{ fail (printf "CronJob name %s exceeds 52 characters" $resource) }}{{ end -}}
{{- if not (kindIs "map" $job) }}{{ fail (printf "%s must be a map" $field) }}{{ end -}}
{{- range $key := keys $job -}}
{{- if not (has $key (list "allowManualRun" "schedule" "timeZone" "concurrencyPolicy" "startingDeadlineSeconds" "activeDeadlineSeconds" "backoffLimit")) -}}
{{- fail (printf "unknown %s field %s" $field $key) -}}
{{- end -}}
{{- end -}}
{{- if and (hasKey $job "allowManualRun") (not (kindIs "bool" $job.allowManualRun)) -}}
{{- fail (printf "%s.allowManualRun must be boolean" $field) -}}
{{- end -}}
{{- if not (and (kindIs "string" $job.schedule) (regexMatch "^([0-9*/,-]+ +){4}[0-9*/,-]+$" $job.schedule)) -}}
{{- fail (printf "%s.schedule requires five numeric cron fields" $field) -}}
{{- end -}}
{{- if not (and (kindIs "string" $job.timeZone) (regexMatch "^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*$" $job.timeZone) (ne $job.timeZone "Local")) -}}
{{- fail (printf "%s.timeZone requires an explicit IANA time zone" $field) -}}
{{- end -}}
{{- if and (hasKey $job "concurrencyPolicy") (not (has $job.concurrencyPolicy (list "Forbid" "Allow" "Replace"))) -}}
{{- fail (printf "invalid %s.concurrencyPolicy" $field) -}}
{{- end -}}
{{- range $key := list "startingDeadlineSeconds" "activeDeadlineSeconds" "backoffLimit" -}}
{{- if hasKey $job $key -}}
{{- $value := index $job $key -}}
{{- if or (not (regexMatch "^[0-9]{1,10}$" (toJson $value))) (gt (int64 $value) 2147483647) (and (ne $key "backoffLimit") (eq (int64 $value) 0)) -}}
{{- fail (printf "invalid %s.%s" $field $key) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- range $key := list "replicas" "service" "probes" "readinessProbe" "livenessProbe" "startupProbe" -}}
{{- if hasKey $.values $key }}{{ fail (printf "%s cannot specify %s" $field $key) }}{{ end -}}
{{- end -}}
{{- with .component.podLabels -}}
{{- if or (hasKey . "app.kubernetes.io/name") (hasKey . "app.kubernetes.io/instance") (hasKey . "app.kubernetes.io/component") (eq .app "platform-api-errors") -}}
{{- fail "CronJob podLabels cannot override workload selectors" -}}
{{- end -}}
{{- end -}}
{{- range $route := .root.Values.gateway.routes -}}
{{- if and (kindIs "map" $route) (eq $route.component $.name) }}{{ fail (printf "gateway.routes cannot target CronJob %s" $.name) }}{{ end -}}
{{- end -}}
{{- range $route := .root.Values.routes -}}
{{- if and $route.enabled (eq $route.serviceName $resource) (eq ($route.namespace | default $.root.Release.Namespace) $.root.Release.Namespace) -}}
{{- fail (printf "routes cannot target CronJob %s" $.name) -}}
{{- end -}}
{{- end -}}
{{- with .root.Values.tailscaleIngress -}}
{{- if and .enabled (eq .serviceName $resource) }}{{ fail (printf "tailscaleIngress cannot target CronJob %s" $.name) }}{{ end -}}
{{- end -}}
{{- end -}}
