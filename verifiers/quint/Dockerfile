FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates openjdk-17-jre-headless curl && rm -rf /var/lib/apt/lists/*
ARG VERIFIER_VERSION=0.32.0
RUN npm install -g "@informalsystems/quint@${VERIFIER_VERSION}" && quint --version
RUN mkdir -p /opt/tla /opt/verifier-tests /workspace /job
RUN curl -fLsS https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar -o /opt/tla/tla2tools.jar
COPY run.py /run.py
COPY tests/ /opt/verifier-tests/
ENTRYPOINT ["python3", "/run.py"]