FROM --platform=$BUILDPLATFORM golang:1.24.8-bookworm AS build

ARG MINIO_VERSION=RELEASE.2025-10-15T17-29-55Z
ARG TARGETOS
ARG TARGETARCH
RUN CGO_ENABLED=0 GOOS=${TARGETOS} GOARCH=${TARGETARCH} go install github.com/minio/minio@${MINIO_VERSION} \
    && if [ -f /go/bin/minio ]; then cp /go/bin/minio /tmp/minio; else cp "/go/bin/${TARGETOS}_${TARGETARCH}/minio" /tmp/minio; fi \
    && cp "$(find /go/pkg/mod/github.com/minio -path '/go/pkg/mod/github.com/minio/minio@*/LICENSE' -type f -print -quit)" /tmp/MINIO-LICENSE

FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /tmp/minio /usr/local/bin/minio
COPY --from=build /tmp/MINIO-LICENSE /licenses/MINIO-LICENSE

LABEL org.opencontainers.image.source="https://github.com/minio/minio" \
      org.opencontainers.image.licenses="AGPL-3.0-only"

EXPOSE 9000 9001
ENTRYPOINT ["/usr/local/bin/minio"]
CMD ["server", "/data", "--console-address", ":9001"]
