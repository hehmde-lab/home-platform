{{/* Each application owns one top-level segment on the shared origin. */}}
{{- define "application.gatewayBasePath" -}}
{{- $base := .Values.gateway.basePath -}}
{{- if eq $base "" }}{{ $base = printf "/%s" (default .Release.Name .Values.nameOverride) }}{{ end -}}
{{- if not (and (kindIs "string" $base) (le (len $base) 49) (regexMatch "^/[a-z0-9]+(-[a-z0-9]+)*$" $base)) }}{{ fail "gateway.basePath must be / followed by a lowercase slug of at most 48 characters" }}{{ end -}}
{{- if has (trimPrefix "/" $base) (list "api" "application" "atlas" "core" "device" "events" "flows" "if" "media" "oauth" "outpost" "policies" "providers" "recovery" "signed-media" "sources" "static" "user" "platform-shared-gateway") }}{{ fail "reserved gateway path in gateway.basePath" }}{{ end -}}
{{- $base -}}
{{- end -}}

{{/* Resolve protected paths before activation and retain declaration order for launch. */}}
{{- define "application.gatewayPaths" -}}
{{- $routes := .Values.gateway.routes -}}
{{- if or (not (kindIs "slice" $routes)) (empty $routes) }}{{ fail "gateway.routes must be a nonempty list" }}{{ end -}}
{{- $base := include "application.gatewayBasePath" . -}}

{{/* Keep Services internal and reserve labels used by the ingress policies. */}}
{{- range $name := keys .Values.components -}}
{{- if eq (printf "%s-%s" $.Release.Name $name) "platform-api-errors" }}{{ fail "platform-api-errors is reserved for the gateway" }}{{ end -}}
{{- end -}}
{{- range $component := append (values .Values.components) .Values.componentDefaults -}}
{{- with $component.service -}}
{{- if ne (.type | default "ClusterIP") "ClusterIP" }}{{ fail "gateway.routes requires ClusterIP services for all components" }}{{ end -}}
{{- end -}}
{{- with $component.podLabels -}}
{{- if or (hasKey . "app.kubernetes.io/name") (hasKey . "app.kubernetes.io/instance") (hasKey . "app.kubernetes.io/component") (eq .app "platform-api-errors") -}}
{{- fail "podLabels cannot override gateway selectors" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- $seen := dict -}}
{{- $paths := list -}}
{{- range $index, $route := $routes -}}
{{- $field := printf "gateway.routes[%d]" $index -}}
{{- if not (kindIs "map" $route) }}{{ fail (printf "%s must be a map" $field) }}{{ end -}}
{{- range $key := keys $route -}}
{{- if not (has $key (list "path" "component" "type" "targetPath")) }}{{ fail (printf "unknown %s field %s" $field $key) }}{{ end -}}
{{- end -}}
{{- $path := $route.path -}}
{{- if and (eq (len $routes) 1) (not (hasKey $route "path")) }}{{ $path = "/" }}{{ end -}}
{{- $target := ternary $route.targetPath $path (hasKey $route "targetPath") -}}
{{- range $key, $value := dict "path" $path "targetPath" $target -}}
{{- if not (and (kindIs "string" $value) (regexMatch "^/([a-zA-Z0-9_-]+(/[a-zA-Z0-9_-]+)*)?$" $value)) }}{{ fail (printf "%s.%s must be / or slash-separated path segments" $field $key) }}{{ end -}}
{{- end -}}
{{- if or (hasPrefix "/mobile/v1/" (print $path "/")) (hasPrefix "/mobile/v1/" (print $target "/")) }}{{ fail "retired mobile path is reserved" }}{{ end -}}
{{- if hasKey $seen $path }}{{ fail (printf "duplicate gateway.routes path %s" $path) }}{{ end -}}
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
{{- $paths = append $paths (dict "name" $name "path" $path "publicPath" (print $base (trimSuffix "/" $path)) "targetPath" $target "type" $route.type "component" $route.component "port" $component.service.port "targetPort" $component.service.targetPort) -}}
{{- end -}}
{{- $_ := include "application.mobile" . -}}
{{- toYaml $paths -}}
{{- end -}}

{{/* Resolve one protected API and the public client without modifying release values. */}}
{{- define "application.mobile" -}}
{{- $mobile := deepCopy .Values.gateway.mobile -}}
{{- if not (kindIs "bool" $mobile.enabled) }}{{ fail "gateway.mobile.enabled must be a boolean" }}{{ end -}}
{{- if $mobile.enabled -}}
{{- $app := default .Release.Name .Values.nameOverride -}}
{{- if not .Values.gateway.registration.enabled }}{{ fail "mobile requires gateway registration" }}{{ end -}}
{{- if not (hasKey $mobile "clientId") }}{{- $_ := set $mobile "clientId" (print $app "-mobile") -}}{{ end -}}
{{- if not (hasKey $mobile "redirectUri") }}{{- $_ := set $mobile "redirectUri" (print "lab.hehmde.mobile:/oauth2redirect/" $app) -}}{{ end -}}
{{- if ne $mobile.clientId (print $app "-mobile") }}{{ fail "mobile clientId must be <slug>-mobile" }}{{ end -}}
{{- if not (has $mobile.redirectUri (list (print "lab.hehmde.mobile:/oauth2redirect/" $app) (print "lab.hehmde.mobile.debug:/oauth2redirect/" $app))) }}{{ fail "invalid mobile redirectUri" }}{{ end -}}
{{- $api := dict -}}
{{- range $path := .Values.gateway.routes -}}
{{- if and (eq $path.type "api") (or (not (hasKey $mobile "component")) (eq $path.component $mobile.component)) -}}
{{- if $api }}{{ fail "mobile component must expose exactly one API" }}{{ end -}}
{{- $api = $path -}}
{{- end -}}
{{- end -}}
{{- if not $api }}{{ fail "mobile component must expose an API" }}{{ end -}}
{{- $_ := set $mobile "component" $api.component -}}
{{- $uses := dig "config" "uses" (list) (index .Values.components $mobile.component) -}}
{{- if not (has "gateway" $uses) }}{{ fail "mobile component must use gateway configuration" }}{{ end -}}
{{- end -}}
{{- toYaml $mobile -}}
{{- end -}}
