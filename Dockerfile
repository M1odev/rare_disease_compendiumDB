FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RDC_ENV=production \
    RDC_HOST=0.0.0.0 \
    RDC_PORT=8001

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 --create-home appuser

COPY --chown=appuser:appuser webapp.py main.py scrape.py ./
COPY --chown=appuser:appuser templates/ ./templates/
COPY --chown=appuser:appuser images/ ./images/
RUN mkdir -p /data && chown appuser:appuser /data

USER appuser
EXPOSE 8001
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/healthz', timeout=3)"
CMD ["python", "webapp.py", "--host", "0.0.0.0", "--port", "8001"]
