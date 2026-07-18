FROM registry.k8s.io/kubectl:v1.32.3 AS kubectl

FROM busybox:1.37.0

# The upstream kubectl image is shell-less. The platform's short-lived
# onboarding Jobs need both the pinned kubectl binary and POSIX shell tools.
COPY --from=kubectl /bin/kubectl /usr/local/bin/kubectl
