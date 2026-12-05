FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
COPY pyproject.toml ./
COPY rustore_catalog ./rustore_catalog
RUN pip install .
EXPOSE 8000
CMD ["python", "-m", "rustore_catalog", "serve", "--port", "8000"]
