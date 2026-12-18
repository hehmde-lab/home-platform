FROM debian:13-slim

# Include security updates for packages already installed by the slim base.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates postgresql-client-17 python3-boto3 \
        libc-bin libc6 libzstd1 login.defs passwd \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 65532 exporter \
    && useradd --uid 65532 --gid 65532 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin exporter

ENV AWS_EC2_METADATA_DISABLED=true PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY --chmod=0444 export.py /app/export.py
USER 65532:65532

RUN --network=none /usr/bin/python3 -c "import boto3; compile(open('export.py', 'rb').read(), 'export.py', 'exec')" \
    && pg_dump --version && pg_dumpall --version && pg_restore --version && psql --version \
    && sleep 0

ENTRYPOINT ["/usr/bin/python3", "/app/export.py"]
