FROM python:3.12-slim
RUN mkdir -p /workspace /job /opt/verifier-tests
COPY run.py /run.py
COPY tests/ /opt/verifier-tests/
ENTRYPOINT ["python3", "/run.py"]