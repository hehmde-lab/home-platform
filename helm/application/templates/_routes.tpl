{{/* Resolve protected paths before activation and retain declaration order for launch. */}}
{{- define "application.gatewayPaths" -}}
{{- $routes := .Values.gateway.routes -}}
{{- range $key := keys $routes -}}
{{- if not (has $key (list "enabled" "paths")) }}{{ fail (printf "gateway.routes.paths cannot be combined with gateway.routes.%s" $key) }}{{ end -}}
{{- end -}}
{{- if hasKey .Values.gateway "media" }}{{ fail "gateway.routes.paths uses config.uses instead of gateway.media" }}{{ end -}}
{{- if or (not (kindIs "slice" $routes.paths)) (empty $routes.paths) }}{{ fail "gateway.routes.paths must be a nonempty list" }}{{ end -}}

{{/* Keep Services internal and reserve labels used by the ingress policies. */}}
{{- range $name := keys .Values.components -}}
{{- if eq (printf "%s-%s" $.Release.Name $name) "platform-api-errors" }}{{ fail "platform-api-errors is reserved for the gateway" }}{{ end -}}
{{- end -}}
{{- range $component := append (values .Values.components) .Values.componentDefaults -}}
{{- with $component.service -}}
{{- if ne (.type | default "ClusterIP") "ClusterIP" }}{{ fail "gateway.routes.paths requires ClusterIP services for all components" }}{{ end -}}
{{- end -}}
{{- with $component.podLabels -}}
{{- if or (hasKey . "app.kubernetes.io/name") (hasKey . "app.kubernetes.io/instance") (hasKey . "app.kubernetes.io/component") (eq .app "platform-api-errors") -}}
{{- fail "podLabels cannot override gateway selectors" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- $seen := dict -}}
{{- $paths := list -}}
{{- range $index, $route := $routes.paths -}}
{{- $field := printf "gateway.routes.paths[%d]" $index -}}
{{- if not (kindIs "map" $route) }}{{ fail (printf "%s must be a map" $field) }}{{ end -}}
{{- range $key := keys $route -}}
{{- if not (has $key (list "path" "component" "type")) }}{{ fail (printf "unknown %s field %s" $field $key) }}{{ end -}}
{{- end -}}
{{- $path := $route.path -}}
{{- if not (and (kindIs "string" $path) (regexMatch "^/([a-zA-Z0-9_-]+(/[a-zA-Z0-9_-]+)*)?$" $path)) }}{{ fail (printf "%s.path must be / or slash-separated path segments" $field) }}{{ end -}}
{{- if hasKey $seen $path }}{{ fail (printf "duplicate gateway.routes.paths path %s" $path) }}{{ end -}}
{{- $_ := set $seen $path true -}}
{{- if not (has $route.type (list "ui" "api")) }}{{ fail (printf "%s.type must be ui or api" $field) }}{{ end -}}
{{- if not (and (kindIs "string" $route.component) (hasKey $.Values.components $route.component)) }}{{ fail (printf "%s.component must name an existing component" $field) }}{{ end -}}
{{- $component := mustMergeOverwrite (deepCopy $.Values.componentDefaults) (deepCopy (index $.Values.components $route.component)) -}}
{{- range $key := list "port" "targetPort" -}}
{{- $port := index $component.service $key -}}
{{- if or (not (regexMatch "^[1-9][0-9]{0,4}$" (toString $port))) (gt (int $port) 65535) }}{{ fail (printf "components.%s.service.%s must be a port from 1 to 65535" $route.component $key) }}{{ end -}}
{{- end -}}
{{- $name := printf "application-path-%s" (sha256sum $path | trunc 24) -}}
{{- if and (eq $path "/") (eq $route.type "ui") }}{{ $name = "application-ui" }}{{ end -}}
{{- if and (eq $path "/api") (eq $route.type "api") }}{{ $name = "application-api" }}{{ end -}}
{{- $paths = append $paths (dict "name" $name "path" $path "type" $route.type "component" $route.component "port" $component.service.port "targetPort" $component.service.targetPort) -}}
{{- end -}}
{{- toYaml $paths -}}
{{- end -}}

{{/* Compatibility with the original ui/api and apiOnly declarations. */}}
{{- define "application.gatewayApi" -}}
{{- $api := required "gateway.routes.api is required" .Values.gateway.routes.api }}
{{- $apiName := required "gateway.routes.api.component is required" $api.component }}
{{- if not (hasKey .Values.components $apiName) }}{{ fail "gateway API component must exist" }}{{ end }}
{{- $apiComp := mustMergeOverwrite (deepCopy .Values.componentDefaults) (deepCopy (index .Values.components $apiName)) }}
{{- $apiPort := required "API service port required" $apiComp.service.port }}
{{- $targetPort := required "API target port required" $apiComp.service.targetPort }}
{{- dict "component" $apiName "port" $apiPort "targetPort" $targetPort | toYaml }}
{{- end }}

{{- define "application.legacyGatewayPaths" -}}
{{- $routes := .Values.gateway.routes }}
{{- $api := include "application.gatewayApi" . | fromYaml }}
{{- $ingresses := list (dict "name" "application-api" "type" "api" "path" "/api" "component" $api.component "port" $api.port) }}
{{- if not $routes.apiOnly }}
{{- $ui := required "gateway.routes.ui is required" $routes.ui }}
{{- $uiName := required "gateway.routes.ui.component is required" $ui.component }}
{{- if or (eq $uiName $api.component) (not (hasKey .Values.components $uiName)) }}{{ fail "gateway routes require distinct existing components" }}{{ end }}
{{- $uiComp := mustMergeOverwrite (deepCopy .Values.componentDefaults) (deepCopy (index .Values.components $uiName)) }}
{{- $uiPort := required "UI service port required" $uiComp.service.port }}
{{- if ne (int $api.targetPort) (int (required "UI target port required" $uiComp.service.targetPort)) }}{{ fail "gateway component target ports must match" }}{{ end }}
{{- $ingresses = prepend $ingresses (dict "name" "application-ui" "type" "ui" "path" "/" "component" $uiName "port" $uiPort) }}
{{- $clients := include "application.clients" . | fromYaml }}
{{- $signedMedia := and (has $api.component $clients.media) (has $api.component $clients.gateway) }}
{{- if or .Values.gateway.media (not $signedMedia) }}
{{- $media := required "API config.uses requires gateway and media, or legacy gateway.media is required" .Values.gateway.media }}
{{- $prefixKey := required "gateway.media.prefixKey is required" $media.prefixKey }}
{{- $endpointKey := required "gateway.media.endpointKey is required" $media.endpointKey }}
{{- $config := .Values.applicationConfig.data | default dict }}
{{- if or (not .Values.applicationConfig.enabled) (eq $prefixKey $endpointKey) (eq $prefixKey .Values.gateway.originConfigKey) }}{{ fail "signed media requires a separate applicationConfig prefix key" }}{{ end }}
{{- $endpoint := required "media endpoint config is required" (index $config $endpointKey) }}
{{- $expectedEndpoint := include "application.siloEndpoint" . }}
{{- if ne $endpoint $expectedEndpoint }}{{ fail "media endpoint must match the shared Silo service" }}{{ end }}
{{- end }}
{{- end }}
{{- toYaml $ingresses }}
{{- end }}
