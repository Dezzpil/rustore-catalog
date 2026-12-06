# Собранный фронтенд нужен внутри python-образа: layout каталога повторяем,
# потому что vite пишет в ../rustore_catalog/web/dist.
FROM node:22-slim AS web
WORKDIR /build
COPY frontend ./frontend
COPY rustore_catalog ./rustore_catalog
RUN cd frontend && npm ci && npm run build

FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
COPY pyproject.toml ./
COPY --from=web /build/rustore_catalog ./rustore_catalog
RUN pip install .
EXPOSE 8000
CMD ["python", "-m", "rustore_catalog", "serve", "--host", "0.0.0.0", "--port", "8000"]
