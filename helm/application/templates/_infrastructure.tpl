{{/* Only individual components may opt into platform configuration and access. */}}
{{- define "application.clients" -}}
{{- if hasKey .Values.componentDefaults "config" }}{{ fail "config must be declared per component" }}{{ end -}}
{{- $clients := dict "database" (list) "media" (list) "gateway" (list) "bootstrap" (list) -}}
{{- range $name, $component := .Values.components -}}
{{- if hasKey $component "config" -}}
{{- if not (kindIs "map" $component.config) }}{{ fail (printf "components.%s.config must be a map" $name) }}{{ end -}}
{{- range $key := keys $component.config -}}
{{- if not (has $key (list "uses" "env")) }}{{ fail (printf "unknown components.%s.config key %s" $name $key) }}{{ end -}}
{{- end -}}
{{- if and (hasKey $component.config "uses") (not (kindIs "slice" $component.config.uses)) }}{{ fail "config.uses must be a list" }}{{ end -}}
{{- range $service := $component.config.uses -}}
{{- if not (and (kindIs "string" $service) (hasKey $clients $service)) }}{{ fail (printf "unknown config.uses entry %v" $service) }}{{ end -}}
{{- $names := index $clients $service -}}
{{- if has $name $names }}{{ fail (printf "duplicate config.uses entry %s" $service) }}{{ end -}}
{{- $_ := set $clients $service (append $names $name) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- toYaml $clients -}}
{{- end -}}

{{- define "application.infrastructure" -}}
{{- $g := deepCopy .Values.infrastructure -}}
{{- $clients := include "application.clients" . | fromYaml -}}
{{- range $kind := list "database" "media" -}}
{{- $service := index $g $kind -}}
{{- with index $clients $kind -}}
{{- if not (and (kindIs "bool" $service.enabled) $service.enabled) }}{{ fail (printf "config.uses requires infrastructure.%s.enabled to be true" $kind) }}{{ end -}}
{{- if or (hasKey $service "clientPodSelectors") (hasKey $service "clientComponents") }}{{ fail (printf "config.uses defines %s clients, omit clientComponents and clientPodSelectors" $kind) }}{{ end -}}
{{- $_ := set $service "clientComponents" . -}}
{{- end -}}
{{- end -}}
{{- if $g.useNameConventions -}}
{{- $app := default .Release.Name .Values.nameOverride -}}
{{- $_ := set $g "name" (default $app $g.name) -}}
{{- $_ := set $g "namespace" (default .Release.Namespace $g.namespace) -}}
{{- $_ := set $g "credentialsSecretName" (default (printf "%s-platform-secret" $app) $g.credentialsSecretName) -}}
{{- $_ := set $g "provisionerServiceAccountName" (default (printf "%s-provisioner" $app) $g.provisionerServiceAccountName) -}}
{{- if and $g.database.enabled (not (hasKey $g.database "name")) -}}
{{- $_ := set $g.database "name" (replace "-" "_" $app) -}}
{{- end -}}
{{- if $g.media.enabled -}}
{{- $_ := set $g.media "bucket" (default (printf "%s-media" $app) $g.media.bucket) -}}
{{- $_ := set $g.media "policyName" (default $g.media.bucket $g.media.policyName) -}}
{{- end -}}
{{- end -}}
{{- toYaml $g -}}
{{- end -}}
