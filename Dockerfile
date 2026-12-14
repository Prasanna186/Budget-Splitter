FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .
ENV EXPENSE_SPLITTER_TRANSPORT=streamable-http \
    EXPENSE_SPLITTER_HOST=0.0.0.0 \
    EXPENSE_SPLITTER_PORT=8000 \
    EXPENSE_SPLITTER_DB=/data/trips.sqlite3
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; port=os.environ.get('PORT') or os.environ.get('EXPENSE_SPLITTER_PORT','8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=3)"
CMD ["python", "-m", "expense_splitter.server"]

