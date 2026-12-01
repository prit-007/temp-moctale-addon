FROM python:3.12-slim

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY addon.py api_client.py cache_store.py poster.py ./

ENV PUBLIC_URL=http://127.0.0.1:7000
ENV CACHE_PATH=/app/data/cache.sqlite3
EXPOSE 7000

CMD ["uvicorn", "addon:app", "--host", "0.0.0.0", "--port", "7000"]
