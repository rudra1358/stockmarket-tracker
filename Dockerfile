# Container image: used by Hugging Face Spaces (free) and any Docker host.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=7860 \
    COOKIE_SECURE=true

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend ./backend
COPY frontend ./frontend

# Spaces run the container as uid 1000; data/ holds the SQLite file, logs and caches
RUN useradd -m -u 1000 user && mkdir -p /app/data && chown -R user:user /app/data
USER user

EXPOSE 7860
CMD ["python", "-m", "backend.app"]
