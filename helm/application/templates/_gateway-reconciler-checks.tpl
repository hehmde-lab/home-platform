{{- define "application.requireReconcilerPlatform" -}}
{{- range $fragment := splitList "---" (include "application.expectedReconcilerPolicies" .) -}}
{{- $expected := fromYaml $fragment -}}
{{- if and (kindIs "map" $expected) (eq ($expected.kind | default "") "ValidatingAdmissionPolicy") -}}
{{- $name := $expected.metadata.name -}}
{{- $policy := lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicy" "" $name -}}
{{- $binding := lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicyBinding" "" $name -}}
{{- include "application.verifyGatewayPolicy" (dict "actual" $policy "expected" $expected "binding" $binding) -}}
{{- end -}}
{{- end -}}
{{- $code := lookup "v1" "ConfigMap" "platform" "platform-authentik-reconciler-code" -}}
{{- if not $code }}{{ fail "platform reconciler code is missing" }}{{ end -}}
{{- if or $code.binaryData (ne (len ($code.data | default dict)) 2) (ne (sha256sum (index $code.data "authentik_gateway.py" | default "")) "8cc2ed0fad9cf015199b8dfbcb43ab026198685c05073a7cc733972389cc2ddc") (ne (sha256sum (index $code.data "authentik_gateway_incluster.py" | default "")) "d91ea72676bb19d0b51521c420c76ca2aa6f0ba66c8d180921c43903a88b7957") }}{{ fail "platform reconciler code differs from the reviewed version" }}{{ end -}}
{{- $sa := lookup "v1" "ServiceAccount" "platform" "platform-authentik-reconciler" -}}
{{- if or (not $sa) (ne (toString $sa.automountServiceAccountToken) "false") }}{{ fail "platform reconciler service account is missing or altered" }}{{ end -}}
{{- $role := lookup "rbac.authorization.k8s.io/v1" "Role" "platform" "platform-authentik-reconciler" -}}
{{- $rules := list (dict "apiGroups" (list "") "resources" (list "configmaps") "resourceNames" (list "platform-application-registration" "platform-authentik-outpost-writer-lock" "platform-authentik-reconciler-evidence") "verbs" (list "get")) (dict "apiGroups" (list "") "resources" (list "configmaps") "verbs" (list "create")) (dict "apiGroups" (list "") "resources" (list "configmaps") "resourceNames" (list "platform-authentik-outpost-writer-lock") "verbs" (list "delete")) (dict "apiGroups" (list "") "resources" (list "configmaps") "resourceNames" (list "platform-authentik-reconciler-evidence") "verbs" (list "update")) -}}
{{- if or (not $role) (ne (toJson $role.rules) (toJson $rules)) }}{{ fail "platform reconciler role is missing or altered" }}{{ end -}}
{{- $binding := lookup "rbac.authorization.k8s.io/v1" "RoleBinding" "platform" "platform-authentik-reconciler" -}}
{{- $roleRef := dict "apiGroup" "rbac.authorization.k8s.io" "kind" "Role" "name" "platform-authentik-reconciler" -}}
{{- $subjects := list (dict "kind" "ServiceAccount" "name" "platform-authentik-reconciler" "namespace" "platform") -}}
{{- if or (not $binding) (ne (toJson $binding.roleRef) (toJson $roleRef)) (ne (toJson $binding.subjects) (toJson $subjects)) }}{{ fail "platform reconciler role binding is missing or altered" }}{{ end -}}
{{- end -}}
