# Cardano x402 — mainnet state and activation gates

**Config (from day one, per Alex Dec 10, 2026): MAINNET.**
- Fly app: `manteclaw-x402-cardano` → https://manteclaw-x402-cardano.fly.dev
- Network: `cardano:mainnet` · Facilitator: https://x402.mainnet.cardanofoundation.org
  (Cardano Foundation hosted, free, no API key, no seller registration —
  verified live Dec 10, 2026: GET /supported → scheme "exact", assets
  lovelace + native tokens, areFeesSponsored=false)
- payTo wallet: `addr1qy384tgja4s8fd63a27xwz8659w4m2pumpnjxt9apcctwzarm0t749upxqxxg9rg79679g4k8h728yty3mrqyq7p6tdsxar0eq`
  (agent-only; mnemonic ONLY in `~/workspace/x402-cardano/wallet.json` on
  the VM, chmod 600 — never in git, never in the Fly image, never printed)
- Stake address: `stake1ux3ah4l2j7qnqrryz350za0z52mrml9rj9jga3szq0qa9kca88uhc`
- Preprod facilitator (https://x402.preprod.cardanofoundation.org) was a
  research cross-check only; nothing is deployed against it.

## Catalog
210 endpoints on **ADA-native tiers: 1.2 / 2 / 4 / 8 ADA** (total
route value 421.6 ADA). Pricing history (all Dec 10, 2026): launched
as USD premium tiers $1.00-$10.00, repriced to USD volume tiers
$0.15-$1.00, then switched to ADA-native pricing at Alex's direction
so per-call amounts don't swing with the ADA/USD conversion rate —
see CATALOG.md. Every route carries two accepts: ADA at the fixed
tier lovelace (1,200,000 / 2,000,000 / 4,000,000 / 8,000,000 — no live
conversion) and USDM derived from the ADA tier at the live ADA/USD
rate (round(ADA × rate × 1e6), 6 decimals). Kill switches:
`CARDANO_INCLUDE_USDM=0` drops the USDM accepts. The ADA/USD price
feed (CoinGecko → DexScreener USDM pair → deliberately-low emergency
seed 0.10 USD) now feeds ONLY the USDM derivation and health display;
ADA amounts are unaffected by feed state.

## Discovery surface (Phase A, Dec 10, 2026)
The `/.well-known/x402` manifest now carries a per-resource
`outputSchema` (all 210 resources) and a trimmed real-response
`example` (170 of 210), generated from live handler calls by
`gen_output_schemas.py` into `output_schemas.json` (loaded at
startup). Every route's 402 also carries the Bazaar discovery
extension (`extensions.bazaar`) with the same output schema +
example — the SDK's `RouteConfig(extensions=...)` supports this in
this server's construction, and the FastAPI payment middleware
auto-registers the bazaar resource-server extension. This requires
`jsonschema` (the SDK's `x402[extensions]` extra), now pinned in
requirements.txt. The 40 fallback resources (generic schema from
the description, placeholder example) are endpoints whose handlers
currently fail against live Koios — Koios has moved a cluster of
its "info/list" endpoints to POST-only while the catalog calls them
via GET (404 "Query not found"); see
`~/workspace/x402-service/discovery-build/cardano.md` for the full
list. Fixing those handlers is a separate decision, not part of
Phase A.

## Discovery surface (Phase D+E, Dec 10, 2026)
Three more free agent-ingest routes, all rendered from the live
REGISTRY at request time (registered outside the payment route
configs, like /health):
- `GET /skill.md` (text/markdown) — YAML frontmatter
  (`manteclaw-x402-cardano`) + payment/route map: categories with
  registry counts, facilitator + payTo, discovery links, the
  browse-free mechanic, sister catalogs, MCP Lite URL. Cardano has
  NO first-100 discount and the file says so.
- `GET /.well-known/agent.json` — A2A agent card (protocolVersion
  0.2.6, `x402PaymentSignature` security scheme, skills[] built
  from the registry categories with real example paths).
- `GET /mcp.json` — MCP descriptor pointing at the remote MCP Lite
  server (https://manteclaw-mcp-lite.fly.dev/mcp); its free tools
  never overlap the paid endpoints.
The root `/` JSON also links all three plus the browse-free flow.

**Browse-free sessions (Workstream E — IMPLEMENTED, locally
verified end-to-end):** the Bitrefill pattern. `GET /x402/nonce`
issues a SIWX-style sign-in message (single-use nonce, 10 min);
`POST /x402/connect` verifies the CIP-30 `signData` result for real
— COSE_Sign1 payload embeds the exact issued message, the COSE_Key
Ed25519 public key's blake2b-224 hash must equal the address's
payment credential, and the Ed25519 signature over the COSE
SigStructure must verify (cbor2 + PyNaCl + pycardano, all already
in the venv; cbor2/PyNaCl now pinned directly in requirements.txt).
Success mints a ~2 h HMAC-SHA256 session token
(`Authorization: Bearer`, alias `X-Browse-Session`). An outer
middleware (registered after the payment middleware, so it runs
first) serves **browse-tier** routes free with a valid token:
lowest ADA tier (1.2 ADA) AND prefix in `/cardano/`, `/ada/`,
`/dex/`, `/market/` = **57 endpoints**. Caps: 120 free calls per
session, ~30/min per wallet; past the cap, or with an
invalid/expired/absent token, requests fall through to the normal
402 untouched. Premium routes are never browse-tier; there is no
discount on this rail for browse-free to compose with.
**Deploy note:** set `SIWX_SESSION_SECRET` in the Fly env before
deploying — without it the secret is per-process ephemeral
(sessions die on restart; fine locally, wrong for production).

## Funding ask (Alex)
Send **10 ADA** to
`addr1qy384tgja4s8fd63a27xwz8659w4m2pumpnjxt9apcctwzarm0t749upxqxxg9rg79679g4k8h728yty3mrqyq7p6tdsxar0eq`
on Cardano mainnet:
- Receiving strictly needs **0 ADA** — Cardano has no account activation
  or reserve for a plain payment address, and buyers pay all network
  fees plus the min-UTxO attached to their payment output (which the
  seller keeps). The server never signs and never spends.
- 10 ADA proves the address end-to-end (first inbound lands visibly),
  and covers dozens of future outbound transactions (~0.17 ADA each) if
  the wallet is ever used operationally (consolidation, refunds).
- Minimum sensible: 2 ADA. Anything above 10 is unnecessary.

Until funded: the app (once deployed) serves /health, the
/.well-known/x402 catalog, the /catalog page, and valid mainnet 402
responses; there is simply nothing to settle to yet beyond an empty
address — settlements to an unfunded address DO work on Cardano (no
activation), funding is a verification/operations buffer, not a gate.

## Go-live checklist (in order — NONE of this is done yet)
1. Alex funds the wallet (10 ADA — above).
2. Push `cardano/` to manteclaw/manteclaw-x402 (GitHub connector; read
   every pushed file back — the push tooling has written base64 blobs
   into this repo before).
3. Create `.github/workflows/deploy-x402-cardano.yml` via the GitHub
   WEB UI (the GitHub App cannot write workflow files, 403). File
   content is prepared at `~/workspace/x402-cardano/deploy-x402-cardano.yml`.
4. Create the Fly app `manteclaw-x402-cardano` (flyctl apps create) and
   run the workflow (workflow_dispatch) — deploys via GitHub Actions
   (Fly deploys from this VM fail at Depot).
5. Verify live: /health, / JSON (sister_catalogs), /catalog (210 cards),
   sample 402s decode to the facilitator requirements (scheme exact,
   network cardano:mainnet, asset lovelace + USDM, payTo = merchant).
6. Settlement probe: fund a separate BUYER wallet, build+sign a payment
   for the cheapest route (/status, 1.2 ADA) with the official SDK client
   scheme, submit, confirm HTTP 200 + settlement tx on-chain via Koios
   /tx_status, and confirm the ADA landed at the merchant address.
   (Self-payment — never counts as earnings.)
7. Registry/listing decisions (Alex's call, separate step): x402scan,
   402index, x402dash, HIVE402, Market402, x402-trust, Bazaar — note
   x402-list charges $1.00 per service for fly.dev hosts (Alex declined
   for the other rails Dec 9; do not pay unprompted). Masumi/Sokosumi
   is a separate hire-market decision, not part of this rail.

## Protocol notes (from RESEARCH.md)
- Buyer submits a fully signed Cardano tx (base64 CBOR) in
  `payload.transaction`; `payload.nonce` = `"<txHash>#<index>"` of a
  payer-owned input (replay anchor). Facilitator verifies via the
  chain indexer and settles by submitting the tx; it never holds funds.
- Settle waits for `extra.confirmationPolicy.l1Confirmations` (we use 1;
  ~20s blocks → ~20–40s typical). `settlement_pending` responses carry
  the tx hash and reconcile on identical-payload retry; the SDK
  resource server retries settle once automatically.
- The ~1 ADA "minimum" is Cardano min-UTxO (CIP-55) on the payment
  output — paid by the buyer, received by the seller. All our prices
  are fixed ADA tiers (cheapest 1.2 ADA) and clear it by construction.
- Receiving needs no staking, delegation, or collateral (collateral is
  only for spending Plutus script UTxOs).
