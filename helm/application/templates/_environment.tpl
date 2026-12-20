{{- define "application.siloEndpoint" -}}
{{- printf "http://%s.%s.svc.cluster.local:%v" .Values.silo.name .Values.platform.namespace .Values.silo.service.s3Port -}}
{{- end -}}

{{/* Keep the Kubernetes env list for custom references. Expand platform groups
     directly in the Pod template so a changed setting rolls only its consumers. */}}
{{- define "application.environment" -}}
{{- $root := .root -}}
{{- $infra := .infra -}}
{{- $env := deepCopy (.component.env | default list) -}}
{{- if $infra.useNameConventions -}}
{{- range $item := $env -}}
{{- if and $item.valueFrom $item.valueFrom.secretKeyRef (not (hasKey $item.valueFrom.secretKeyRef "name")) -}}
{{- $_ := set $item.valueFrom.secretKeyRef "name" $infra.credentialsSecretName -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- with .component.config -}}
{{- $uses := .uses | default list -}}
{{- $settings := dict -}}
{{- $secrets := list -}}
{{- if has "database" $uses -}}
{{- $postgres := $root.Values.postgres -}}
{{- $_ := set $settings "POSTGRES_URL" (printf "postgresql://%s.%s.svc.cluster.local:%v/%s" $postgres.name $root.Values.platform.namespace $postgres.service.port $infra.database.name) -}}
{{- $secrets = list "POSTGRES_USERNAME" "POSTGRES_PASSWORD" -}}
{{- end -}}
{{- if has "media" $uses -}}
{{- $_ := set $settings "SILO_ENDPOINT" (include "application.siloEndpoint" $root) -}}
{{- $_ := set $settings "SILO_BUCKET" $infra.media.bucket -}}
{{- $secrets = concat $secrets (list "SILO_ACCESS_KEY" "SILO_SECRET_KEY") -}}
{{- end -}}
{{- if has "gateway" $uses -}}
{{- $origin := include "application.gatewayOrigin" $root -}}
{{- $_ := set $settings "PUBLIC_ORIGIN" $origin -}}
{{- $gateway := $root.Values.gateway -}}
{{- $mobile := include "application.mobile" $root | fromYaml -}}
{{- if and $gateway.routesEnabled $mobile.enabled (eq $.name $mobile.component) -}}
{{- $_ := set $settings "PLATFORM_MOBILE_CLIENT_ID" $mobile.clientId -}}
{{- end -}}
{{- $_ := set $settings "LOGOUT_URL" (printf "%s/outpost.goauthentik.io/sign_out" $origin) -}}
{{- if has "media" $uses -}}
{{- $_ := set $settings "MEDIA_PUBLIC_PATH_PREFIX" (include "application.mediaPath" $root) -}}
{{- $_ := set $settings "MEDIA_PUBLIC_ENDPOINTS" $origin -}}
{{- end -}}
{{- end -}}
{{- if has "bootstrap" $uses -}}
{{- $reference := dict "name" "platform-bootstrap" "key" "administratorSubject" -}}
{{- $env = append $env (dict "name" "BOOTSTRAP_OWNER_SUBJECT" "valueFrom" (dict "configMapKeyRef" $reference)) -}}
{{- end -}}
{{- range $key := $secrets -}}
{{- $reference := dict "name" $infra.credentialsSecretName "key" $key -}}
{{- $env = append $env (dict "name" $key "valueFrom" (dict "secretKeyRef" $reference)) -}}
{{- end -}}
{{- range $key, $value := $settings -}}
{{- $env = append $env (dict "name" $key "value" $value) -}}
{{- end -}}

{{- $seen := dict -}}
{{- range $item := $env -}}
{{- if hasKey $seen $item.name }}{{ fail (printf "duplicate environment variable %s" $item.name) }}{{ end -}}
{{- $_ := set $seen $item.name true -}}
{{- end -}}
{{- $reserved := list "POSTGRES_URL" "POSTGRES_USERNAME" "POSTGRES_PASSWORD" "SILO_ENDPOINT" "SILO_BUCKET" "SILO_ACCESS_KEY" "SILO_SECRET_KEY" "PUBLIC_ORIGIN" "LOGOUT_URL" "MEDIA_PUBLIC_PATH_PREFIX" "MEDIA_PUBLIC_ENDPOINTS" "BOOTSTRAP_OWNER_SUBJECT" "PLATFORM_MOBILE_CLIENT_ID" -}}
{{- if and (hasKey . "env") (not (kindIs "map" .env)) }}{{ fail "config.env must be a map" }}{{ end -}}
{{- range $key, $value := .env -}}
{{- if not (regexMatch "^[A-Za-z_][A-Za-z0-9_]*$" $key) }}{{ fail (printf "invalid config.env name %s" $key) }}{{ end -}}
{{- if hasKey $seen $key }}{{ fail (printf "duplicate environment variable %s" $key) }}{{ end -}}
{{- if has $key $reserved }}{{ fail (printf "config.env.%s is reserved for config.uses" $key) }}{{ end -}}
{{- if or (kindIs "map" $value) (kindIs "slice" $value) (kindIs "invalid" $value) }}{{ fail (printf "config.env.%s must be a scalar" $key) }}{{ end -}}
{{- $env = append $env (dict "name" $key "value" (toString $value)) -}}
{{- end -}}
{{- end -}}
{{- with $env }}{{ toYaml . }}{{ end -}}
{{- end -}}
