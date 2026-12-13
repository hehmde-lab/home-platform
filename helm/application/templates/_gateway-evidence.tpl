{{- define "application.verifyReconcilerEvidence" -}}
{{- $slot := .slot | default dict -}}
{{- $meta := $slot.metadata | default dict -}}
{{- $uid := required "registration slot UID is required" $meta.uid -}}
{{- $rv := required "registration slot resourceVersion is required" $meta.resourceVersion -}}
{{- $revision := int .revision -}}
{{- if lt $revision 2 }}{{ fail "automatic activation requires a previously verified release revision" }}{{ end -}}
{{- $data := .evidence.data | default dict -}}
{{- $provider := index $data "provider-id" | default "" -}}
{{- $outpost := index $data "outpost-id" | default "" -}}
{{- if or (not (regexMatch `^[1-9][0-9]*$` $provider)) (not (regexMatch `^[a-f0-9-]{36}$` $outpost)) }}{{ fail "verified Authentik provider and outpost identifiers are required" }}{{ end -}}
{{- $expected := dict "state" "verified" "sha256" .sha256 "slug" .slug "origin" .origin "slot-uid" $uid "slot-resource-version" $rv "release" .release "namespace" .namespace "revision" (toString (sub $revision 1)) "code-sha256" "695c14a7aef73f1da399dcf066667886b4b57d0f49afe1c7203a5b0344fea798" "provider-id" $provider "outpost-id" $outpost -}}
{{- if or (not .evidence) (ne (toJson (.evidence.data | default dict)) (toJson $expected)) }}{{ fail "verified Authentik evidence for the preceding release revision is required" }}{{ end -}}
{{- end -}}
