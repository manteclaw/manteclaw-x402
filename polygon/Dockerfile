# x402 Polygon variant (FastAPI + uvicorn) on Fly.io
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY output_schemas.json ./
# 402 Index domain-claim verification hash (served at
# /.well-known/402index-verify.txt by the server).
COPY 402index-verify.txt ./
# NO wallet.json in the image: the payTo address comes from the
# POLYGON_PAY_TO env var (fly.toml [env]). The merchant wallet key
# never leaves ~/workspace/x402-polygon/wallet.json on the VM
# (chmod 600) and is never pushed to git — manteclaw/manteclaw-x402
# is a PUBLIC repo. The server never needs the key (receiving only).
EXPOSE 8080
CMD ["sh", "-c", "uvicorn server-polygon:app --host 0.0.0.0 --port ${PORT:-8080}"]
