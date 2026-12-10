FROM --platform=$BUILDPLATFORM golang:1.24.8-bookworm AS build

ARG MC_VERSION=RELEASE.2025-08-13T08-35-41Z
ARG TARGETOS
ARG TARGETARCH
RUN CGO_ENABLED=0 GOOS=${TARGETOS} GOARCH=${TARGETARCH} go install github.com/minio/mc@${MC_VERSION} \
    && if [ -f /go/bin/mc ]; then cp /go/bin/mc /tmp/mc; else cp "/go/bin/${TARGETOS}_${TARGETARCH}/mc" /tmp/mc; fi \
    && cp "$(find /go/pkg/mod/github.com/minio -path '/go/pkg/mod/github.com/minio/mc@*/LICENSE' -type f -print -quit)" /tmp/MC-LICENSE

FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /tmp/mc /usr/local/bin/mc
COPY --from=build /tmp/MC-LICENSE /licenses/MC-LICENSE

LABEL org.opencontainers.image.source="https://github.com/minio/mc" \
      org.opencontainers.image.licenses="AGPL-3.0-only"
ENTRYPOINT ["/usr/local/bin/mc"]
