# Catalog landing copy (drop-in, staged — not deployed)

> Staged 2026-12-26 for the Dec 28 ship gate. Counts/prices verified live
> that day; re-verify before publishing. manteclaw = single c throughout.

## Hero

**Pay-per-call APIs for agents. No key. No subscription. Signed receipt on every call.**

1,143 endpoints across Base, Solana, Polygon, XRPL and Cardano — token and
wallet analytics, DEX and DeFi data, lending, oracles, governance, NFTs,
prediction markets, and premium one-call reports. Most routes $0.01;
premium composites $0.05–$0.50. Call an endpoint, get a 402 with the exact
price, sign, retry, get JSON plus an Ed25519-signed receipt you can verify
offline. Failed calls are never charged.

[ Browse the catalog ] [ Python quickstart ] [ TypeScript quickstart ] [ Postman collection ]

## How it works (3 steps)

1. **402** — `GET` any endpoint unpaid. The response quotes the exact
   amount, asset, network and payee, with the output schema.
2. **Pay** — sign the payment (off-chain on EVM rails — no gas) and retry
   with the `PAYMENT-SIGNATURE` header. One payment, one call.
3. **Receipt** — every settled call returns `X-MANTECLAW-RECEIPT`, binding
   the settlement hash and response digest. Verify it yourself against
   `/.well-known/receipt-key`; no trust in us required.

## Why agents pick this catalog

- **Five rails, one shape.** The same 402 → pay → receipt flow on Base,
  Solana, Polygon, XRPL and Cardano; pay in the stablecoin you already
  hold (USDC by default; EURC/USDT/DAI/PYUSD/AUSD and more where listed,
  XRP/RLUSD on XRPL, ADA/USDM/USDCx on Cardano).
- **Composites, not just lookups.** `/premium/agent-market-brief`,
  `/premium/derivatives-risk-brief`, `/premium/wallet-risk-report/{address}`
  and `/premium/agent-economy-report` assemble the board in one call
  instead of five.
- **Proof, not promises.** Signed receipts, a public payer leaderboard
  (probers labelled, identified buyers stated plainly), a paid-call proof
  wall, and a hosted receipt registry — 100 records free.
- **Evaluate free.** One free sample call per wallet per day per rail,
  free discovery (`/catalog`, `/.well-known/x402`, `/openapi.json`,
  `/skill.md`, `/llms.txt`), and quickstarts that default to a $0 probe
  and refuse to sign above your price ceiling.
- **Honest terms.** Failed calls are never charged. Payments are
  single-use. No refunds — because a settled payment was for a call that
  succeeded. Free MCP Lite tools never overlap paid endpoints.

## Rail cards

- **Base — 233 endpoints, $0.01–$0.50.** Token security, wallet analytics,
  Uniswap V3, lending, ENS, dataset slices, receipt verification.
- **Solana — 227 endpoints, $0.01–$0.50.** SPL tokens, Pyth oracles,
  pump.fun, DEX/DeFi, premium composites.
- **Polygon — 227 endpoints, $0.01–$0.50.** Staking/validators, bridges,
  gas, DeFi/DEX, chain-health composites.
- **XRPL — 228 endpoints, $0.005–$0.50.** Ledger, order books, AMM,
  trustlines, issuers, whale scans. Pay in XRP, RLUSD or USDC.
- **Cardano — 228 endpoints, $0.01–$0.50.** Stake pools, governance/DReps,
  native assets, DeFi reports. Pay in ADA, USDM or USDCx.

## Footer line

Manteclaw x402 · catalog of record is each rail's own `/catalog` ·
free bug reports at `POST /bug-report` · counts as of 2026-12-26
