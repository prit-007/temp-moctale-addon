FROM python:3.12-slim

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY addon.py api_client.py cache_store.py poster.py ./
COPY assets ./assets

ENV CACHE_PATH=/app/data/cache.sqlite3
EXPOSE 7000

CMD ["sh", "-c", "uvicorn addon:app --host 0.0.0.0 --port ${PORT:-7000}"]
