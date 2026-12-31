FROM python:3.12-slim

# System libs required by OpenCV headless / ReportLab / Pillow
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 libsm6 libxext6 libxrender1 libgl1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn "psycopg[binary]>=3.1"

COPY . .

ENV PORT=8080
ENV EDUNEXA_HTTPS=1
ENV EDUNEXA_DEMO_HINTS=0

CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT:-8080} --workers 1 --threads 8 --timeout 120 app:app"]
