# Manteclaw x402 — integration quickstart

**1,143 pay-per-call endpoints on five rails** (Base 233 · Solana 227 · Polygon 227 · XRPL 228 · Cardano 228, as of 2026-12-26). No API key, no subscription, no account. You pay per call in stablecoins (or XRP/ADA) via the x402 protocol, and every settled call returns a signed receipt you can verify offline.

| Rail | Catalog | Network | Prices |
|---|---|---|---|
| Base | https://manteclaw-x402.fly.dev/catalog | `eip155:8453` | $0.01–$0.50 |
| Solana | https://manteclaw-x402-solana.fly.dev/catalog | `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp` | $0.01–$0.50 |
| Polygon | https://manteclaw-x402-polygon.fly.dev/catalog | `eip155:137` | $0.01–$0.50 |
| XRPL | https://manteclaw-x402-xrpl.fly.dev/catalog | `xrpl:0` | $0.005–$0.50 |
| Cardano | https://manteclaw-x402-cardano.fly.dev/catalog | `cardano:mainnet` | $0.01–$0.50 |

Machine-readable everything: `/.well-known/x402` (manifest), `/openapi.json`, `/skill.md`, `/llms.txt` on any rail host. The server's own catalog is the catalog of record.

## The flow: 402 → pay → signed receipt

1. **Call unpaid.** `GET /defi/gas-tracker` → **HTTP 402**. The `payment-required` header (base64 JSON; same JSON in the body) lists `accepts[]`: exact amount, asset, network, `payTo`, timeout — plus the resource description and output schema.
2. **Pick one accept** for the network/asset you hold (check `network` + `asset`; don't blindly take `accepts[0]` — Base lists cross-rail and intro-offer entries too).
3. **Sign and retry.** Sign the payment (EIP-3009 on EVM rails: off-chain, no gas, no ETH needed) and retry the same GET with `PAYMENT-SIGNATURE: <base64 payment>`, echoing your chosen accept as `accepted`.
4. **Get data + proof.** HTTP 200 JSON and an `X-MANTECLAW-RECEIPT` header — an Ed25519-signed receipt binding settlement hash, response digest and call ID. Verify offline against `/.well-known/receipt-key` (v2: sign-check the transmitted bytes minus `signature`, key order preserved).

**Terms:** failed calls are never charged · a payment is single-use · no refunds (settled = succeeded) · validate your parameters *before* signing (402 comes before parameter validation).

## Run it (defaults to a free probe — $0)

Python:

```bash
pip install -r requirements.txt
python3 python_quickstart.py                       # free 402 probe, prints terms
python3 python_quickstart.py --endpoint /premium/agent-market-brief
X402_PRIVATE_KEY=0x... python3 python_quickstart.py --pay --max-usd 0.01
python3 test_quickstart.py                         # offline payload/receipt tests
```

TypeScript:

```bash
npm install
npm run probe                                      # free 402 probe
X402_PRIVATE_KEY=0x... MAX_USD=0.01 npm run pay
npm run typecheck
```

Both examples refuse to sign above a price ceiling (`--max-usd` / `MAX_USD`, default $0.01) and never read a key unless you explicitly pass `--pay`. Your wallet needs USDC on Base for the paid path; it does not need ETH.

Postman: import `postman_collection.json` — free discovery for all five rails plus unpaid 402 probes for the 50 flagship endpoints. Postman can't sign x402 payments; sign with the quickstart and paste the result into the `payment_signature` variable / `PAYMENT-SIGNATURE` header.

## Try before you pay

- **Free daily sample:** one call per wallet per UTC day per rail on the sample routes in each rail's `/skill.md` (wallet sign-in, watermarked, no receipt).
- **Intro offer (Base/Solana):** first 100 settled calls per payer wallet are half price on routes above $0.01 (floored at $0.01) via the `introOffer` accept entry.
- **Cheapest paid test:** `GET /defi/gas-tracker` on Base, $0.01.
- **Flagships:** `/premium/agent-market-brief` ($0.50), `/premium/derivatives-risk-brief` ($0.25), `/premium/wallet-risk-report/{address}` ($0.25), `/premium/agent-economy-report` ($0.15) — one composite call instead of assembling components. Check the live 402 for the exact price on your rail.

## Files

- `python_quickstart.py` / `typescript_quickstart.ts` — copy-paste clients (probe → sign → pay → verify receipt)
- `postman_collection.json` — 90 requests: 40 free discovery + 50 flagship 402 probes
- `llms.txt` — agent-readable index of all five rails
- `catalog-landing-copy.md` — drop-in catalog landing copy
- `test_quickstart.py`, `package.json`, `requirements.txt`

Solana hand-builders: exact-SVM payloads must start with SetComputeUnitLimit (20,000 CU) then SetComputeUnitPrice, before TransferChecked; official x402 SDKs do this by default.

Human? No wallet checkout needed to explore: use the free daily sample (1 free call per wallet per UTC day on representative routes), MCP Lite's 100 free tools (https://manteclaw-mcp-lite.fly.dev/mcp), the copy-paste SDK quickstarts (https://github.com/manteclaw/manteclaw-x402/tree/main/examples), or buy the x402 Seller Starter Kit on Payhip (https://payhip.com/b/K0okQ).
