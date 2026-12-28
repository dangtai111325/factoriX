# One appliance image: the web build, PostgreSQL 17, Center and the acquisition worker; the console serves :8080.
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS web
WORKDIR /src
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci --no-audit --no-fund \
    && mkdir -p /build-inventory \
    && node --version > /build-inventory/node.txt \
    && npm --version > /build-inventory/npm.txt \
    && sha256sum package-lock.json > /build-inventory/node-lock.sha256
COPY apps/web/ ./
RUN npm run build

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
    && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc | gpg --dearmor -o /usr/share/keyrings/postgresql.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/postgresql.gpg] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-17=17.12-1.pgdg12+1 \
    && rm -rf /var/lib/apt/lists/* /etc/ssl/private/ssl-cert-snakeoil.key /etc/ssl/certs/ssl-cert-snakeoil.pem
COPY infrastructure/docker/appliance-linux-amd64.lock /tmp/appliance.lock
# Pin the installer independently of the Python base image. The application
# does not install packages at runtime.
RUN printf '%s\n' 'pip==26.3.1 --hash=sha256:5a08f47025d7d2502ca1434017098ba9ad26ab253cbfde8065aa4accc0d22afb' > /tmp/pip.txt \
    && python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/pip.txt \
    && python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/appliance.lock \
    && python -m pip check \
    && python -m pip uninstall -y pip \
    && mkdir -p /usr/local/share/factorix-build \
    && cd /usr/local/share/factorix-build \
    && LC_ALL=C dpkg-query -W > os-packages.tsv \
    && python --version > python.txt \
    && python -c 'from importlib.metadata import distributions; print("\n".join(sorted(d.name+"=="+d.version for d in distributions())))' > python-packages.txt \
    && mv /tmp/appliance.lock ./appliance-linux-amd64.lock \
    && rm /tmp/pip.txt
COPY --from=web /build-inventory/ /usr/local/share/factorix-build/
WORKDIR /opt/factorix
COPY apps/center/src /opt/factorix/apps/center/src
COPY apps/center/migrations /opt/factorix/apps/center/migrations
COPY apps/center/alembic.ini /opt/factorix/apps/center/alembic.ini
COPY apps/center/pyproject.toml /opt/factorix/apps/center/pyproject.toml
COPY apps/acquisition/src /opt/factorix/apps/acquisition/src
COPY apps/acquisition/pyproject.toml /opt/factorix/apps/acquisition/pyproject.toml
COPY apps/shared/src /opt/factorix/apps/shared/src
COPY infrastructure/postgres /opt/factorix/infrastructure/postgres
# Keep host-only utilities out even when the context is a Git archive.
COPY infrastructure/docker/entrypoint.sh infrastructure/docker/backup.sh \
     infrastructure/docker/bootstrap_db.py infrastructure/docker/provision_managed_db.py \
     infrastructure/docker/serve.py /opt/factorix/infrastructure/docker/
COPY --from=web /src/dist /opt/factorix/apps/web/dist
RUN sed -i 's/\r$//' /opt/factorix/infrastructure/docker/entrypoint.sh /opt/factorix/infrastructure/docker/backup.sh \
    && chmod +x /opt/factorix/infrastructure/docker/entrypoint.sh /opt/factorix/infrastructure/docker/backup.sh
ENV PATH="/usr/lib/postgresql/17/bin:${PATH}" \
    LANG=C.UTF-8 \
    PYTHONPATH=/opt/factorix/apps/center/src:/opt/factorix/apps/acquisition/src:/opt/factorix/apps/shared/src \
    FACTORIX_WEB_DIST=/opt/factorix/apps/web/dist \
    FACTORIX_APPLIANCE=true \
    FACTORIX_DATA_DIR=/data \
    FACTORIX_COLLECTOR_MODE=acquisition \
    FACTORIX_ACQUISITION_DIR=/data/acquisition \
    FACTORIX_SCHEMA_SQL=/opt/factorix/infrastructure/postgres/001_schema.sql
EXPOSE 8080 8443
VOLUME ["/data"]
ENTRYPOINT ["/opt/factorix/infrastructure/docker/entrypoint.sh"]

ARG FACTORIX_VERSION=dev
ARG FACTORIX_COMMIT=unknown
ARG FACTORIX_BUILD_DATE=unknown
LABEL org.opencontainers.image.title="FactoriX" \
      org.opencontainers.image.version="${FACTORIX_VERSION}" \
      org.opencontainers.image.revision="${FACTORIX_COMMIT}" \
      org.opencontainers.image.created="${FACTORIX_BUILD_DATE}" \
      com.factorix.product="FactoriX"
ENV FACTORIX_RELEASE_VERSION="${FACTORIX_VERSION}" \
    FACTORIX_RELEASE_COMMIT="${FACTORIX_COMMIT}"
