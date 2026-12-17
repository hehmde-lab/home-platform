{{- define "application.iconPath" -}}
{{- print (include "application.gatewayBasePath" .) "/.well-known/app-icon.png" -}}
{{- end -}}

{{- define "application.validateIcon" -}}
{{- $icon := .Values.gateway.iconPng -}}
{{- $path := .Values.gateway.icon -}}
{{/* Helm merges defaults before rendering. Only setup can detect an explicit default path. */}}
{{- if not (kindIs "invalid" $path) -}}
{{- if not (kindIs "string" $path) }}{{ fail "gateway.icon must be a relative PNG path or an empty string" }}{{ end -}}
{{- if ne $path "./platform-icon.png" -}}
{{- if not (kindIs "invalid" $icon) }}{{ fail "cannot combine gateway.icon and gateway.iconPng" }}{{ end -}}
{{- if $path }}{{ fail "resolve gateway.icon with scripts/setup-application.sh or pass only gateway.iconPng to Helm" }}{{ end -}}
{{- end -}}
{{- end -}}
{{- if not (kindIs "invalid" $icon) -}}
{{- if not (kindIs "string" $icon) }}{{ fail "gateway.iconPng must be a base64 PNG string" }}{{ end -}}
{{- if $icon -}}
{{- $png := b64dec $icon -}}
{{- if or (gt (len $png) 32768) (ne (b64enc $png) $icon) -}}
{{- fail "gateway.iconPng must be canonical base64 with at most 32 KiB decoded" -}}
{{- end -}}
{{- if not (and (ge (len $png) 58) (hasPrefix "\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" $png) (contains "IDAT" $png) (hasSuffix "\x00\x00\x00\x00IEND\xae\x42\x60\x82" $png)) -}}
{{- fail "gateway.iconPng requires PNG signature, header, image data and end marker" -}}
{{- end -}}
{{/* Width and height are unsigned big-endian 32-bit integers in IHDR. */}}
{{- range $offset := list 16 20 -}}
{{- $size := add (mul 256 (index $png (add $offset 2))) (index $png (add $offset 3)) -}}
{{- if or (ne (index $png $offset) 0) (ne (index $png (add $offset 1)) 0) (lt $size 1) (gt $size 256) -}}
{{- fail "gateway.iconPng width and height must each be 1 to 256 pixels" -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
