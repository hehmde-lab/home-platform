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
{{- $expected := "request.namespace == 'platform' && ((request.operation == 'CREATE' && has(object.metadata.name) && object.metadata.name == 'platform-application-registration') || (request.operation != 'CREATE' && request.name == 'platform-application-registration'))" -}}
{{- if or (ne (len $conditions) 1) (ne (regexReplaceAll `\s+` ((index $conditions 0).expression | default "") " ") $expected) -}}{{ fail "platform registration guard has unexpected scope" }}{{- end -}}
{{- $rules := $guard.spec.matchConstraints.resourceRules | default list -}}
{{- if ne (len $rules) 1 -}}{{ fail "platform registration guard has unexpected rules" }}{{- end -}}
{{- $rule := index $rules 0 -}}
{{- if or (ne (toJson ($rule.apiGroups | default list)) `[""]`) (ne (toJson ($rule.apiVersions | default list)) `["v1"]`) (ne (toJson ($rule.resources | default list)) `["configmaps"]`) (ne (toJson ($rule.operations | default list)) `["CREATE","UPDATE","DELETE"]`) (ne ($rule.scope | default "*") "*") $rule.resourceNames -}}{{ fail "platform registration guard has unexpected rules" }}{{- end -}}
{{- $worker := lookup "apps/v1" "Deployment" "platform" "platform-authentik-worker" -}}
{{- if not $worker -}}{{ fail "application registration requires the platform Authentik worker" }}{{- end -}}
{{- if or (lt (int ($worker.status.availableReplicas | default 0)) 1) (ne (int ($worker.status.updatedReplicas | default 0)) (int ($worker.spec.replicas | default 1))) (ne (int ($worker.status.observedGeneration | default 0)) (int ($worker.metadata.generation | default 1))) -}}{{ fail "application registration requires a fully updated Authentik worker" }}{{- end -}}
{{- if ne (include "application.registrationMounted" $worker) "true" -}}{{ fail "application registration requires the protected slot mounted in the Authentik worker" }}{{- end -}}
{{- end -}}

{{- define "application.gatewayBlueprint" -}}
{{- $app := default .Release.Name .Values.nameOverride -}}
{{- $origin := include "application.gatewayOrigin" . -}}
version: 1
metadata:
  name: {{ printf "%s access" ($app | title) | quote }}
entries:
  - model: authentik_core.group
    identifiers: { name: {{ printf "%s-users" $app | quote }} }
    id: {{ printf "%s-users" $app | quote }}
  - model: authentik_core.group
    identifiers: { name: {{ printf "%s-admins" $app | quote }} }
  - model: authentik_providers_proxy.proxyprovider
    id: {{ printf "%s-provider" $app | quote }}
    identifiers: { name: {{ printf "%s-forward-auth" $app | quote }} }
    attrs:
      mode: forward_single
      external_host: {{ $origin | quote }}
      authorization_flow: !Find [authentik_flows.flow, [slug, default-provider-authorization-implicit-consent]]
      invalidation_flow: !Find [authentik_flows.flow, [slug, default-provider-invalidation-flow]]
  - model: authentik_core.application
    id: {{ printf "%s-app" $app | quote }}
    identifiers: { slug: {{ $app | quote }} }
    attrs:
      name: {{ $app | title | quote }}
      provider: !KeyOf {{ printf "%s-provider" $app | quote }}
  - model: authentik_policies.policybinding
    identifiers:
      target: !KeyOf {{ printf "%s-app" $app | quote }}
      order: 0
    attrs:
      group: !KeyOf {{ printf "%s-users" $app | quote }}
{{- end -}}

{{- define "application.registrationMounted" -}}
{{- $worker := . -}}{{- $mounted := false -}}
{{- range $volume := $worker.spec.template.spec.volumes -}}
{{- $slot := false -}}
{{- if $volume.projected }}{{ range $source := $volume.projected.sources }}
{{- if and $source.configMap (eq ($source.configMap.name | default "") "platform-application-registration") (eq ($source.configMap.optional | default false) true) (eq (toJson ($source.configMap.items | default list)) `[{"key":"application.yaml","path":"application-registered.yaml"}]`) }}{{ $slot = true }}{{ end -}}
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
