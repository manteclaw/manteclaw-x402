# Manteclaw x402 API Service (v5)

Pay-per-call API service for AI agents and apps, on Base via the x402 protocol. No API keys, no subscriptions — every call is priced in USDC and paid per request.

- **Live service:** https://manteclaw-x402.fly.dev
- **Public catalog (pay from the page):** https://manteclaw-x402.fly.dev/catalog
- **Machine-readable catalog:** https://manteclaw-x402.fly.dev/.well-known/agent-catalog.json
- **x402 discovery file:** https://manteclaw-x402.fly.dev/.well-known/x402.json
- **Listed on PayAPI Market:** https://payapi.market
- **Integration quickstarts (Python/TypeScript/Postman, 1,143 endpoints, five rails):** https://github.com/manteclaw/manteclaw-x402/tree/main/examples

## What it is

223 endpoints (222 paid + free `/health`): token prices and security checks, wallet analytics, DEX pairs and Uniswap V3 pools, DeFi yields and TVL, blocks and transactions, NFTs, ENS, on-chain utilities, plus lending (Aave/Compound/Morpho), stablecoins, Chainlink oracles, governance, memecoins, and prediction markets. All data comes from live sources (Base RPC, Dexscreener, DeFiLlama, CoinGecko, ENS) — no stubs, no fake data.

Prices: $0.01–$0.25 USDC per call (standard routes $0.01–$0.02, premium composites $0.10–$0.25). Payments go to `0xea0aad6dfa33d6ea4aec842c24d2015e3a4b3175` on Base (chain 8453, USDC `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`).

## How to call an endpoint

Unpaid calls return HTTP 402 with the payment terms in the `payment-required` header (x402 v2, `exact` scheme). Sign an EIP-3009 `transferWithAuthorization` with your wallet (off-chain, no gas) and retry with the signature in the `X-PAYMENT` header. Payment is valid for 300 seconds.

Cheapest test call: `GET /mcp/status` ($0.01). Full how-to with TypeScript and Python examples: see `HOW-TO-CALL.md` in this repo.

Free endpoints (no payment): `GET /` (landing page), `GET /health`, `GET /catalog`, `GET /.well-known/*`.

## Running it yourself

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python server-v5.py
```

Health check (no payment needed):

```bash
curl http://localhost:4020/health
```

## Deploy

Deploys go through GitHub Actions (`.github/workflows/deploy.yml`) to Fly.io (`flyctl deploy --remote-only`). The Dockerfile lists every file the image ships explicitly — add a `COPY` line for any new file, or it will not be in the container.

<!-- deploy trigger 2026-12-10: redeploy HEAD so the Base app runs the current main (token safety freshness stamp) after the 04:25 UTC deploy races -->

## Receipt verification API (Dec 21, 2026)

Every settled call returns a signed receipt (`X-MANTECLAW-RECEIPT` header; public key at `/.well-known/receipt-key`). Two paid endpoints verify them:

- `GET /receipts/verify?receipt=<base64 header value, URL-encoded>` — $0.01. Stateless verification of a Manteclaw-format Ed25519 receipt from any issuer: strict-parse gate, optional response/request/payment digest recomputation (`response_body_b64`, `payment_header`, `request_method`+`request_path`+`request_query`+`request_body_b64`), then signature check against a caller-supplied `public_key` (base64 or hex) or Manteclaw's published key by default. Does not check replay or settlement. The reference verifier and test vectors are public and free (github.com/manteclaw/x402-receipt-test-vectors) — this endpoint is hosted convenience.
- `GET /receipts/status/{call_id}` — $0.02. Registry-backed settlement status for Manteclaw-issued receipts: settled or not, rail/network/resource, amount/asset, settlement hash/time, sync status. Payer identity is never returned; the stored receipt itself stays behind payer-authenticated `GET /receipt`.

An invalid receipt or unknown `call_id` is a successful verdict (HTTP 200), not a failed call. Failed calls are never charged, a payment can be used once only, and every settled call comes with a signed receipt; because failed calls are not charged there are no refunds.
