# LedgerLens - container image for Render, Railway, Fly.io or any Docker host.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    STORAGE_DIR=/data

WORKDIR /app

# libgl/libglib are needed by opencv and pymupdf's rendering path
RUN apt-get update && apt-get install -y --no-install-recommends \
      libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Generate the invoice corpus at build time so the demo samples are present.
RUN python tools/generate_invoices.py && mkdir -p /data

EXPOSE 8000
CMD ["sh", "-c", "python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
