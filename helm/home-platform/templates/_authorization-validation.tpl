{{- define "authorization.validate" -}}
{{- $_ := required "applicationNamespace is required" .Values.applicationNamespace -}}
{{- $_ := required "frontendService is required" .Values.frontendService -}}
{{- $_ := required "backendService is required" .Values.backendService -}}
{{- $prefix := required "protectedPrefix is required" .Values.protectedPrefix -}}
{{- $api := required "apiPrefix is required" .Values.apiPrefix -}}
{{- if or (not (hasPrefix "/" $prefix)) (eq $prefix "/") (not (hasPrefix (printf "%s/" $prefix) $api)) -}}{{ fail "apiPrefix must be a child of a non-root protectedPrefix" }}{{- end -}}
{{- if not .Values.workloadPodSelector -}}{{ fail "workloadPodSelector is required" }}{{- end -}}
{{- $_ := required "applicationCredentialsSecret is required" .Values.applicationCredentialsSecret -}}
{{- if not .Values.credentialProvisionerUsers -}}{{ fail "credentialProvisionerUsers is required" }}{{- end -}}
{{- range .Values.autheliaRules -}}
{{- if not (has .policy (list "deny" "two_factor")) -}}{{ fail "Authelia rules may only deny or require two_factor" }}{{- end -}}
{{- end -}}
{{- if .Values.signedMedia.enabled -}}
{{- $mediaPath := required "signedMedia.path is required" .Values.signedMedia.path -}}
{{- if or (not (hasPrefix "/" $mediaPath)) (eq $mediaPath "/") (hasPrefix (printf "%s/" $prefix) $mediaPath) (eq $prefix $mediaPath) -}}{{ fail "signedMedia.path must be distinct from the protected application path" }}{{- end -}}
{{- $_ := required "signedMedia.serviceName is required" .Values.signedMedia.serviceName -}}
{{- if not (gt (int .Values.signedMedia.servicePort) 0) -}}{{ fail "signedMedia.servicePort is required" }}{{- end -}}
{{- end -}}
{{- $domain := required "domain is required" .Values.domain -}}
{{- $auth := required "authHost is required" .Values.authHost -}}
{{- if .Values.tailscale.httpsIngress -}}
{{- if not .Values.tailscale.enabled -}}{{ fail "Tailscale HTTPS ingress requires tailscale.enabled" }}{{- end -}}
{{- if not .Values.tailscale.isolationAcknowledged -}}{{ fail "Tailscale HTTPS ingress requires isolated Traefik web entrypoint acknowledgement" }}{{- end -}}
{{- if ne $auth $domain -}}{{ fail "Tailscale HTTPS ingress requires authHost to equal domain" }}{{- end -}}
{{- if not (and (hasPrefix (printf "%s." .Values.tailscale.hostname) $domain) (hasSuffix ".ts.net" $domain)) -}}{{ fail "domain must be the Tailscale gateway hostname under ts.net" }}{{- end -}}
{{- else if not (hasSuffix (printf ".%s" $domain) $auth) -}}
{{- fail "authHost must be a subdomain of domain" -}}
{{- end -}}
{{- if not (regexMatch `^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$` $domain) -}}
{{- fail "domain must be a lowercase DNS hostname" -}}
{{- end -}}
{{- if and (not .Values.tailscale.httpsIngress) (not .Values.tlsSecretName) -}}{{- fail "tlsSecretName is required in both platform and application namespaces" -}}{{- end -}}
{{- end -}}

{{- define "authorization.validatePlatform" -}}
{{- if not .Values.identity.authentik.enabled -}}
{{- if not .Values.authorization.smtp.address -}}{{- fail "smtp.address is required for secure enrollment notifications" -}}{{- end -}}
{{- if not .Values.authorization.smtp.sender -}}{{- fail "smtp.sender is required for enrollment notifications" -}}{{- end -}}
{{- if not .Values.authorization.smtp.username -}}{{- fail "smtp.username is required for enrollment notifications" -}}{{- end -}}
{{- end -}}
{{- if and .Values.identity.authentik.enabled (not .Values.identity.authentik.policyConfigured) -}}{{- fail "authentik gateway requires explicit policyConfigured acknowledgement after creating the application, provider, group binding and MFA policy" -}}{{- end -}}
{{- if and .Values.identity.authentik.enabled (ne .Values.identity.authentik.baseUrl (printf "https://%s" .Values.authorization.authHost)) -}}{{- fail "identity.authentik.baseUrl must match the authorization authHost" -}}{{- end -}}
{{- if ne .Release.Namespace (include "home-platform.namespace" .) -}}{{- fail "authorization requires the Helm release namespace to match platform.namespace.name" -}}{{- end -}}
{{- if or (not .Values.postgres.enabled) (ne .Values.postgres.name "postgres") (ne (int .Values.postgres.service.port) 5432) -}}{{- fail "authorization requires the shared postgres service named postgres on port 5432" -}}{{- end -}}
{{- if or (not .Values.silo.enabled) (ne .Values.silo.name "silo") (ne (int .Values.silo.service.s3Port) 9000) -}}{{- fail "authorization requires the shared silo service named silo on port 9000" -}}{{- end -}}
{{- if not .Values.networkPolicy.enabled -}}{{- fail "authorization requires shared network policy enabled" -}}{{- end -}}
{{- end -}}
