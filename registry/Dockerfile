FROM python:3.12-slim
WORKDIR /app
COPY registry_server.py /app/registry_server.py
ENV PORT=8080 REGISTRY_DB=/data/registry.sqlite3
EXPOSE 8080
CMD ["python", "registry_server.py"]
