# Cardano x402 — Phase 1 Research

Researched Dec 10, 2026. Verdict: **BUILD** — the Cardano Foundation's hosted
facilitator is live on mainnet, free, unauthenticated, usable by any
third-party seller with no registration, and an official Python SDK scheme
exists. Nothing found blocks a seller deployment.

## Facilitator (primary source: Cardano Foundation)

- **Mainnet URL:** `https://x402.mainnet.cardanofoundation.org`
  (preprod: `https://x402.preprod.cardanofoundation.org`)
- **Live check (Dec 10, 2026):** `GET /supported` → HTTP 200:
  ```json
  {"kinds":[{"x402Version":2,"scheme":"exact","network":"cardano:mainnet",
    "extra":{"assetTransferMethods":["default","masumi","script"],
             "areFeesSponsored":false,
             "l1Confirmations":{"minimum":0,"maximum":20}}}],
   "extensions":[],"signers":{"cardano:*":[]}}
  ```
  Saved verbatim at `research/supported-mainnet.json`.
- **Endpoints:** `POST /verify`, `POST /settle`, `GET /supported`,
  `GET /health`, `GET /actuator/health`. No auth, no rate limiting, no
  seller registration or allowlist (facilitator `docs/api.md`).
- **Fee model:** free. The facilitator never holds funds and needs no wallet
  of its own; the buyer builds/signs the whole transaction and pays the
  Cardano network fee (`areFeesSponsored: false`). Seller receives the full
  price.
- **Settlement:** `/settle` verifies, submits once, waits for
  `extra.confirmationPolicy.l1Confirmations` (default **1**, allowed 0–20;
  seller chooses per route). A `settlement_pending` result carries the tx
  hash and is reconciled by retrying the identical payload — the SDK's
  resource server retries once automatically. Block time ~20s, so a settled
  response typically takes ~20–40s. Facilitator HTTP client default timeout
  in the Python SDK is 90s.
- **Source:** open source, `github.com/cardano-foundation/cardano-x402-facilitator`
  (API reference `docs/api.md`, verification rules `docs/verification.md`).
  Blog: https://cardanofoundation.org/blog/how-to-add-cardano-x402-api

## Protocol mechanics (Cardano `exact` scheme, x402 v2)

- Network identifier: **`cardano:mainnet`** (CIP-34 alias `cip34:1-764824073`
  also accepted and normalized).
- Flow: server returns HTTP 402 with payment requirements → buyer builds and
  **signs a complete Cardano transaction** paying `payTo` and re-sends with
  the payment payload → server forwards payload + requirements to the
  facilitator's `/verify`, then `/settle`, which broadcasts the buyer's
  signed tx and waits for the chosen confirmations.
- Payment payload (`payload` object inside the base64 `PAYMENT-SIGNATURE`
  envelope, x402 v2):
  - `payload.transaction` — base64-encoded CBOR of the **signed** tx.
  - `payload.nonce` — `"<txHash>#<index>"` of one of the tx's inputs, owned
    by the payer; this is the replay anchor (facilitator rejects reused /
    spent / non-input nonces).
- Payment requirements (what our 402 emits, per accepted option):
  - `scheme`: `"exact"`
  - `network`: `"cardano:mainnet"`
  - `asset`: `"lovelace"`, or `"<policyIdHex>.<assetNameHex>"` (dot-separated,
    56-hex policy id, even-length asset-name hex, lowercase canonical) for a
    native asset.
  - `amount`: canonical positive integer **string** in the asset's smallest
    unit (lovelace for ADA; 6 decimals for USDM).
  - `payTo`: bech32 recipient address.
  - `maxTimeoutSeconds`: payer TTL budget.
  - `extra.assetTransferMethod`: `"default"` (plain transfer). The other two
    methods are `masumi` (escrow via Masumi contracts, needs seller-signed
    terms — not used) and `script` (pay into a smart contract — not used).
  - `extra.confirmationPolicy.l1Confirmations`: optional; omission = 1.
- **The ~1 ADA minimum:** Cardano's min-UTxO rule (CIP-55: output size +
  160 bytes × 4,310 lovelace). Every payment output must carry roughly
  **1 ADA** for a plain ADA output, or roughly **1.2–1.5 ADA attached
  alongside** when the output also carries a native token. The *payer* adds
  this ADA and the seller receives it with the payment. Consequences:
  - At research-time prices (~$0.126/ADA) the 1 ADA floor is ≈ $0.13, so
    volume pricing is viable. The server's slate is priced **in ADA**:
    fixed tiers of 1.2 / 2 / 4 / 8 ADA (≈ $0.15 / $0.25 / $0.50 / $1.01
    at the research-time rate). It was initially USD-denominated
    ($1.00-$10.00 premium, then $0.15-$1.00 volume) and switched to
    ADA-native pricing on Dec 10, 2026 (Alex's direction) so per-call
    amounts don't swing with the conversion rate — see the pricing
    note under "Seller-side implementation".
  - For ADA-priced endpoints even the cheapest tier (1.2 ADA, fixed)
    already exceeds min-UTxO by construction.
  - For USDM-priced endpoints the buyer attaches the min-UTxO ADA on top of
    the USDM amount; the facilitator enforces it
    (`invalid_exact_cardano_payload_min_utxo_insufficient`).
- Verify checks (facilitator): recipient output present with ≥ amount of the
  requested asset, valid fee ≥ protocol minimum, validity window vs
  `maxTimeoutSeconds`, signatures, payer signed, value conservation,
  min-UTxO on all outputs. Invalid payments still return HTTP 200 with
  `isValid: false` + a stable error code.

## Supported assets

- **ADA** (`lovelace`) — native, always available.
- **Any native asset** is expressible via `policyId.assetNameHex`; the
  facilitator verifies generically. The scheme's designated default
  stablecoin is **USDM** (Moneta):
  - Policy ID: `c48cbb3d5e57ed56e276bc45f99ab39abe94e6cd7ac39fb402da47ad`
  - Asset name hex: `0014df105553444d` ("USDM" w/ CIP-67 label prefix)
  - Asset string: `c48cbb3d5e57ed56e276bc45f99ab39abe94e6cd7ac39fb402da47ad.0014df105553444d`
  - Decimals: 6
  - (From the official SDK's `x402/mechanisms/cardano/constants.py` and
    `default_assets.py` — the SDK's registered default asset for
    `cardano:mainnet`.)
- This server therefore offers **two accepts on every route**: ADA
  (fixed tier lovelace, primary) and USDM (derived from the ADA tier
  at the live ADA/USD rate, kill-switchable), mirroring the XRPL
  server's XRP + RLUSD pattern.

## Seller-side implementation

- **Official Python SDK exists:** PyPI **`x402` 2.30.0** ("x402 Payment
  Protocol SDK for Python") ships a complete Cardano mechanism:
  `x402/mechanisms/cardano/exact/server.py` (`ExactCardanoScheme`), plus a
  FastAPI middleware (`x402/http/middleware/fastapi.py::payment_middleware`),
  `x402ResourceServer`, and `HTTPFacilitatorClient`. The facilitator's
  verification target is the same scheme family (`@x402/cardano` 2.26.0 TS
  twin). No hand-rolled middleware needed.
- Wiring (mirrors the blog's TS example):
  ```python
  facilitator = HTTPFacilitatorClient(FacilitatorConfig(
      url="https://x402.mainnet.cardanofoundation.org", timeout=120))
  server = x402ResourceServer(facilitator)
  server.register("cardano:mainnet", ExactCardanoScheme())
  routes = {"GET /path": RouteConfig(accepts=[PaymentOption(...), ...],
                                     description=..., mime_type="application/json")}
  app.middleware("http")(payment_middleware(routes, server))
  ```
- **ADA-native pricing (current, since Dec 10, 2026):** route prices
  are fixed in ADA per tier (1.2 / 2 / 4 / 8 ADA; `TIER_LOVELACE` in
  `cardano_lib.py` is the source of truth). Both accepts are passed to
  the SDK as explicit `AssetAmount`s: the ADA accept is the tier's
  fixed lovelace — no money parser, no live conversion, so a buyer's
  per-call amount never swings with ADA/USD. The USDM accept is
  derived from the ADA tier at the cached live ADA/USD rate
  (CoinGecko, DexScreener fallback): `round(ADA × rate × 1e6)`.
  Per-asset kill switch via env (`CARDANO_INCLUDE_USDM`), mirroring
  `XRPL_INCLUDE_RLUSD`. The 1,000,000-lovelace min-UTxO floor is
  asserted defensively in `lovelace_for_ada` even though every tier
  clears it by construction.
  *(History: the build originally used USD-denominated prices with a
  custom money parser converting USD → lovelace at request time,
  rounded up and floored at 1 ADA. Alex directed the switch to
  ADA-native pricing on Dec 10, 2026 so the conversion rate can't
  swing the per-call amounts.)*

## Merchant wallet

- Receiving requires **only a bech32 payment address** (`addr1...`). No
  staking, delegation, registration, or collateral is needed to receive
  plain-transfer payments. (Collateral is only for spending Plutus script
  UTxOs — irrelevant to a seller using the `default` transfer method.)
- A standard base address (payment + stake credentials, CIP-1852 path) is
  generated locally with `pycardano`; mnemonic/keys live only in
  `wallet.json` (chmod 600).
- **Funding:** strictly, **0 ADA is required to receive** — buyers pay all
  fees and every incoming payment brings ADA with it. Recommended buffer:
  **10 ADA** sent by Alex once, to (a) prove the address end-to-end before
  launch marketing, and (b) cover dozens of future outbound transactions
  (~0.17 ADA each) such as sweeping accumulated payments to his own wallet.
  Minimum sensible: 2 ADA.

## Data sources for the catalog (all keyless, verified Dec 10, 2026)

- **Koios** `https://api.koios.rest/api/v1` — keyless Cardano REST (tip,
  epochs, pools, accounts, assets, txs, governance). Live check: `/tip`
  returned epoch 672, block 14,312,340. Free tier is rate-limited;
  handlers trim and the server caches briefly.
- **CoinGecko** free API — ADA price $0.125973 at research time; markets,
  charts, global, trending.
- **DeFiLlama** (`api.llama.fi`, `yields.llama.fi`, `stablecoins.llama.fi`)
  — Cardano chain TVL $38.35M at research time; protocols, yields, DEX/fees.
- **DexScreener** — Cardano chain pairs/tokens (Minswap etc.), plus the
  cross-chain token/DEX endpoints ported from the Base/Solana catalogs.
- **alternative.me** Fear & Greed index.
- Public JSON-RPC (Base/Ethereum/Solana) for the ported cross-chain
  utility endpoints.

## Risks / notes

- Settlement latency: ~20s+ per paid call (1 confirmation). Normal for
  Cardano; the SDK facilitator timeout (90s default, we set 120s) covers it.
- Facilitator is a single hosted dependency (Cardano Foundation). It is
  open source and self-hostable later; the server takes the URL from env.
- Koios free tier rate limits could throttle heavy endpoints under load;
  handlers degrade to an error JSON rather than crashing (house pattern).
- Subbit (payment channels, no min-UTxO) is alpha — not used; revisit if it
  ships, as it would unlock cheap endpoints on this rail later.
