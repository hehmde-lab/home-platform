{{- define "application.manualCronJobs" -}}
{{- $jobs := list -}}
{{- range $component, $values := .Values.components -}}
{{- if and (kindIs "map" $values.cronJob) (eq (toJson $values.cronJob.allowManualRun) "true") -}}
{{- $jobs = append $jobs (printf "%s-%s" $.Release.Name $component) -}}
{{- end -}}
{{- end -}}
{{- toYaml $jobs -}}
{{- end -}}

{{/* The binding always selects one named CronJob from this release. The
     application pod guard separately rejects missing or unapproved names. */}}
{{- define "application.manualJobPolicy" -}}
{{- $name := printf "%s-manual-run" .job }}
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: { name: {{ $name }} }
spec:
  failurePolicy: Fail
  paramKind: { apiVersion: batch/v1, kind: CronJob }
  matchConstraints:
    resourceRules:
      - { apiGroups: [batch], apiVersions: [v1], operations: [CREATE], resources: [jobs] }
  matchConditions:
    - name: atlas-runner
      expression: "request.userInfo.username == 'system:serviceaccount:platform:platform-atlas-runner'"
  validations:
    - expression: >-
        params.metadata.annotations['home-platform.hehmde.dev/manual-run'] == 'true' &&
        !params.spec.suspend &&
        object.metadata.name.matches('^atlas-[a-f0-9]{32}$') &&
        !has(object.metadata.generateName) && object.metadata.labels.size() == 2 &&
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
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata: { name: {{ $name }} }
spec:
  policyName: {{ $name }}
  validationActions: [Deny]
  paramRef: { name: {{ .job }}, namespace: {{ .namespace }}, parameterNotFoundAction: Deny }
  matchResources:
    matchPolicy: Equivalent
    namespaceSelector:
      matchLabels: { kubernetes.io/metadata.name: {{ .namespace }} }
    objectSelector:
      matchLabels: { home-platform.hehmde.dev/manual-cronjob: {{ .job }} }
{{- end -}}
