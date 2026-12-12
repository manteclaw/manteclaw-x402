# Polygon x402 — mainnet state and activation gates

**Config (from day one, per Alex Dec 11, 2026): MAINNET.**
- Fly app: `manteclaw-x402-polygon` → https://manteclaw-x402-polygon.fly.dev
- Network: `eip155:137` (Polygon PoS mainnet) · Asset: native USDC
  `0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359` (6 decimals, EIP-3009;
  EIP-712 domain verified on-chain Dec 11, 2026: name "USD Coin",
  version "2", chainId 137 — computed DOMAIN_SEPARATOR matches the
  contract's)
- Facilitator (primary): https://x402.polygon.technology — Polygon
  Labs' own, free, no API key. Verified live Dec 11, 2026:
  GET /supported → 200, kinds include {x402Version: 2, scheme:
  "exact", network: "eip155:137"} with 8 signers under family
  "eip155:*"; root path answers "Hello from x402-facilitator-local!".
- Facilitator (fallback, verify-only): PayAI
  https://facilitator.payai.network — its /supported also lists
  {x402Version: 2, scheme: "exact", network: "eip155:137"}.
  Routing: DualFacilitatorClient — verify walks to the next client
  only on transport/HTTP errors; settle NEVER falls back
  (double-settle risk) and pairs with the verifying client.
- Coinbase CDP joins the facilitator chain automatically when
  CDP_API_KEY_ID / CDP_API_KEY_SECRET Fly secrets are set (Polygon
  is in CDP's supported networks).
- payTo (merchant) wallet: `0x63ab663eCdbd46c5E645C5160c04C154bb71cCfd`
  (dedicated Polygon merchant wallet, Alex Dec 11, 2026; key ONLY in
  `~/workspace/x402-polygon/wallet.json` on the VM, chmod 600 — never
  in git, never in the Fly image, never printed; the server never
  reads it — receiving needs no key)
- Buyer/probe wallet: `0xcC6333d953a84a3394A5fE855d0f8B8CdA121141`
  (key in `~/workspace/x402-polygon/buyer-wallet.json`, chmod 600) —
  designated for the post-deploy settlement proof. Funded by Alex
  Dec 11, 2026: 1 POL + $1 USDC.
- Both addresses are in the SELF_PAYERS_EVM set for earnings
  accounting: payments from our own wallets never count as earnings.

## Catalog
209 endpoints, ALL Polygon-native data (direction change, Alex
Dec 11, 2026: "polygon endpoints should be tailored towards
polygon" — the Base registry was NOT mirrored). Categories:
chain 28 · gas 12 · staking 22 · bridges 12 · defi 36 · dex 24 ·
tokens 24 · nfts 10 · wallets 12 · pol 19 · premium 8 · service 2.
Prices $0.01–$0.25, total route value $3.66. No intro discount on
this rail (XRPL/Cardano precedent — the first-100 50% discount
lives on Base + Solana only). Every 402 carries a Bazaar discovery
extension (input/output schemas + a real output example) under the
24 KB header budget; the manifest at /.well-known/x402 renders from
the live registry.

## Data sources (all keyless, all probed live Dec 11, 2026)
- Bor RPC: https://polygon-bor-rpc.publicnode.com (primary),
  https://polygon.drpc.org (fallback) — polygon-rpc.com is dead
  keyless (401). Bor-specific methods used: bor_getCurrentValidators,
  bor_getCurrentProposer, bor_getRootHash.
- Gas station: https://gasstation.polygon.technology/v2
- Heimdall API: https://heimdall-api.polygon.technology
  (checkpoints + milestones)
- Staking API: https://staking-api.polygon.technology/api/v2/validators
- Ethereum mainnet StakeManager 0x5e3Ef299fDDf15eAa0432E6e66473ace8c13D908
  via https://ethereum-rpc.publicnode.com (validator set size, epoch)
- DeFiLlama (api.llama.fi, yields.llama.fi, stablecoins.llama.fi),
  CoinGecko, DexScreener, GeckoTerminal — Polygon-filtered.
Dead sources found and NOT built on: bridges.llama.fi (503),
polygon.blockscout.com (403 from the VM), Polygonscan keyless API
(returns HTML), CoinGecko /coins/polygon-pos/contract/{addr} (404).

## SIWX browse-free
EIP-4361 sign-in at /x402/nonce + /x402/connect issues a ~2 h HMAC
session; the $0.01 endpoints in the chain/gas/defi/dex/tokens/pol
categories (125 routes) are then free (120 calls/session, ~30/min).
Nonces are stateless HMAC tokens (Solana-rail pattern) so they
verify on any machine. **Set the Fly secret before relying on
multi-machine sessions:** `fly secrets set SIWX_SESSION_SECRET=...`
— without it each machine mints an ephemeral secret and sessions
reset on restart.

## Deploy checklist (main agent, user-requested turn)
1. Push `~/workspace/x402-polygon-stage/polygon/` to
   manteclaw/manteclaw-x402 under `polygon/` (GitHub connector —
   connector writes are denied in background turns).
2. Create `.github/workflows/deploy-x402-polygon.yml` via the
   GitHub WEB UI (the GitHub App cannot push workflow files, 403) —
   content staged at `~/workspace/x402-polygon/deploy-x402-polygon.yml`.
3. Create the Fly app `manteclaw-x402-polygon` (deploy workflow does
   the rest on push to main touching `polygon/**`).
4. `fly secrets set SIWX_SESSION_SECRET=<random>` on the app.
5. Post-deploy settlement proof with the buyer wallet
   (0xcC6333d953a84a3394A5fE855d0f8B8CdA121141; funded 1 POL + $1
   USDC): one paid call end-to-end, confirm the merchant balance
   moved and the tx on polygonscan.com.
6. Registry sweep across all five chains (standing rule) +
   earnings-digest / treasury-report Polygon extension.
