{{/* Check the executable, listener and network path before routing any bearer. */}}
{{- define "application.verifyMobileListener" -}}
{{- $d := required "mobile listener deployment is missing" .deployment -}}
{{- $s := required "mobile listener service is missing" .service -}}
{{- $c := required "mobile listener code is missing" .config -}}
{{- $policy := required "mobile listener isolation is missing" .policy -}}
{{- range $item := list $d $s $c $policy -}}
{{- $owner := $item.metadata.annotations | default dict -}}
{{- if or (ne (index $owner "meta.helm.sh/release-name") "home-platform") (ne (index $owner "meta.helm.sh/release-namespace") "platform") $item.metadata.deletionTimestamp }}{{ fail "mobile listener requires platform ownership" }}{{ end -}}
{{- end -}}
{{- $digest := "63d0d1f1c20963637a8dc39619b89cad94e094716dd55d17bbf83085d388427e" -}}
{{- if or $c.binaryData (ne (len $c.data) 1) (ne (sha256sum (index $c.data "mobile_auth.py" | default "")) $digest) (ne (index $d.spec.template.metadata.annotations "home-platform.hehmde.dev/code-sha256") $digest) }}{{ fail "mobile listener code is not approved" }}{{ end -}}
{{- $count := int $d.spec.replicas -}}
{{- if or (lt $count 1) (ne $count (int $d.status.availableReplicas)) (ne $count (int $d.status.updatedReplicas)) (ne $count (int $d.status.replicas)) (ne (int $d.status.observedGeneration) (int $d.metadata.generation)) }}{{ fail "mobile listener is not fully rolled out" }}{{ end -}}
{{- $labels := dict "app" "platform-mobile-auth" -}}
{{- if or (ne (toJson $d.spec.template.metadata.labels) (toJson $labels)) (ne (toJson $s.spec.selector) (toJson $labels)) (ne $s.spec.type "ClusterIP") $s.spec.externalIPs $s.spec.externalName (ne (toJson $s.spec.ports) `[{"port":8080,"protocol":"TCP","targetPort":8080}]`) }}{{ fail "mobile listener service differs" }}{{ end -}}
{{- $pod := $d.spec.template.spec -}}
{{- if or (ne (len $pod.containers) 1) $pod.initContainers $pod.hostNetwork $pod.hostAliases $pod.hostPID $pod.hostIPC (ne $pod.securityContext.runAsNonRoot true) (ne (int $pod.securityContext.runAsUser) 999) (ne $pod.securityContext.seccompProfile.type "RuntimeDefault") (ne $pod.automountServiceAccountToken false) (ne (len $pod.volumes) 2) }}{{ fail "mobile listener pod differs" }}{{ end -}}
{{- $volume := first $pod.volumes -}}
{{- if or (ne $volume.name "code") (ne $volume.configMap.name "platform-mobile-auth") $volume.configMap.items $volume.configMap.optional (ne (last $pod.volumes).name "temp") (not (hasKey (last $pod.volumes) "emptyDir")) }}{{ fail "mobile listener code volume differs" }}{{ end -}}
{{- $container := first $pod.containers -}}
{{- $command := list "python" "-m" "gunicorn" "--chdir" "/listener" "--bind" "0.0.0.0:8080" "--preload" "--no-control-socket" "--workers" "1" "--threads" "4" "mobile_auth:application" -}}
{{- $env := list (dict "name" "PLATFORM_ORIGIN" "value" .origin) (dict "name" "PYTHONDONTWRITEBYTECODE" "value" "1") -}}
{{- $mounts := list (dict "name" "code" "mountPath" "/listener" "readOnly" true) (dict "name" "temp" "mountPath" "/tmp") -}}
{{- if or (ne $container.image "ghcr.io/goauthentik/server:2026.8.5@sha256:c0ce79a3fc4533045bfd203254d0c2f71a871d8607a3412f181da247b542e3a1") (ne (toJson $container.command) (toJson $command)) $container.args $container.envFrom $container.lifecycle (ne $container.securityContext.readOnlyRootFilesystem true) (ne $container.securityContext.allowPrivilegeEscalation false) (ne (toJson $container.securityContext.capabilities.drop) `["ALL"]`) $container.securityContext.capabilities.add (ne (toJson $container.env) (toJson $env)) (ne (toJson $container.volumeMounts) (toJson $mounts)) }}{{ fail "mobile listener runtime differs" }}{{ end -}}
{{- $ingress := dict "from" (list (dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" "kube-system")) "podSelector" (dict "matchLabels" (dict "app.kubernetes.io/name" "traefik")))) "ports" (list (dict "protocol" "TCP" "port" 8080)) -}}
{{- $auth := dict "to" (list (dict "podSelector" (dict "matchLabels" (dict "app" "platform-authentik-server")))) "ports" (list (dict "protocol" "TCP" "port" 9000)) -}}
{{- $dns := dict "to" (list (dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" "kube-system")) "podSelector" (dict "matchLabels" (dict "k8s-app" "kube-dns")))) "ports" (list (dict "protocol" "UDP" "port" 53) (dict "protocol" "TCP" "port" 53)) -}}
{{- $expected := dict "podSelector" (dict "matchLabels" $labels) "policyTypes" (list "Ingress" "Egress") "ingress" (list $ingress) "egress" (list $auth $dns) -}}
{{- if ne (toJson $policy.spec) (toJson $expected) }}{{ fail "mobile listener network isolation differs" }}{{ end -}}
{{- end -}}
