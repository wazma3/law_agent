FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APP_HOST=0.0.0.0 APP_DATABASE_PATH=/data/juli.db
WORKDIR /app
COPY server.py agents.py retrieval.py index.html ./
COPY app/*.py ./app/
COPY data/corpus.json data/采购合同示例.txt ./data/
RUN useradd --system --uid 10001 appuser && mkdir /data && chown appuser /data
USER appuser
EXPOSE 8765
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import http.client as h; c=h.HTTPConnection('127.0.0.1',8765,timeout=2); c.request('GET','/api/health'); raise SystemExit(c.getresponse().status!=200)"
CMD ["python", "-m", "app"]
