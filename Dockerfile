# hulansiao web app and CLI in a container.
#
#   docker build -t hulansiao .
#   docker run --rm -p 127.0.0.1:8790:8790 -v hulansiao-data:/data hulansiao
#   docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/work" -w /work \
#       hulansiao check deck.pptx -o hulansiao-out
#
# The web app has no login: publish the port on 127.0.0.1 only. Inside the container it must
# listen on 0.0.0.0 to be reachable through the published port, hence --allow-remote.
# The CLI runs as your own user (--user) so that it can read the deck and write the reports in
# the mounted directory. That user cannot write /data, so these runs keep no audit history and
# say so in a note.

ARG PYTHON_IMAGE=python:3.12-slim

FROM ${PYTHON_IMAGE} AS build
RUN pip install --no-cache-dir uv==0.13.6
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
# Wheel plus a hash-pinned requirements file exported from uv.lock (runtime dependencies only).
RUN uv build --wheel --out-dir /dist \
    && uv export --frozen --no-dev --no-emit-project --format requirements-txt \
       --output-file /dist/requirements.txt

FROM ${PYTHON_IMAGE}
# Noto Sans CJK lets the share card render Chinese text. git, with the CA certificates for
# https, clones the repositories audited by URL.
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-cjk git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /dist /tmp/dist
RUN pip install --no-cache-dir --require-hashes --requirement /tmp/dist/requirements.txt \
    && pip install --no-cache-dir --no-deps /tmp/dist/*.whl \
    && rm -rf /tmp/dist
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin hulansiao \
    && mkdir /data \
    && chown hulansiao /data
ENV HULANSIAO_HOME=/data \
    ORT_DISABLE_TELEMETRY=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
VOLUME ["/data"]
USER hulansiao
WORKDIR /home/hulansiao
EXPOSE 8790
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=2s --retries=3 \
    CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8790/api/health', timeout=4)"]
ENTRYPOINT ["hulansiao"]
CMD ["serve", "--host", "0.0.0.0", "--allow-remote"]
