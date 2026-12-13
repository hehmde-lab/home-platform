{{- define "application.gatewaySecurityResources" -}}
{{- if .Values.gateway.registration.enabled }}
{{- $app := default .Release.Name .Values.nameOverride }}
{{- $infra := include "application.infrastructure" . | fromYaml }}
{{- $controllers := list "system:kube-controller-manager" "system:serviceaccount:kube-system:replicaset-controller" "system:serviceaccount:kube-system:job-controller" "system:serviceaccount:kube-system:cronjob-controller" "system:serviceaccount:kube-system:statefulset-controller" "system:serviceaccount:kube-system:daemon-set-controller" "system:serviceaccount:kube-system:replication-controller" }}
{{- $provisioner := printf "system:serviceaccount:%s:%s" .Values.platform.namespace (required "infrastructure.provisionerServiceAccountName required for gateway registration" $infra.provisionerServiceAccountName) }}
{{- $secret := required "infrastructure.credentialsSecretName required for gateway registration" $infra.credentialsSecretName }}
{{- range $policy := list "network" "workloads" "pod-creation" "pod-connect" "credentials" }}
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: { name: {{ printf "%s-protect-%s" $app $policy | quote }} }
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      {{- if eq $policy "network" }}
      - { apiGroups: [networking.k8s.io], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [networkpolicies] }
      - { apiGroups: [""], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [services] }
      {{- else if eq $policy "workloads" }}
      - { apiGroups: [apps], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [deployments, statefulsets, daemonsets] }
      - { apiGroups: [batch], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [cronjobs] }
      - { apiGroups: [""], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [configmaps] }
      {{- else if eq $policy "pod-creation" }}
      - { apiGroups: [""], apiVersions: [v1], operations: [CREATE, UPDATE], resources: [pods, pods/ephemeralcontainers] }
      - { apiGroups: [apps], apiVersions: [v1], operations: [CREATE, UPDATE], resources: [replicasets] }
      - { apiGroups: [batch], apiVersions: [v1], operations: [CREATE, UPDATE], resources: [jobs] }
      {{- else if eq $policy "pod-connect" }}
      - { apiGroups: [""], apiVersions: [v1], operations: [CONNECT], resources: [pods/exec, pods/attach, pods/portforward, pods/proxy, services/proxy] }
      {{- else }}
      - { apiGroups: [""], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [secrets] }
      {{- end }}
  matchConditions:
    - name: application-namespace
      expression: {{ printf "request.namespace == %q" $.Release.Namespace | quote }}
  validations:
    {{- if eq $policy "pod-creation" }}
    - expression: {{ printf "request.userInfo.groups.exists(g, g == 'system:masters') || request.userInfo.username in %s || (request.resource.resource == 'replicasets' && request.userInfo.username == 'system:serviceaccount:kube-system:deployment-controller')" (toJson $controllers) | quote }}
    {{- else if eq $policy "credentials" }}
    - expression: {{ printf "request.userInfo.groups.exists(g, g == 'system:masters') || (request.name == %q && request.operation != 'DELETE' && request.userInfo.username == %q)" $secret $provisioner | quote }}
    {{- else }}
    - expression: "request.userInfo.groups.exists(g, g == 'system:masters')"
    {{- end }}
      message: Only authorized platform administrators and scoped controllers may change protected application resources
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata: { name: {{ printf "%s-protect-%s" $app $policy | quote }} }
spec:
  policyName: {{ printf "%s-protect-%s" $app $policy | quote }}
  validationActions: [Deny]
{{- end }}
{{- end }}

{{- end -}}
