FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DB_PATH=/app/data/kcex_agent.db HOST=0.0.0.0 PORT=8080
WORKDIR /app
COPY requirements.txt requirements-optional.txt ./
RUN pip install --no-cache-dir -r requirements.txt PySocks
COPY kcex_agent ./kcex_agent
RUN mkdir -p /app/data
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=10s CMD python -m kcex_agent.healthcheck || exit 1
CMD ["python", "-m", "kcex_agent"]
