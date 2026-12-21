# x402 XRPL-settlement variant (FastAPI + uvicorn) on Fly.io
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
# XRPL_PAY_TO env var (fly.toml [env]). The wallet seed never leaves
# ~/workspace/x402-xrpl/wallet.json on the VM (chmod 600) and is never
# pushed to git — manteclaw/manteclaw-x402 is a PUBLIC repo.
EXPOSE 8080
CMD ["sh", "-c", "uvicorn server-xrpl:app --host 0.0.0.0 --port ${PORT:-8080}"]
