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
{{- if .Values.gateway.mobile.enabled }}
{{- $mobile := include "application.mobile" . | fromYaml }}
  - model: authentik_providers_oauth2.scopemapping
    id: mobile-scope
    identifiers: { name: {{ printf "platform-%s-mobile" $app | quote }} }
    attrs:
      scope_name: {{ printf "%s.mobile" $app | quote }}
      expression: |
        from authentik.core.models import Application
        from authentik.providers.oauth2.models import OAuth2Provider, ScopeMapping
        groups = [g.name for g in user.groups.all()]
        slugs = [g[:-6] for g in groups if g.endswith("-users")]
        registered = Application.objects.filter(slug__in=slugs, provider__isnull=True).values_list("slug", flat=True)
        candidates = [slug + "-mobile" for slug in registered]
        clients = dict(OAuth2Provider.objects.filter(client_type="public", client_id__in=candidates).values_list("pk", "client_id"))
        scopes = set(ScopeMapping.objects.filter(provider__pk__in=clients).values_list("provider__pk", "scope_name"))
        apps = Application.objects.filter(slug__in=candidates, provider_id__in=clients, meta_launch_url="blank://blank")
        return {
            "platform_client": provider.client_id,
            "platform_uid": user.uid,
            "platform_apps": [a.slug[:-7] for a in apps if clients[a.provider_id] == a.slug and (a.provider_id, a.slug[:-7] + ".mobile") in scopes] if user.is_active else [],
            "platform_active": user.is_active,
            "platform_email": user.email,
            "platform_name": user.name,
            "platform_groups": [g for g in groups if g in ("{{ $app }}-users", "{{ $app }}-admins")],
        }
  - model: authentik_providers_oauth2.oauth2provider
    id: mobile-provider
    identifiers: { name: {{ $mobile.clientId | quote }} }
    attrs:
      client_type: public
      client_id: {{ $mobile.clientId | quote }}
      grant_types: [authorization_code, refresh_token]
      issuer_mode: per_provider
      sub_mode: hashed_user_id
      jwt_federation_sources: []
      jwt_federation_providers: []
      redirect_uris: [{ matching_mode: strict, redirect_uri_type: authorization, url: {{ $mobile.redirectUri | quote }} }]
      authorization_flow: !Find [authentik_flows.flow, [slug, default-provider-authorization-explicit-consent]]
      invalidation_flow: !Find [authentik_flows.flow, [slug, default-provider-invalidation-flow]]
      signing_key: !Find [authentik_crypto.certificatekeypair, [name, authentik Self-signed Certificate]]
      include_claims_in_id_token: true
      access_token_validity: minutes=5
      refresh_token_validity: days=180
      refresh_token_threshold: seconds=0
      property_mappings:
        - !Find [authentik_providers_oauth2.scopemapping, [managed, goauthentik.io/providers/oauth2/scope-openid]]
        - !Find [authentik_providers_oauth2.scopemapping, [managed, goauthentik.io/providers/oauth2/scope-offline_access]]
        - !KeyOf mobile-scope
  - model: authentik_core.application
    id: mobile-app
    identifiers: { slug: {{ $mobile.clientId | quote }} }
    attrs:
      name: {{ printf "%s Android" ($app | title) | quote }}
      provider: !KeyOf mobile-provider
      meta_launch_url: blank://blank
      policy_engine_mode: all
  - model: authentik_policies_expression.expressionpolicy
    id: mobile-pkce
    identifiers: { name: {{ printf "platform-%s-mobile-pkce" $app | quote }} }
    attrs:
      expression: |-
        challenge = request.context.get("oauth_code_challenge")
        return request.context.get("oauth_code_challenge_method") == "S256" and isinstance(challenge, str) and len(challenge.strip()) == 43
  - model: authentik_policies.policybinding
    identifiers: { target: !KeyOf mobile-app, order: 0 }
    attrs:
      group: !KeyOf {{ printf "%s-users" $app | quote }}
      enabled: true
      negate: false
      failure_result: false
  - model: authentik_policies.policybinding
    identifiers: { target: !KeyOf mobile-app, order: 1 }
    attrs:
      policy: !KeyOf mobile-pkce
      enabled: true
      negate: false
      failure_result: false
{{- else }}
  # Authentik retains imported objects. Neutralize any previous grant mapping
  # without deleting the OAuth client, users, groups or grants.
  - model: authentik_providers_oauth2.scopemapping
    identifiers: { name: {{ printf "platform-%s-mobile" $app | quote }} }
    attrs:
      scope_name: {{ printf "%s.disabled" $app | quote }}
      expression: "return {}"
{{- end }}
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
{{- if and $.Values.gateway.mobile.enabled (contains (printf "slug: %q" (print $app "-mobile")) $blueprint) }}{{ fail "mobile application slug is owned by another release" }}{{ end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{/* Also catch active routes left behind after interrupted changes. */}}
{{- $host := trimPrefix "https://" (include "application.gatewayOrigin" .) -}}
{{- range $ingress := (lookup "networking.k8s.io/v1" "Ingress" "" "").items -}}
{{- $owner := $ingress.metadata.annotations | default dict -}}
{{- if and (eq $ingress.metadata.namespace $.Release.Namespace) (eq (index $owner "meta.helm.sh/release-name") $.Release.Name) (eq (index $owner "meta.helm.sh/release-namespace") $.Release.Namespace) -}}
{{- if and $.Values.gateway.routesEnabled (ne $ingress.metadata.name "platform-app-icon") }}{{ fail "close legacy ingresses through registration before activation" }}{{ end -}}
{{- continue -}}
{{- end -}}
{{- $class := $ingress.spec.ingressClassName | default (index $owner "kubernetes.io/ingress.class") | default "traefik" -}}
{{- if ne $class "traefik" }}{{ continue }}{{ end -}}
{{- if and (eq $ingress.metadata.namespace "platform") (eq $ingress.metadata.name "platform-authentik-portal") -}}
{{- $service := dict "name" "platform-authentik" "port" (dict "number" 9000) -}}
{{- $portal := dict "path" "/" "pathType" "Prefix" "backend" (dict "service" $service) -}}
{{- $rules := list (dict "host" $host "http" (dict "paths" (list $portal))) -}}
{{- if or (ne (index $owner "meta.helm.sh/release-name") "home-platform") (ne (index $owner "meta.helm.sh/release-namespace") "platform") (ne (toJson $ingress.spec.rules) (toJson $rules)) (index $owner "traefik.ingress.kubernetes.io/router.priority") $ingress.spec.defaultBackend }}{{ fail "unverified shared portal ingress" }}{{ end -}}
{{- continue -}}
{{- end -}}
{{- if $ingress.spec.defaultBackend }}{{ fail "gateway.basePath conflicts with an existing ingress default backend" }}{{ end -}}
{{- range $rule := $ingress.spec.rules -}}
{{- $domain := default $host $rule.host -}}
{{- if or (eq $domain $host) (and (hasPrefix "*." $domain) (hasSuffix (trimPrefix "*" $domain) $host)) -}}
{{- range $path := $rule.http.paths -}}
{{- $prefix := default "/" $path.path -}}
{{- $ancestor := and (ne $path.pathType "Exact") (hasPrefix $prefix $base) -}}
{{- if or $ancestor (hasPrefix (print $base "/") (print $prefix "/")) (index $owner "traefik.ingress.kubernetes.io/router.pathmatcher") }}{{ fail "gateway.basePath conflicts with an existing ingress" }}{{ end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{/* Ignore only our declared routes or rules demonstrably scoped to another
     top-level path. An arbitrary Traefik expression cannot prove isolation. */}}
{{- $ours := dict "platform-deny-unmatched" true -}}
{{- range $route := include "application.gatewayPaths" . | fromYamlArray -}}
{{- $_ := set $ours $route.name true -}}
{{- end -}}
{{- range $router := (lookup "traefik.io/v1alpha1" "IngressRoute" "" "").items -}}
{{- $owner := $router.metadata.annotations | default dict -}}
{{- if and (eq $router.metadata.namespace $.Release.Namespace) (eq (index $owner "meta.helm.sh/release-name") $.Release.Name) (eq (index $owner "meta.helm.sh/release-namespace") $.Release.Namespace) -}}
{{- if and $.Values.gateway.routesEnabled (not (hasKey $ours $router.metadata.name)) }}{{ fail "close previous application routes through registration before activation" }}{{ end -}}
{{- continue -}}
{{- end -}}
{{- range $rule := $router.spec.routes -}}
{{- if regexMatch "^Host\\(`[a-z0-9.-]+`\\) && [^|]+$" $rule.match -}}
{{- if not (hasPrefix (printf "Host(`%s`)" $host) $rule.match) }}{{ continue }}{{ end -}}
{{- end -}}
{{- $path := trimPrefix "Path(`" (regexFind "Path\\(`/[a-z0-9-]+(/[a-zA-Z0-9_-]+)*" $rule.match) -}}
{{- $start := printf "Host(`%s`) && (Path(`%s`) || PathPrefix(`%s/`))" $host $path $path -}}
{{- $tail := trimPrefix $start $rule.match -}}
{{- if or (not (hasPrefix $start $rule.match)) (hasPrefix (print $base "/") (print $path "/")) (contains "||" $tail) }}{{ fail "gateway.basePath conflicts with an existing IngressRoute" }}{{ end -}}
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
