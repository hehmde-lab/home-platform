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
{{- if or $code.binaryData (ne (len ($code.data | default dict)) 1) (ne (sha256sum (index $code.data "authentik_gateway.py" | default "")) "63d240a03b6573f80dcd5a802965f2de2952c3551d1b3acea94110e1161b0d7f") }}{{ fail "platform reconciler code differs from the reviewed version" }}{{ end -}}
{{- $sa := lookup "v1" "ServiceAccount" "platform" "platform-authentik-reconciler" -}}
{{- if or (not $sa) (ne (toString $sa.automountServiceAccountToken) "false") }}{{ fail "platform reconciler service account is missing or altered" }}{{ end -}}
{{- $role := lookup "rbac.authorization.k8s.io/v1" "Role" "platform" "platform-authentik-reconciler" -}}
{{- if or (not $role) (ne (len $role.rules) 4) }}{{ fail "platform reconciler role is missing or altered" }}{{ end -}}
{{- $capacity := len (index $role.rules 3).resourceNames -}}
{{- $read := list "platform-application-registration" "platform-authentik-outpost-writer-lock" "platform-authentik-reconciler-evidence" -}}
{{- $write := list "platform-authentik-reconciler-evidence" -}}
{{- range $i := untilStep 1 $capacity 1 -}}
{{- $evidence := printf "platform-authentik-reconciler-evidence-%d" $i -}}
{{- $read = append (append $read (printf "platform-application-registration-%d" $i)) $evidence -}}
{{- $write = append $write $evidence -}}
{{- end -}}
{{- $rules := list (dict "apiGroups" (list "") "resources" (list "configmaps") "resourceNames" $read "verbs" (list "get")) (dict "apiGroups" (list "") "resources" (list "configmaps") "verbs" (list "create")) (dict "apiGroups" (list "") "resources" (list "configmaps") "resourceNames" (list "platform-authentik-outpost-writer-lock") "verbs" (list "delete")) (dict "apiGroups" (list "") "resources" (list "configmaps") "resourceNames" $write "verbs" (list "update")) -}}
{{- if or (not $role) (ne (toJson $role.rules) (toJson $rules)) }}{{ fail "platform reconciler role is missing or altered" }}{{ end -}}
{{- $binding := lookup "rbac.authorization.k8s.io/v1" "RoleBinding" "platform" "platform-authentik-reconciler" -}}
{{- $roleRef := dict "apiGroup" "rbac.authorization.k8s.io" "kind" "Role" "name" "platform-authentik-reconciler" -}}
{{- $subjects := list (dict "kind" "ServiceAccount" "name" "platform-authentik-reconciler" "namespace" "platform") -}}
{{- if or (not $binding) (ne (toJson $binding.roleRef) (toJson $roleRef)) (ne (toJson $binding.subjects) (toJson $subjects)) }}{{ fail "platform reconciler role binding is missing or altered" }}{{ end -}}
{{- end -}}
