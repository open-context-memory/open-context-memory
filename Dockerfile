FROM python:3.12-slim
WORKDIR /app
ENV MEMORY_DB=/data/memory.db PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt && mkdir -p /data && chown 10001:10001 /data
COPY ui ./ui
COPY schema_classifier.py schema_registry.py context_builder.py memory_schema.py models.py enrichment.py ocm.py demo.py device_login.py memory_browser.py identity.py migration.py schema.surql oauth_service.py accounts.py auth.py common.py documents.py engine.py jobs.py service.py store.py transport.py ./
RUN ln -s /app/ocm.py /usr/local/bin/ocm
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=3 \
    CMD ["python","-c","import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/v1/health',timeout=3)"]
CMD ["uvicorn","service:app","--host","0.0.0.0","--port","8080","--no-proxy-headers"]
