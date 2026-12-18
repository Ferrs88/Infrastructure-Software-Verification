FROM eclipse-temurin:21-jre
RUN apt-get update && apt-get install -y --no-install-recommends python3 curl && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /opt/tla /opt/verifier-tests /workspace /job
ARG VERIFIER_VERSION=dev
RUN if [ "$VERIFIER_VERSION" = "dev" ]; then release=latest/download; else release="download/v$VERIFIER_VERSION"; fi && \
    curl -fLsS "https://github.com/tlaplus/tlaplus/releases/$release/tla2tools.jar" -o /opt/tla/tla2tools.jar
COPY run.py /run.py
COPY parameters.py /parameters.py
COPY tests/ /opt/verifier-tests/
ENTRYPOINT ["python3", "/run.py"]