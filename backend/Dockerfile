# One image for the API and the ingestion worker (docker-compose.yml picks the command).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Run as a non-root user. The volume mount points are created here so a fresh named volume
# takes this ownership and the app can write its uploads and the model log.
RUN useradd --system --uid 10001 --home-dir /app viva \
    && mkdir -p /data/uploads /data/model-log \
    && chown -R viva:viva /data
USER viva

EXPOSE 8000
# Migrations first: on a fresh database the API would otherwise start with no tables.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'"]
