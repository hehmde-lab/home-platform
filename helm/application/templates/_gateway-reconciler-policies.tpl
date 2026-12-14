{{- define "application.expectedReconcilerPolicies" -}}
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: { name: platform-protect-authentik-reconciler }
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - { apiGroups: [""], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [configmaps, secrets, serviceaccounts, services] }
      - { apiGroups: [rbac.authorization.k8s.io], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [roles, rolebindings] }
      - { apiGroups: [batch], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [jobs] }
      - { apiGroups: [networking.k8s.io], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [networkpolicies] }
  matchConditions:
    - name: protected-reconciler-resources
      expression: >-
        request.namespace == 'platform' &&
        ((request.operation == 'CREATE' && has(object.metadata.name) && (object.metadata.name.matches('^platform-authentik-reconciler-evidence(-[1-9][0-9]{0,2})?$') || object.metadata.name in ['platform-authentik', 'platform-authentik-reconciler', 'platform-authentik-reconciler-code', 'platform-authentik-reconcile', 'platform-authentik-outpost-writer-lock', 'platform-authentik-reconciler-evidence', 'platform-authentik-server'])) ||
         (request.operation != 'CREATE' && (request.name.matches('^platform-authentik-reconciler-evidence(-[1-9][0-9]{0,2})?$') || request.name in ['platform-authentik', 'platform-authentik-reconciler', 'platform-authentik-reconciler-code', 'platform-authentik-reconcile', 'platform-authentik-outpost-writer-lock', 'platform-authentik-reconciler-evidence', 'platform-authentik-server'])) ||
         (request.resource.resource == 'configmaps' && request.userInfo.username == 'system:serviceaccount:platform:platform-authentik-reconciler') ||
         (request.resource.resource == 'jobs' && request.operation in ['CREATE', 'UPDATE'] && has(object.spec.template.spec.serviceAccountName) && object.spec.template.spec.serviceAccountName == 'platform-authentik-reconciler'))
  validations:
    - expression: >-
        request.userInfo.groups.exists(g, g == 'system:masters') ||
        (request.userInfo.username == 'system:serviceaccount:platform:platform-authentik-bootstrap' &&
         request.resource.resource == 'secrets' && request.operation == 'CREATE' &&
         object.metadata.name in ['platform-authentik', 'platform-authentik-reconciler']) ||
        (request.userInfo.username == 'system:serviceaccount:platform:platform-authentik-reconciler' &&
         request.resource.resource == 'configmaps' &&
         ((request.operation == 'CREATE' && (object.metadata.name == 'platform-authentik-outpost-writer-lock' || object.metadata.name.matches('^platform-authentik-reconciler-evidence(-[1-9][0-9]{0,2})?$'))) ||
          (request.operation == 'DELETE' && request.name == 'platform-authentik-outpost-writer-lock') ||
          (request.operation == 'UPDATE' && request.name.matches('^platform-authentik-reconciler-evidence(-[1-9][0-9]{0,2})?$'))))
      message: Only platform administrators may change reconciler resources; its identity may only acquire or release the lock
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata: { name: platform-protect-authentik-reconciler }
spec:
  policyName: platform-protect-authentik-reconciler
  validationActions: [Deny]
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: { name: platform-protect-authentik-reconciler-evidence }
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - { apiGroups: [""], apiVersions: [v1], operations: [CREATE, UPDATE], resources: [configmaps] }
  matchConditions:
    - name: evidence-configmap
      expression: "request.namespace == 'platform' && object.metadata.name.matches('^platform-authentik-reconciler-evidence(-[1-9][0-9]{0,2})?$')"
  validations:
    - expression: >-
        !(request.userInfo.username == 'system:serviceaccount:platform:platform-authentik-reconciler' &&
          request.resource.resource == 'configmaps' && request.operation in ['CREATE', 'UPDATE'] &&
          object.metadata.name.matches('^platform-authentik-reconciler-evidence(-[1-9][0-9]{0,2})?$')) ||
        (has(object.data) && size(object.data) == 12 &&
         ['state', 'sha256', 'slug', 'origin', 'slot-uid', 'slot-resource-version', 'release', 'namespace', 'revision', 'code-sha256', 'provider-id', 'outpost-id'].all(k, k in object.data) &&
         object.data.state in ['pending', 'verified'] && object.data.sha256.matches('^[a-f0-9]{64}$') &&
         object.data['code-sha256'].matches('^[a-f0-9]{64}$') &&
         ((object.data.state == 'pending' && object.data['provider-id'] == '' && object.data['outpost-id'] == '') ||
          (object.data.state == 'verified' && object.data['provider-id'].matches('^[1-9][0-9]*$') && object.data['outpost-id'].matches('^[a-f0-9-]{36}$'))) &&
         object.data.slug.matches('^[a-z0-9]+(-[a-z0-9]+)*$') &&
         object.data.origin.matches('^https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?\\.ts\\.net$') &&
         object.data['slot-uid'].matches('^[a-f0-9-]{36}$') && object.data['slot-resource-version'].matches('^[0-9]+$') &&
         object.data.release.matches('^[a-z0-9]+(-[a-z0-9]+)*$') && object.data.namespace.matches('^[a-z0-9]+(-[a-z0-9]+)*$') &&
         object.data.revision.matches('^[1-9][0-9]*$') && (!has(object.binaryData) || size(object.binaryData) == 0) &&
         (!has(object.immutable) || !object.immutable))
      message: Reconciler evidence must use the fixed schema
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata: { name: platform-protect-authentik-reconciler-evidence }
spec:
  policyName: platform-protect-authentik-reconciler-evidence
  validationActions: [Deny]
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: { name: platform-protect-authentik-reconciler-pods }
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - { apiGroups: [""], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [pods, pods/ephemeralcontainers] }
      - { apiGroups: [apps], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [replicasets, deployments, statefulsets, daemonsets] }
      - { apiGroups: [batch], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [jobs, cronjobs] }
      - { apiGroups: [""], apiVersions: [v1], operations: [CONNECT], resources: [pods/exec, pods/attach, pods/portforward, pods/proxy, services/proxy] }
  matchConditions:
    - name: protected-platform-workloads
      expression: "request.namespace == 'platform'"
  validations:
    - expression: >-
        request.userInfo.groups.exists(g, g == 'system:masters') ||
        (request.operation in ['CREATE', 'UPDATE', 'DELETE'] &&
         request.resource.resource in ['pods', 'replicasets', 'jobs'] &&
         request.userInfo.username in ['system:kube-controller-manager',
           'system:serviceaccount:kube-system:replicaset-controller',
           'system:serviceaccount:kube-system:job-controller',
           'system:serviceaccount:kube-system:cronjob-controller',
           'system:serviceaccount:kube-system:statefulset-controller',
           'system:serviceaccount:kube-system:daemon-set-controller',
           'system:serviceaccount:kube-system:deployment-controller'])
      message: Only administrators and trusted workload controllers may manage platform pods and jobs
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata: { name: platform-protect-authentik-reconciler-pods }
spec:
  policyName: platform-protect-authentik-reconciler-pods
  validationActions: [Deny]
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: { name: platform-protect-authentik-reconciler-token }
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - { apiGroups: [""], apiVersions: [v1], operations: [CREATE], resources: [serviceaccounts/token] }
  matchConditions:
    - name: protected-reconciler-token
      expression: "request.namespace == 'platform' && request.name == 'platform-authentik-reconciler'"
  validations:
    - expression: "request.userInfo.groups.exists(g, g in ['system:masters', 'system:nodes'])"
      message: Only trusted administrators or cluster nodes may issue reconciler tokens
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata: { name: platform-protect-authentik-reconciler-token }
spec:
  policyName: platform-protect-authentik-reconciler-token
  validationActions: [Deny]
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: { name: platform-protect-authentik-reconciler-network }
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - { apiGroups: [networking.k8s.io], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [networkpolicies] }
      - { apiGroups: [""], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [endpoints] }
      - { apiGroups: [discovery.k8s.io], apiVersions: [v1], operations: [CREATE, UPDATE, DELETE], resources: [endpointslices] }
  matchConditions:
    - name: protected-platform-network
      expression: "request.namespace == 'platform'"
  validations:
    - expression: >-
        request.userInfo.groups.exists(g, g == 'system:masters') ||
        (request.resource.resource in ['endpoints', 'endpointslices'] &&
         request.userInfo.username in ['system:kube-controller-manager',
           'system:serviceaccount:kube-system:endpoint-controller',
           'system:serviceaccount:kube-system:endpointslice-controller',
           'system:serviceaccount:kube-system:endpointslicemirroring-controller'])
      message: Only platform administrators and trusted endpoint controllers may change platform network access
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata: { name: platform-protect-authentik-reconciler-network }
spec:
  policyName: platform-protect-authentik-reconciler-network
  validationActions: [Deny]

{{- end -}}
