# Obraz s Chromiem pro Playwright (Ubuntu 24.04, Python 3.12).
# Verze obrazu musí odpovídat verzi balíčku playwright v requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.66.0-noble

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY scrobbler ./scrobbler

ENV SCROBBLER_DATA=/data \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Prague
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz')"
CMD ["python", "-m", "scrobbler", "serve", "--host", "0.0.0.0", "--port", "8765"]
