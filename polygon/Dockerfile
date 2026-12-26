# fly-replay stub image for a legacy per-rail x402 app.
# Tiny on purpose: stdlib only, no rail code, no dependencies.
FROM python:3.12-slim
WORKDIR /app
COPY server.py ./
EXPOSE 8080
CMD ["python", "server.py"]
