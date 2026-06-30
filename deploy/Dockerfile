FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY dynamic_lexicon dynamic_lexicon
COPY scripts scripts
COPY config config

RUN mkdir -p /app/runtime

EXPOSE 8000

CMD ["python", "-m", "dynamic_lexicon.cli", "--db", "/app/runtime/dynamic_lexicon.db", "--releases-dir", "/app/runtime/releases", "--config", "/app/config/dynamic_lexicon.json", "serve", "--host", "0.0.0.0", "--port", "8000"]
