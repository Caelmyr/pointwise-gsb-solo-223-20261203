ARG FLIPLEAF_BASE=python:3.11-slim
FROM ${FLIPLEAF_BASE}
WORKDIR /bench
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 FLIPLEAF_DATA=/data FLIPLEAF_HOST=0.0.0.0 FLIPLEAF_HTTP=8080
COPY requirements.txt .
RUN python -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: -r requirements.txt && python -m pip check
COPY flipleaf flipleaf
COPY web web
EXPOSE 8080
CMD ["python","-m","flipleaf"]
