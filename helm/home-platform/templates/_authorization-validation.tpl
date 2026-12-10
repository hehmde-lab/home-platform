{{- define "authorization.validate" -}}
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
{{- if not .Values.smtp.address -}}{{- fail "smtp.address is required for secure enrollment notifications" -}}{{- end -}}
{{- if not .Values.smtp.sender -}}{{- fail "smtp.sender is required for enrollment notifications" -}}{{- end -}}
{{- if not .Values.smtp.username -}}{{- fail "smtp.username is required for enrollment notifications" -}}{{- end -}}
{{- end -}}

{{- define "authorization.validatePlatform" -}}
{{- if and .Values.identity.authentik.enabled (not .Values.identity.authentik.policyConfigured) -}}{{- fail "authentik gateway requires explicit policyConfigured acknowledgement after creating the application, provider, group binding and MFA policy" -}}{{- end -}}
{{- if and .Values.identity.authentik.enabled (ne .Values.identity.authentik.baseUrl (printf "https://%s" .Values.authorization.authHost)) -}}{{- fail "identity.authentik.baseUrl must match the authorization authHost" -}}{{- end -}}
{{- if ne .Release.Namespace (include "home-platform.namespace" .) -}}{{- fail "authorization requires the Helm release namespace to match platform.namespace.name" -}}{{- end -}}
{{- if or (not .Values.mysql.enabled) (ne .Values.mysql.name "mysql") (ne (int .Values.mysql.service.port) 3306) -}}{{- fail "authorization requires the shared mysql service named mysql on port 3306" -}}{{- end -}}
{{- if or (not .Values.silo.enabled) (ne .Values.silo.name "silo") (ne (int .Values.silo.service.s3Port) 9000) -}}{{- fail "authorization requires the shared silo service named silo on port 9000" -}}{{- end -}}
{{- if or (ne .Values.mysql.adminSecret.name .Values.authorization.mysql.adminSecretName) (ne .Values.mysql.adminSecret.rootPasswordKey "MYSQL_ROOT_PASSWORD") -}}{{- fail "authorization mysql admin Secret and password key must match the shared mysql settings" -}}{{- end -}}
{{- if not .Values.networkPolicy.enabled -}}{{- fail "authorization requires shared network policy enabled" -}}{{- end -}}
{{- end -}}
