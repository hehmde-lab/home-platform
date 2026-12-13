{{- define "application.infrastructure" -}}
{{- $g := deepCopy .Values.infrastructure -}}
{{- if $g.useNameConventions -}}
{{- $app := default .Release.Name .Values.nameOverride -}}
{{- $_ := set $g "name" (default $app $g.name) -}}
{{- $_ := set $g "namespace" (default .Release.Namespace $g.namespace) -}}
{{- $_ := set $g "credentialsSecretName" (default (printf "%s-platform-secret" $app) $g.credentialsSecretName) -}}
{{- $_ := set $g "provisionerServiceAccountName" (default (printf "%s-provisioner" $app) $g.provisionerServiceAccountName) -}}
{{- if $g.media.enabled -}}
{{- $_ := set $g.media "bucket" (default (printf "%s-media" $app) $g.media.bucket) -}}
{{- $_ := set $g.media "policyName" (default $g.media.bucket $g.media.policyName) -}}
{{- end -}}
{{- end -}}
{{- toYaml $g -}}
{{- end -}}
