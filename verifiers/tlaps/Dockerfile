FROM python:3.12-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates libgmp10 libstdc++6 procps && rm -rf /var/lib/apt/lists/*
ARG TLAPS_SHA256
RUN curl -fLsS https://github.com/tlaplus/tlapm/releases/download/1.6.0-pre/tlapm-1.6.0-pre-x86_64-linux-gnu.tar.gz -o /tmp/tlapm.tgz && \
    if [ -n "$TLAPS_SHA256" ]; then echo "$TLAPS_SHA256  /tmp/tlapm.tgz" | sha256sum -c -; fi && \
    mkdir -p /opt && tar -xzf /tmp/tlapm.tgz -C /opt && rm /tmp/tlapm.tgz && \
    /opt/tlapm/bin/tlapm --version
ENV PATH="/opt/tlapm/bin:${PATH}"
RUN mkdir -p /workspace /job /opt/verifier-tests
COPY run.py /run.py
COPY parameters.py /parameters.py
COPY common.py /common.py
COPY tests/ /opt/verifier-tests/
ENTRYPOINT ["python3", "/run.py"]