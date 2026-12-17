{{- define "application.gatewayOrigin" -}}
{{- $gateway := .Values.gateway -}}
{{- $origin := $gateway.origin -}}
{{- if not $origin -}}
{{- $key := required "gateway.origin or gateway.originConfigKey is required" $gateway.originConfigKey -}}
{{- $data := .Values.applicationConfig.data | default dict -}}
{{- $origin = required "gateway origin config key is missing" (index $data $key) -}}
{{- end -}}
{{- if not (regexMatch `^https://[a-z0-9]+([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]+([a-z0-9-]*[a-z0-9])?)*$` $origin) -}}{{ fail "gateway origin must be an HTTPS DNS origin without port or path" }}{{- end -}}
{{- $origin -}}
{{- end -}}

{{- define "application.requireRegistrationPlatform" -}}
{{- $guard := lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicy" "" "platform-protect-application-registration" -}}
{{- $binding := lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicyBinding" "" "platform-protect-application-registration" -}}
{{- if or (not $guard) (not $binding) -}}{{ fail "application registration requires an installed platform registration guard" }}{{- end -}}
{{- if or (ne ($guard.spec.failurePolicy | default "") "Fail") (ne ($binding.spec.policyName | default "") "platform-protect-application-registration") (ne (toJson ($binding.spec.validationActions | default list)) `["Deny"]`) $binding.spec.matchResources $binding.spec.paramRef $guard.spec.paramKind -}}{{ fail "platform registration guard must fail closed" }}{{- end -}}
{{- $constraints := $guard.spec.matchConstraints -}}{{- $ns := $constraints.namespaceSelector | default dict -}}{{- $obj := $constraints.objectSelector | default dict -}}
{{- if or (ne ($constraints.matchPolicy | default "Equivalent") "Equivalent") $constraints.excludeResourceRules $ns.matchLabels $ns.matchExpressions $obj.matchLabels $obj.matchExpressions -}}{{ fail "platform registration guard has narrowed scope" }}{{- end -}}
{{- $validations := $guard.spec.validations | default list -}}
{{- if or (ne (len $validations) 1) (ne ((index $validations 0).expression | default "") "request.userInfo.groups.exists(g, g == 'system:masters')") -}}{{ fail "platform registration guard must permit only administrators" }}{{- end -}}
{{- $conditions := $guard.spec.matchConditions | default list -}}
{{- $expected := "request.namespace == 'platform' && ((request.operation == 'CREATE' && has(object.metadata.name) && object.metadata.name.matches('^platform-application-registration(-[0-9]+)?$')) || (request.operation != 'CREATE' && request.name.matches('^platform-application-registration(-[0-9]+)?$')))" -}}
{{- if or (ne (len $conditions) 1) (ne (regexReplaceAll `\s+` ((index $conditions 0).expression | default "") " ") $expected) -}}{{ fail "platform registration guard has unexpected scope" }}{{- end -}}
{{- $rules := $guard.spec.matchConstraints.resourceRules | default list -}}
{{- if ne (len $rules) 1 -}}{{ fail "platform registration guard has unexpected rules" }}{{- end -}}
{{- $rule := index $rules 0 -}}
{{- if or (ne (toJson ($rule.apiGroups | default list)) `[""]`) (ne (toJson ($rule.apiVersions | default list)) `["v1"]`) (ne (toJson ($rule.resources | default list)) `["configmaps"]`) (ne (toJson ($rule.operations | default list)) `["CREATE","UPDATE","DELETE"]`) (ne ($rule.scope | default "*") "*") $rule.resourceNames -}}{{ fail "platform registration guard has unexpected rules" }}{{- end -}}
{{- $worker := lookup "apps/v1" "Deployment" "platform" "platform-authentik-worker" -}}
{{- if not $worker -}}{{ fail "application registration requires the platform Authentik worker" }}{{- end -}}
{{- if or (lt (int ($worker.status.availableReplicas | default 0)) 1) (ne (int ($worker.status.updatedReplicas | default 0)) (int ($worker.spec.replicas | default 1))) (ne (int ($worker.status.observedGeneration | default 0)) (int ($worker.metadata.generation | default 1))) -}}{{ fail "application registration requires a fully updated Authentik worker" }}{{- end -}}
{{- if ne (index ($worker.metadata.annotations | default dict) "home-platform.hehmde.dev/shared-origin" | default "") (include "application.gatewayOrigin" .) }}{{ fail "registration requires the worker shared sign-in origin" }}{{ end -}}
{{- if ne (include "application.registrationMounted" (dict "worker" $worker "suffix" (include "application.registrationSuffix" .))) "true" -}}{{ fail "application registration requires the selected protected slot mounted in the Authentik worker; check registrationCapacity" }}{{- end -}}
{{- end -}}

{{/* Prefer the root path, then the first UI, then the first API. */}}
{{- define "application.gatewayLaunch" -}}
{{- $paths := include "application.gatewayPaths" . | fromYamlArray -}}
{{- $launch := first $paths -}}
{{- range $path := $paths -}}
  {{- if eq $path.path "/" -}}
    {{- $launch = $path -}}
    {{- break -}}
  {{- else if and (eq $launch.type "api") (eq $path.type "ui") -}}
    {{- $launch = $path -}}
  {{- end -}}
{{- end -}}
{{- $launch | toJson -}}
{{- end -}}

{{- define "application.gatewayBlueprint" -}}
{{- $launch := include "application.gatewayLaunch" . | fromJson -}}
{{- $app := default .Release.Name .Values.nameOverride -}}
{{- $origin := include "application.gatewayOrigin" . -}}
{{- $destination := print $origin $launch.publicPath -}}
{{- if and (eq $launch.type "ui") (eq $launch.path "/") }}{{ $destination = print $destination "/" }}{{ end -}}
version: 1
# routes-sha256: {{ include "application.gatewayPaths" . | sha256sum }}
{{- with .Values.gateway.iconPng }}
# app-icon-sha256: {{ sha256sum . }}
{{- end }}
metadata:
  name: {{ printf "%s access" ($app | title) | quote }}
entries:
  - model: authentik_core.group
    identifiers: { name: {{ printf "%s-users" $app | quote }} }
    id: {{ printf "%s-users" $app | quote }}
  - model: authentik_core.group
    identifiers: { name: {{ printf "%s-admins" $app | quote }} }
  - model: authentik_core.application
    id: {{ printf "%s-app" $app | quote }}
    identifiers: { slug: {{ $app | quote }} }
    attrs:
      name: {{ $app | title | quote }}
      {{- if .Values.gateway.iconPng }}
      icon: {{ print $origin (include "application.iconPath" .) | quote }}
      {{- else if or (kindIs "string" .Values.gateway.iconPng) (eq .Values.gateway.icon "") }}
      meta_icon: ""
      {{- end }}
      {{- if eq $launch.type "api" }}
      # Establish the outpost session before entering a non-redirecting API.
      meta_launch_url: {{ printf "%s/outpost.goauthentik.io/start?rd=%s" $origin ($destination | urlquery) | quote }}
      {{- else }}
      meta_launch_url: {{ $destination | quote }}
      {{- end }}
  - model: authentik_policies.policybinding
    identifiers:
      target: !KeyOf {{ printf "%s-app" $app | quote }}
      order: 0
    attrs:
      group: !KeyOf {{ printf "%s-users" $app | quote }}
{{- end -}}

{{- define "application.registrationMounted" -}}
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

{{- define "application.verifyBlueprintAcknowledgment" -}}
{{- $ack := required "gateway.acknowledgedBlueprintSha256 is required after verified blueprint import" .ack -}}
{{- if not (regexMatch `^[a-f0-9]{64}$` $ack) -}}{{ fail "gateway.acknowledgedBlueprintSha256 must be a SHA-256 digest" }}{{- end -}}
{{- $live := required "application registration slot has no blueprint" .live -}}
{{- if or (ne (sha256sum $live) $ack) (ne (sha256sum .desired) $ack) -}}{{ fail "gateway blueprint has changed since administrator acknowledgment" }}{{- end -}}
{{- end -}}

{{/* Select once per Helm render. Preserve an existing owner's index across holes.
     Helm's normal ownership checks arbitrate concurrent installs of a free name. */}}
{{- define "application.registrationSuffix" -}}
{{- if not (hasKey .Release "registrationSuffix") -}}
{{- $app := default .Release.Name .Values.nameOverride -}}
{{- $base := include "application.gatewayBasePath" . -}}
{{- $maps := lookup "v1" "ConfigMap" "platform" "" -}}
{{- $occupied := dict -}}
{{- $owned := false -}}
{{- $suffix := "" -}}
{{- range $cm := $maps.items -}}
{{- if regexMatch "^platform-application-registration(-[1-9][0-9]*)?$" $cm.metadata.name -}}
{{- $key := trimPrefix "platform-application-registration" $cm.metadata.name -}}
{{- $_ := set $occupied $key true -}}
{{- $owner := $cm.metadata.annotations | default dict -}}
{{- if and (eq (index $owner "meta.helm.sh/release-name") $.Release.Name) (eq (index $owner "meta.helm.sh/release-namespace") $.Release.Namespace) -}}
{{- if $owned }}{{ fail "multiple registration slots owned by this release" }}{{ end -}}
{{- $owned = true -}}
{{- $suffix = $key -}}
{{- else -}}
{{- $claimed := required "occupied registration is missing its gateway path" (index $owner "home-platform.hehmde.dev/gateway-path") -}}
{{- if eq $claimed $base }}{{ fail "gateway.basePath is owned by another release" }}{{ end -}}
{{- $blueprint := required "occupied registration is missing its blueprint" (index $cm.data "application.yaml") -}}
{{- if contains (printf "slug: %q" $app) $blueprint }}{{ fail "gateway path and application slug are owned by another release" }}{{ end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{/* Also catch active routes left behind after interrupted changes. */}}
{{- $host := trimPrefix "https://" (include "application.gatewayOrigin" .) -}}
{{- range $ingress := (lookup "networking.k8s.io/v1" "Ingress" "" "").items -}}
{{- $owner := $ingress.metadata.annotations | default dict -}}
{{- if and (eq $ingress.metadata.namespace $.Release.Namespace) (eq (index $owner "meta.helm.sh/release-name") $.Release.Name) (eq (index $owner "meta.helm.sh/release-namespace") $.Release.Namespace) }}{{ continue }}{{ end -}}
{{- range $rule := $ingress.spec.rules -}}
{{- if eq ($rule.host | default $host) $host -}}
{{- range $path := $rule.http.paths -}}
{{- if hasPrefix (print $base "/") (print $path.path "/") }}{{ fail "gateway.basePath conflicts with an existing ingress" }}{{ end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- if not $owned -}}
{{- range $i := until (int (add 1 (len $occupied))) -}}
{{- $suffix = ternary (printf "-%d" $i) "" (gt $i 0) -}}
{{- if not (hasKey $occupied $suffix) }}{{ break }}{{ end -}}
{{- end -}}
{{- end -}}
{{- $_ := set .Release "registrationSuffix" $suffix -}}
{{- end -}}
{{- .Release.registrationSuffix -}}
{{- end -}}

{{- define "application.verifyPortal" -}}
{{- $origin := include "application.gatewayOrigin" . }}
{{- $host := trimPrefix "https://" $origin }}
{{- $portal := lookup "networking.k8s.io/v1" "Ingress" "platform" "platform-authentik-portal" }}
{{- if not $portal }}{{ fail "gateway routes require the shared Authentik portal" }}{{ end }}
{{- $portalRules := $portal.spec.rules | default list }}
{{- if or (ne (len $portalRules) 1) (not (index $portalRules 0).host) (ne ($portal.spec.ingressClassName | default "") "traefik") }}{{ fail "invalid shared Authentik gateway host" }}{{ end }}
{{- $portalHost := (index $portalRules 0).host }}
{{- if or (ne $host $portalHost) (not (hasSuffix ".ts.net" $host)) }}{{ fail "application origin must match the shared portal host" }}{{ end }}
{{- end -}}

{{- define "application.mediaPath" -}}
{{- printf "/signed-media/%s" (default .Release.Name .Values.nameOverride) -}}
{{- end -}}
