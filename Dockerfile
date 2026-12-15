FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY orkiestro/ orkiestro/
COPY sandbox/ sandbox/
COPY sql/ sql/
COPY web/ web/

# Render sets PORT; default for local docker run.
CMD ["sh", "-c", "uvicorn orkiestro.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
