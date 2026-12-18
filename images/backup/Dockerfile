FROM debian:13-slim

# Use Debian security updates for PostgreSQL 17 clients and the S3 SDK.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates postgresql-client-17 python3-boto3 \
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
