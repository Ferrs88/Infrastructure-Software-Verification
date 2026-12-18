ARG VERIFIER_VERSION=0.58.3
FROM ghcr.io/apalache-mc/apalache:v${VERIFIER_VERSION}
USER root
RUN if command -v apt-get >/dev/null; then \
    apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*; \
    elif command -v apk >/dev/null; then \
    apk add --no-cache python3; \
    else \
    echo "No supported package manager to install Python"; exit 1; \
    fi
RUN mkdir -p /workspace /job /opt/verifier-tests && test -x /opt/apalache/bin/apalache-mc
COPY run.py /run.py
COPY parameters.py /parameters.py
COPY tests/ /opt/verifier-tests/
ENTRYPOINT ["python3", "/run.py"]