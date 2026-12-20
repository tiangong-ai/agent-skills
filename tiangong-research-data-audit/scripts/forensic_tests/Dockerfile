FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
WORKDIR /audit
COPY scripts/forensic/requirements.lock /tmp/requirements.lock
RUN python -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/requirements.lock
COPY scripts/ scripts/
COPY references/ references/
COPY assets/ assets/
COPY SKILL.md SKILL.md
COPY agents/ agents/
USER 1000:1000
ENV PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
CMD ["python","-m","unittest","discover","-s","scripts/forensic_tests","-v"]
