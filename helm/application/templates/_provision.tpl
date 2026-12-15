{{- define "application.provisionImage" -}}
{{- $separator := ternary "@" ":" (hasPrefix "sha256:" .tag) -}}
image: {{ printf "%s%s%s" .repository $separator .tag | quote }}
imagePullPolicy: {{ .pullPolicy | default "IfNotPresent" }}
{{- end -}}

{{- define "application.provisionPod" -}}
serviceAccountName: {{ .infra.provisionerServiceAccountName }}
{{- with include "application.imagePullSecrets" (dict "root" .root "value" .root.Values.platform.imagePullSecrets) | fromYamlArray }}
imagePullSecrets: {{- toYaml . | nindent 2 }}
{{- end }}
restartPolicy: OnFailure
{{- if .service }}
{{- /* Each service reads only its keys into its own memory volume. */}}
initContainers:
  - name: credentials
    securityContext: { allowPrivilegeEscalation: false, capabilities: { drop: [NET_RAW] } }
    {{- include "application.provisionImage" .root.Values.tooling.kubectlImage | nindent 4 }}
    command: ["/bin/sh", "-ec"]
    args:
      - >-
        until kubectl get secret $TARGET_SECRET_NAME -n $TARGET_NAMESPACE >/dev/null 2>&1; do sleep 2; done;
        {{- if eq .service "postgres" }}
        actual=$(kubectl get secret $TARGET_SECRET_NAME -n $TARGET_NAMESPACE -o jsonpath='{.data.POSTGRES_USERNAME}' | base64 -d);
        test "$actual" = "$POSTGRES_USERNAME";
        kubectl get secret $TARGET_SECRET_NAME -n $TARGET_NAMESPACE -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -d >/credentials/POSTGRES_PASSWORD;
        test -s /credentials/POSTGRES_PASSWORD
        {{- else if eq .service "silo" }}
        kubectl get secret $TARGET_SECRET_NAME -n $TARGET_NAMESPACE -o jsonpath='{.data.SILO_ACCESS_KEY}' | base64 -d >/credentials/SILO_ACCESS_KEY;
        kubectl get secret $TARGET_SECRET_NAME -n $TARGET_NAMESPACE -o jsonpath='{.data.SILO_SECRET_KEY}' | base64 -d >/credentials/SILO_SECRET_KEY;
        test -s /credentials/SILO_ACCESS_KEY; test -s /credentials/SILO_SECRET_KEY
        {{- else }}
        {{- fail "unknown provisioning service" }}
        {{- end }}
    env:
      - { name: TARGET_NAMESPACE, value: {{ .infra.namespace | quote }} }
      - { name: TARGET_SECRET_NAME, value: {{ .infra.credentialsSecretName | quote }} }
      {{- if eq .service "postgres" }}
      - { name: POSTGRES_USERNAME, value: {{ .infra.database.username | quote }} }
      {{- end }}
    volumeMounts: [{ name: credentials, mountPath: /credentials }]
{{- end }}
{{- end -}}
