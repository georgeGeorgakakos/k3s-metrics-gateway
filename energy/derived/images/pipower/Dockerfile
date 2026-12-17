# pipower (PiEnergyMetrics_estimator) for every Raspberry Pi node of a k3s cluster.
# Built and pushed by .github/workflows/release.yml as ghcr.io/<owner>/pipower:<version> (linux/arm64, linux/amd64).
# CI builds it for linux/amd64 and runs it against the fake vcgencmd and fixtures of the pipower repository.
# Local build:
#   docker buildx build --platform linux/arm64 -t pipower:dev energy/derived/images/pipower
# pipower is installed from https://github.com/georgeGeorgakakos/PiEnergyMetrics_estimator at a pinned commit
# (MIT, no runtime dependencies); its source tree stays in /opt/pipower-src (tests/bin/vcgencmd and
# tests/fixtures are used by CI). vcgencmd is the host's, run through chroot (vcgencmd-host).
FROM python:3.12-slim
ARG PIPOWER_REPO=https://github.com/georgeGeorgakakos/PiEnergyMetrics_estimator.git
ARG PIPOWER_REF=1201d1e433e7e017e33b37b07f0c3220a54ede5b
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
 && git init -q /opt/pipower-src && cd /opt/pipower-src \
 && git remote add origin "${PIPOWER_REPO}" && git fetch -q --depth 1 origin "${PIPOWER_REF}" \
 && git checkout -q FETCH_HEAD && rm -rf .git Papers Datasets \
 && pip install --no-cache-dir /opt/pipower-src pyyaml==6.0.3 \
 && apt-get purge -y git && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*
COPY vcgencmd-host /usr/local/bin/vcgencmd-host
COPY pipower_textfile.py /opt/swch/pipower_textfile.py
RUN chmod 0555 /usr/local/bin/vcgencmd-host /opt/swch/pipower_textfile.py
ENV PIPOWER_COMMIT=${PIPOWER_REF} PIPOWER_VCGENCMD=/usr/local/bin/vcgencmd-host PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "-I", "/opt/swch/pipower_textfile.py"]
