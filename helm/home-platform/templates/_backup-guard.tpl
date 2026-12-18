{{/* Mirror the application chart's Atlas clone policy, covering EVERY Job created
     by the runner in this namespace, including Jobs without provenance labels. */}}
{{- define "backup.ValidatingAdmissionPolicy" -}}
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: { name: home-platform-backup }
spec:
  failurePolicy: Fail
  paramKind: { apiVersion: batch/v1, kind: CronJob }
  matchConstraints:
    matchPolicy: Equivalent
    namespaceSelector: {}
    objectSelector: {}
    resourceRules:
      - { apiGroups: [batch], apiVersions: [v1], operations: [CREATE], resources: [jobs], scope: Namespaced }
  matchConditions:
    - name: atlas-runner
      expression: "request.userInfo.username == 'system:serviceaccount:platform:platform-atlas-runner'"
  validations:
    - expression: >-
        params.metadata.annotations['home-platform.hehmde.dev/manual-run'] == 'true' &&
        !params.spec.suspend &&
        object.metadata.name.matches('^atlas-[a-f0-9]{32}$') &&
        !has(object.metadata.generateName) && object.metadata.labels.size() == 2 &&
        object.metadata.labels['home-platform.hehmde.dev/manual-cronjob'] == params.metadata.name &&
        object.metadata.labels['home-platform.hehmde.dev/manual-source'] == params.metadata.uid &&
        !has(object.metadata.annotations) && !has(object.metadata.ownerReferences) &&
        !has(object.metadata.finalizers)
      message: Manual runs require an enabled source and fixed provenance
    - expression: >-
        dyn(object.spec.template.spec) == dyn(params.spec.jobTemplate.spec.template.spec) &&
        object.spec.template.metadata.?annotations == params.spec.jobTemplate.spec.template.metadata.?annotations &&
        dyn(object.spec.template.metadata).all(k, k in ['labels','annotations'])
      message: Manual runs must preserve the complete scheduled Pod specification and annotations
    - expression: >-
        params.spec.jobTemplate.spec.template.metadata.labels.all(k,
          object.spec.template.metadata.labels[k] == params.spec.jobTemplate.spec.template.metadata.labels[k]) &&
        object.spec.template.metadata.labels.size() == params.spec.jobTemplate.spec.template.metadata.labels.size() + 4 &&
        ['controller-uid','batch.kubernetes.io/controller-uid'].all(k, object.spec.template.metadata.labels[k] == object.metadata.uid) &&
        ['job-name','batch.kubernetes.io/job-name'].all(k, object.spec.template.metadata.labels[k] == object.metadata.name) &&
        object.spec.selector.matchLabels == {'batch.kubernetes.io/controller-uid': object.metadata.uid} &&
        !has(object.spec.selector.matchExpressions)
      message: Only Kubernetes generated Job identity labels and selectors may be added
    - expression: >-
        object.spec.ttlSecondsAfterFinished == 86400 &&
        object.spec.?activeDeadlineSeconds == params.spec.jobTemplate.spec.?activeDeadlineSeconds &&
        object.spec.backoffLimit == params.spec.jobTemplate.spec.?backoffLimit.orValue(6) &&
        object.spec.completions == 1 && object.spec.parallelism == 1 &&
        object.spec.completionMode == 'NonIndexed' && !object.spec.suspend && !object.spec.manualSelector &&
        object.spec.?podReplacementPolicy.orValue('TerminatingOrFailed') == 'TerminatingOrFailed' &&
        dyn(object.spec).all(k, k in [
          'ttlSecondsAfterFinished','activeDeadlineSeconds','backoffLimit','completions',
          'parallelism','completionMode','suspend','manualSelector','podReplacementPolicy','selector','template'])
      message: Manual runs must retain the scheduled limits and default execution policy
{{- end -}}

{{- define "backup.ValidatingAdmissionPolicyBinding" -}}
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata: { name: home-platform-backup }
spec:
  policyName: home-platform-backup
  validationActions: [Deny]
  paramRef: { name: home-platform-backup, namespace: home-platform-backup, parameterNotFoundAction: Deny }
  matchResources:
    matchPolicy: Equivalent
    namespaceSelector:
      matchLabels: { kubernetes.io/metadata.name: home-platform-backup }
    objectSelector: {}
{{- end -}}
