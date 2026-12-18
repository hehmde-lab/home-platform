{{- define "application.verifyGatewayPolicy" -}}
{{- $actual := .actual -}}{{- $expected := .expected -}}{{- $binding := .binding -}}{{- $name := $expected.metadata.name -}}
{{- if or (not $actual) (not $binding) -}}{{ fail (printf "gateway requires installed guard %s" $name) }}{{- end -}}
{{- if or (ne ($actual.spec.failurePolicy | default "") "Fail") (ne ($binding.spec.policyName | default "") $name) (ne (toJson ($binding.spec.validationActions | default list)) `["Deny"]`) -}}{{ fail (printf "gateway guard %s must fail closed" $name) }}{{- end -}}
{{- if $expected.spec.paramKind -}}
{{- if or (not .expectedBinding) (ne (toJson $actual.spec.paramKind) (toJson $expected.spec.paramKind)) (ne (toJson $binding.spec) (toJson .expectedBinding.spec)) -}}
{{- fail (printf "gateway guard %s has unexpected parameters or binding" $name) -}}
{{- end -}}
{{- else if or $binding.spec.matchResources $binding.spec.paramRef $actual.spec.paramKind -}}{{ fail (printf "gateway guard %s has unsupported scope or parameters" $name) }}{{- end -}}
{{- $ac := $actual.spec.matchConstraints -}}{{- $ec := $expected.spec.matchConstraints -}}
{{- $nsSelector := $ac.namespaceSelector | default dict -}}{{- $objectSelector := $ac.objectSelector | default dict -}}
{{- if or (ne ($ac.matchPolicy | default "Equivalent") "Equivalent") $ac.excludeResourceRules $nsSelector.matchLabels $nsSelector.matchExpressions $objectSelector.matchLabels $objectSelector.matchExpressions -}}{{ fail (printf "gateway guard %s has narrowed match constraints" $name) }}{{- end -}}
{{- $rules := $ac.resourceRules | default list -}}{{- $wantRules := $ec.resourceRules | default list -}}
{{- if ne (len $rules) (len $wantRules) -}}{{ fail (printf "gateway guard %s has unexpected resource rules" $name) }}{{- end -}}
{{- range $index, $want := $wantRules -}}
{{- $got := index $rules $index -}}
{{- if or (ne (toJson ($got.apiGroups | default list)) (toJson ($want.apiGroups | default list))) (ne (toJson ($got.apiVersions | default list)) (toJson ($want.apiVersions | default list))) (ne (toJson ($got.operations | default list)) (toJson ($want.operations | default list))) (ne (toJson ($got.resources | default list)) (toJson ($want.resources | default list))) (ne ($got.scope | default "*") "*") $got.resourceNames -}}{{ fail (printf "gateway guard %s has unexpected resource rules" $name) }}{{- end -}}
{{- end -}}
{{- if ne (toJson ($actual.spec.matchConditions | default list)) (toJson ($expected.spec.matchConditions | default list)) -}}{{ fail (printf "gateway guard %s has unexpected match conditions" $name) }}{{- end -}}
{{- $validations := $actual.spec.validations | default list -}}{{- $wantValidations := $expected.spec.validations | default list -}}
{{- if ne (len $validations) (len $wantValidations) -}}{{ fail (printf "gateway guard %s has unexpected validations" $name) }}{{- end -}}
{{- range $index, $want := $wantValidations -}}
{{- $got := index $validations $index -}}
{{- if or (ne ($got.expression | default "") ($want.expression | default "")) $got.messageExpression $got.reason -}}{{ fail (printf "gateway guard %s has unexpected validation" $name) }}{{- end -}}
{{- end -}}
{{- end -}}
