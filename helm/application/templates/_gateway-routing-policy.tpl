{{- define "application.expectedRoutingPolicy" -}}
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: { name: platform-protect-routing }
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - apiGroups: [networking.k8s.io]
        apiVersions: [v1]
        operations: [CREATE, UPDATE, DELETE]
        resources: [ingresses]
      - apiGroups: [traefik.io]
        apiVersions: [v1alpha1]
        operations: [CREATE, UPDATE, DELETE]
        resources: [middlewares, ingressroutes, ingressroutetcps, ingressrouteudps, traefikservices, tlsoptions, tlsstores, serverstransports, serverstransporttcps]
  validations:
    - expression: {{ printf "request.userInfo.groups.exists(g, g in %s) || (request.operation == 'UPDATE' && request.resource.resource == 'ingresses' && request.namespace == %q && (request.name == 'platform-tailscale-gateway' || request.name.matches('^platform-app-gateway-[a-z0-9-]+$')) && request.userInfo.username == 'system:serviceaccount:tailscale:operator' && object.spec == oldObject.spec && has(object.metadata.labels) == has(oldObject.metadata.labels) && (!has(object.metadata.labels) || object.metadata.labels == oldObject.metadata.labels) && has(object.metadata.annotations) == has(oldObject.metadata.annotations) && (!has(object.metadata.annotations) || object.metadata.annotations == oldObject.metadata.annotations) && has(object.metadata.ownerReferences) == has(oldObject.metadata.ownerReferences) && (!has(object.metadata.ownerReferences) || object.metadata.ownerReferences == oldObject.metadata.ownerReferences) && (has(object.metadata.finalizers) ? object.metadata.finalizers.filter(f, f != 'tailscale.com/ingress-pg-finalizer') : []) == (has(oldObject.metadata.finalizers) ? oldObject.metadata.finalizers.filter(f, f != 'tailscale.com/ingress-pg-finalizer') : []) && (!has(object.metadata.finalizers) || size(object.metadata.finalizers.filter(f, f == 'tailscale.com/ingress-pg-finalizer')) <= 1))" (toJson (list "system:masters")) "kube-system" | quote }}
      message: Only platform administrators may change protected routing and networking resources
{{- end -}}
