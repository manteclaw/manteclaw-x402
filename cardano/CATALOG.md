# Cardano x402 — Catalog Design (227 endpoints, ADA-native tiers)

**Pricing history (all Dec 10, 2026, Alex's direction):** the catalog
launched as USD premium tiers ($1.00 / $2.50 / $5.00 / $10.00, $488.00
total), was repriced the same day to USD volume tiers ($0.15 / $0.25 /
$0.50 / $1.00, $52.70 total) after an ADA-price check (ADA/USD ≈
$0.126–0.13, so the ~1 ADA min-UTxO floor is ≈ $0.13 per payment
output — not ~$1 as the original pricing assumed), and was then
switched to **ADA-native pricing**: prices are now fixed in ADA per
tier, so the per-call lovelace amount never swings with the ADA/USD
conversion rate. Tier assignments per endpoint never changed through
any of the repricings; only the tier prices and their denomination
moved.

Each route offers two accepts — ADA at the fixed tier lovelace amount
(exact, no live conversion) and USDM **derived** from the ADA tier at
the live ADA/USD rate (`round(ADA × rate × 1e6)` atomic units, 6
decimals), USDM kill-switchable via `CARDANO_INCLUDE_USDM`. Every ADA
tier clears the ~1 ADA min-UTxO by construction; `lovelace_for_ada`
still asserts the 1,000,000-lovelace floor defensively.

## Price tiers

| Tier | ADA | Lovelace | ≈ USD at $0.1259 (Dec 10, 2026) | Used for |
|------|-----|----------|----------------------------------|----------|
| T1 | 1.2 | 1,200,000 | ≈ $0.15 | Single-source lookups, latest-value reads |
| T2 | 2 | 2,000,000 | ≈ $0.25 | Rich single-source data, paginated lists, derived analytics |
| T3 | 4 | 4,000,000 | ≈ $0.50 | Deep analytics, multi-page aggregations, most composite reports |
| T4 | 8 | 8,000,000 | ≈ $1.01 | Flagship composite reports |

Tier counts (AS BUILT — verified from the running server's registry
and `/.well-known/x402`, Dec 10, 2026, after the ADA-native switch):
T1 ×78 · T2 ×106 · T3 ×23 · T4 ×3 = 210 endpoints, **421.6 ADA** total
route value. Breakdown: service 2×T1 · catalog A 32×T1/46×T2/2×T3 ·
catalog B 38×T1/38×T2 · catalog C 6×T1/22×T2/21×T3/3×T4.
(Dec 21, 2026 replication, catalog D below: +14×T1 → T1 ×92 ·
T2 ×106 · T3 ×23 · T4 ×3 = 224 endpoints, **438.4 ADA** total.
Dec 21, 2026 premium composites, catalog D below: +2×T2 +1×T3 →
T1 ×92 · T2 ×108 · T3 ×24 · T4 ×3 = 227 endpoints, **446.4 ADA**
total.)
(The design draft's earlier estimate of 118/60/24/8 was superseded by
the per-endpoint prices in the tables below as built.)

## Service (2) — `server-cardano.py`

| Path | Name | Tier |
|------|------|------|
| /status | Service Status | T1 |
| /tools | Endpoint List | T1 |

## A. Cardano native — Koios (80) — `catalog_a.py`

### Chain core (16)
| Path | Source | Tier |
|------|--------|------|
| /cardano/tip | Koios /tip | T1 |
| /cardano/genesis | Koios /genesis | T1 |
| /cardano/epoch | Koios /epoch_info (latest) | T1 |
| /cardano/epoch/info | Koios /epoch_info?_epoch_no= | T1 |
| /cardano/epoch/params | Koios /epoch_params | T2 |
| /cardano/epoch/block-protocol | Koios /epoch_block_protocol | T2 |
| /cardano/blocks | Koios /blocks (latest page) | T1 |
| /cardano/block | Koios /block_info?_block_hash= | T1 |
| /cardano/block/txs | Koios /block_txs | T2 |
| /cardano/totals | Koios /totals (latest) | T1 |
| /cardano/totals/epoch | Koios /totals?_epoch_no= | T1 |
| /cardano/treasury | derived from /totals | T2 |
| /cardano/supply | derived from /totals + /epoch_info | T2 |
| /cardano/clock | derived from /tip + /genesis | T1 |
| /cardano/health | Koios /tip freshness + facilitator /supported | T1 |
| /cardano/protocol | /genesis + latest /epoch_params combined | T2 |

### Accounts & addresses (14)
| Path | Source | Tier |
|------|--------|------|
| /cardano/address | Koios /address_info?_address= | T1 |
| /cardano/address/txs | Koios /address_txs | T2 |
| /cardano/address/assets | Koios /address_assets | T1 |
| /cardano/address/utxos | Koios /address_utxos | T2 |
| /cardano/account | Koios /account_info?_account= | T1 |
| /cardano/account/txs | Koios /account_txs | T2 |
| /cardano/account/assets | Koios /account_assets | T1 |
| /cardano/account/rewards | Koios /account_rewards | T2 |
| /cardano/account/updates | Koios /account_updates | T2 |
| /cardano/account/addresses | Koios /account_addresses | T1 |
| /cardano/account/list | Koios /account_list (page) | T2 |
| /cardano/credential/txs | Koios /credential_txs?_payment_credential= | T2 |
| /cardano/account/history | /account_rewards + /account_updates combined | T2 |
| /cardano/address/full | /address_info + /account_info combined | T2 |

### Stake pools (16)
| Path | Source | Tier |
|------|--------|------|
| /cardano/pools | Koios /pool_list | T2 |
| /cardano/pool | Koios /pool_info?_pool_bech32= | T1 |
| /cardano/pool/delegators | Koios /pool_delegators | T2 |
| /cardano/pool/blocks | Koios /pool_blocks | T2 |
| /cardano/pool/history | Koios /pool_history | T2 |
| /cardano/pool/updates | Koios /pool_updates | T1 |
| /cardano/pool/relays | Koios /pool_relays | T1 |
| /cardano/pool/metadata | Koios /pool_metadata | T1 |
| /cardano/pools/registered | /pool_list filtered pool_status=registered | T2 |
| /cardano/pools/retiring | /pool_list filtered retiring/retired | T2 |
| /cardano/pool/saturation | /pool_info + /epoch_params derived | T2 |
| /cardano/pool/rewards | /pool_history derived reward summary | T2 |
| /cardano/pool/delegator-summary | /pool_info + /pool_delegators derived | T2 |
| /cardano/stake/epoch-summary | /epoch_info stake fields derived | T2 |
| /cardano/pool/votes | Koios /votes_list?_voter= (pool id) | T2 |
| /cardano/pool/gov-participation | /votes_list + /proposal_list derived | T3 |

### Native assets (14)
| Path | Source | Tier |
|------|--------|------|
| /cardano/assets | Koios /asset_list (page) | T2 |
| /cardano/asset | Koios /asset_info (policy+name) | T1 |
| /cardano/asset/txs | Koios /asset_txs | T2 |
| /cardano/asset/addresses | Koios /asset_address_list | T2 |
| /cardano/asset/policy | Koios /asset_policy_info | T2 |
| /cardano/asset/history | Koios /asset_history | T2 |
| /cardano/asset/summary | Koios /asset_summary | T1 |
| /cardano/policy/assets | Koios /asset_policy_info (full) | T2 |
| /cardano/token-registry | tokens.cardano.org metadata by subject | T1 |
| /cardano/asset/fingerprint | CIP-14 fingerprint computed locally | T1 |
| /cardano/asset/mint-history | /asset_history filtered to mint/burn | T2 |
| /cardano/usdm | /asset_info for USDM | T1 |
| /cardano/usdm/supply | /asset_summary for USDM | T1 |
| /cardano/usdm/history | /asset_history for USDM | T2 |

### Transactions, scripts & governance (20)
| Path | Source | Tier |
|------|--------|------|
| /cardano/tx | Koios /tx_info (POST _tx_hashes) | T1 |
| /cardano/tx/status | Koios /tx_status | T1 |
| /cardano/tx/utxos | Koios /tx_utxos | T2 |
| /cardano/tx/metalabels | Koios /tx_metalabels?_metalabel= | T2 |
| /cardano/tx/full | /tx_info + /tx_utxos combined | T2 |
| /cardano/scripts | Koios /script_list | T2 |
| /cardano/script | Koios /script_info?_script_hash= | T1 |
| /cardano/script/redeemers | Koios /script_redeemers | T2 |
| /cardano/script/utxos | Koios /script_utxos | T2 |
| /cardano/datum | Koios /datum_info?_datum_hash= | T1 |
| /cardano/native-scripts | Koios /native_script_list | T2 |
| /cardano/gov/proposals | Koios /proposal_list | T2 |
| /cardano/gov/proposal | Koios /proposal_voting_summary | T2 |
| /cardano/gov/committee | Koios /committee_info | T1 |
| /cardano/gov/dreps | Koios /drep_list | T2 |
| /cardano/gov/drep | Koios /drep_info | T1 |
| /cardano/gov/votes | Koios /votes_list | T2 |
| /cardano/gov/voter-proposals | Koios /voter_proposals | T2 |
| /cardano/gov/mir | Koios /mir_list | T1 |
| /cardano/gov/summary | proposals + dreps + committee combined | T3 |

## B. Markets & DeFi (76) — `catalog_b.py`

### ADA & crypto markets — CoinGecko (22)
| Path | Source | Tier |
|------|--------|------|
| /ada/price | CG simple/price full | T1 |
| /ada/market | CG coins/markets (cardano) | T1 |
| /ada/detail | CG coins/cardano full | T2 |
| /ada/history | CG market_chart (days param) | T2 |
| /ada/chart/7d | CG market_chart 7d | T1 |
| /ada/chart/30d | CG market_chart 30d | T1 |
| /ada/chart/90d | CG market_chart 90d | T2 |
| /ada/chart/365d | CG market_chart 365d | T2 |
| /ada/ohlc | CG ohlc (days param) | T2 |
| /ada/multi-price | CG simple/price multi-currency | T1 |
| /ada/tickers | CG coins/cardano/tickers | T2 |
| /market/global | CG /global | T1 |
| /market/trending | CG search/trending | T1 |
| /market/top-coins | CG coins/markets top 100 | T2 |
| /market/categories | CG coins/categories | T2 |
| /market/category | CG coins/markets?category= | T2 |
| /market/search | CG /search?query= | T1 |
| /market/fear-greed | alternative.me /fng | T1 |
| /market/fear-greed/history | alternative.me /fng?limit= | T1 |
| /market/stablecoin-share | derived /global | T1 |
| /market/altcoin-season | derived /global + top coins | T2 |
| /exchanges | CG /exchanges (page) | T2 |

### Cardano DeFi — DeFiLlama (18)
| Path | Source | Tier |
|------|--------|------|
| /defi/cardano/tvl | Llama /v2/chains (Cardano) | T1 |
| /defi/cardano/tvl/history | Llama /v2/historicalChainTvl/Cardano | T2 |
| /defi/cardano/protocols | Llama /protocols filtered Cardano | T2 |
| /defi/cardano/protocol | Llama /protocol/{slug} Cardano view | T2 |
| /defi/protocols | Llama /protocols top 100 | T2 |
| /defi/protocol | Llama /protocol/{slug} | T2 |
| /defi/chains | Llama /v2/chains all | T1 |
| /defi/yields/cardano | Yields /pools filtered Cardano | T2 |
| /defi/yields/top | Yields /pools top by APY/TVL | T2 |
| /defi/yields/pool | Yields /chart/{pool} | T2 |
| /defi/stablecoins | Stablecoins /stablecoins | T2 |
| /defi/stablecoin | Stablecoins /stablecoin/{id} | T2 |
| /defi/dex/cardano | Llama /overview/dexs/Cardano | T2 |
| /defi/dex/global | Llama /overview/dexs | T2 |
| /defi/fees/cardano | Llama /overview/fees/Cardano | T2 |
| /defi/fees/global | Llama /overview/fees | T2 |
| /defi/bridges/cardano | Bridges /bridgevolume/Cardano + /bridges | T2 |
| /defi/cardano/tvl/30d | derived historicalChainTvl window | T1 |

### Cardano DEX & tokens — DexScreener (16)
| Path | Source | Tier |
|------|--------|------|
| /dex/cardano/token | DS /tokens/v1/cardano/{unit} | T1 |
| /dex/cardano/token-pairs | DS /token-pairs/v1/cardano/{unit} | T1 |
| /dex/cardano/pair | DS /latest/dex/pairs/cardano/{pairId} | T1 |
| /dex/cardano/majors | DS curated Cardano majors snapshot | T2 |
| /dex/cardano/usdm-pairs | DS pairs for USDM unit | T1 |
| /dex/search | DS /latest/dex/search?q= | T1 |
| /dex/token | DS /tokens/v1/{chain}/{token} | T1 |
| /dex/token-pairs | DS /token-pairs/v1/{chain}/{token} | T1 |
| /dex/pair | DS /latest/dex/pairs/{chain}/{pairId} | T1 |
| /dex/profiles/latest | DS /token-profiles/latest/v1 | T1 |
| /dex/boosts/latest | DS /token-boosts/latest/v1 | T1 |
| /dex/boosts/top | DS /token-boosts/top/v1 | T1 |
| /dex/orders | DS /orders/v1/{chain}/{token} | T1 |
| /dex/community-takeovers | DS /community-takeovers/latest/v1 | T2 |
| /dex/trending | derived profiles + boosts | T2 |
| /dex/new-pairs | derived token-profiles latest | T2 |

### Cross-chain market data (20)
| Path | Source | Tier |
|------|--------|------|
| /btc/price | CG simple/price full | T1 |
| /eth/price | CG simple/price full | T1 |
| /sol/price | CG simple/price full | T1 |
| /xrp/price | CG simple/price full | T1 |
| /coins/gainers | derived CG markets sorted | T2 |
| /coins/losers | derived CG markets sorted | T2 |
| /coins/market | CG markets row by id | T1 |
| /coins/detail | CG coins/{id} full | T2 |
| /coins/history | CG coins/{id}/market_chart | T2 |
| /coins/ohlc | CG coins/{id}/ohlc | T2 |
| /coins/compare | two ids side by side (markets) | T2 |
| /coins/sparkline | CG market_chart 7d compact | T1 |
| /exchanges/detail | CG /exchanges/{id} | T2 |
| /gas/ethereum | Ethereum public RPC derived | T1 |
| /gas/base | Base public RPC derived | T1 |
| /block/ethereum | Ethereum public RPC latest block | T1 |
| /block/base | Base public RPC latest block | T1 |
| /solana/status | Solana public RPC health + slot | T1 |
| /market/trending/nfts | derived CG search/trending | T1 |
| /market/derivatives | CG /derivatives (page) | T2 |

## C. Premium composites & deep analytics (52) — `catalog_c.py`

### Composite reports — /premium/* (20)
| Path | Composition | Tier |
|------|-------------|------|
| /premium/cardano-network-report | tip + epoch + totals + params + price + TVL | T3 |
| /premium/ada-market-report | CG detail + chart stats + tickers + global | T3 |
| /premium/cardano-defi-report | Llama chain + protocols + yields + dex volume | T3 |
| /premium/pool-report | pool_info + history + blocks + delegators | T3 |
| /premium/address-report | address_info + account_info + rewards | T3 |
| /premium/asset-report | asset_info + summary + history + addresses | T3 |
| /premium/tx-report | tx_info + tx_utxos + tx_status | T2 |
| /premium/gov-report | proposals + committee + drep stats | T3 |
| /premium/epoch-report | epoch_info + params + block-protocol + totals | T3 |
| /premium/token-diligence | DS token + pairs analytics (any chain) | T3 |
| /premium/market-overview | global + trending + fear-greed + top coins | T3 |
| /premium/stablecoin-report | Llama stablecoins + USDM on-chain focus | T3 |
| /premium/yields-report | Llama yields top + Cardano yields | T3 |
| /premium/dex-report | DS trending + boosts + takeovers | T3 |
| /premium/staking-report | epoch stake + totals + pool sample | T3 |
| /premium/ada-supply-report | totals-derived supply schedule + price | T3 |
| /premium/chains-comparison | Llama chains + CG prices, Cardano vs top L1s | T3 |
| /premium/drep-report | drep_info + votes + proposals | T3 |
| /premium/epoch-digest | epoch_info derived digest (tx count, blocks, fees) | T2 |
| /premium/everything-cardano | network + market + defi + gov flagship | T4 |

### Deep analytics & utilities (32)
| Path | Source | Tier |
|------|--------|------|
| /analytics/pair | DS pair + computed ratios | T2 |
| /analytics/token-holders | Koios asset_address_list top holders (capped) | T3 |
| /analytics/token-security | Koios asset_info policy diligence card | T2 |
| /analytics/ath | CG detail derived ATH analysis | T2 |
| /analytics/supply-history | CG market_chart market-cap series | T2 |
| /analytics/protocol-revenue | Llama /overview/fees/{protocol} | T2 |
| /analytics/yield-history | Yields /chart/{pool} full | T2 |
| /analytics/stablecoin-chains | Stablecoins /stablecoinchains | T2 |
| /analytics/ada-dominance | derived CG global + ADA market | T2 |
| /analytics/ada-exchange-volume | derived CG tickers by exchange | T2 |
| /analytics/category-performance | derived CG categories sorted | T2 |
| /analytics/staking-ratio | derived totals / supply | T2 |
| /analytics/epoch-rewards | derived totals + params reward split | T3 |
| /analytics/gov-participation | derived votes + proposals | T3 |
| /analytics/pool-epoch-rewards | Koios pool_history single-epoch derived | T2 |
| /analytics/yields-cardano-top | Yields filtered + sorted top 10 | T2 |
| /analytics/stablecoin-flows | derived Llama stablecoin mcap changes | T2 |
| /analytics/dex-rankings-cardano | Llama dexs filtered Cardano ranked | T2 |
| /util/convert | live ADA↔USD converter | T1 |
| /util/slot-time | slot ↔ UTC time from genesis + tip | T1 |
| /util/epoch-countdown | derived tip: slots left, est. epoch end | T1 |
| /util/address-validate | bech32 decode + network check (local) | T1 |
| /util/policy-id | native script JSON → policy id (local hash) | T2 |
| /util/unit-decode | unit → policy + asset-name hex + UTF-8 name | T1 |
| /util/tx-size | tx CBOR hex → size + min-fee estimate (local) | T2 |
| /cardano/epoch/countdown | derived tip countdown (chain view) | T1 |
| /cardano/blocks/stats | /blocks page derived stats | T2 |
| /ada/supply-schedule | totals-derived issuance schedule | T3 |
| /defi/cardano/stablecoin-tvl | Llama stablecoins filtered Cardano | T2 |
| /market/coin/mcap-history | CG market_chart mcap for any id | T2 |
| /premium/whale-pools | pool_list + pool_info top-stake sample report | T4 |
| /premium/full-audit-token | DS + Koios combined token audit (Cardano) | T4 |

**Flagship T4 note:** the 8 T4 slots are /premium/everything-cardano,
/premium/whale-pools, /premium/full-audit-token plus five T3-priced
headliners re-tiered at build time if the tier audit requires exact counts;
the build's tier audit (in server startup log) is the source of truth and
CATALOG.md is updated to match it before deploy.

## Handler conventions (house pattern, from the XRPL build)

- Handlers are thin async adapters over keyless public APIs, registered via
  `@endpoint(path, name, description, ada)` in `cardano_lib.REGISTRY`
  (`ada` = the fixed ADA tier price: 1.2 / 2 / 4 / 8).
- Every handler returns trimmed JSON; upstream failures return
  `{"error": ...}` JSON, never a crash.
- Query params are explicit function arguments (FastAPI style), e.g.
  `async def cardano_asset(policy_id: str, asset_name: str = "")`.
- Koios calls go through `_koios_get` / `_koios_post` helpers with a short
  in-process cache for hot endpoints (tip, epoch, price).


## D. Dec 21, 2026 Base replication (14) — `catalog_d.py`

Four families replicated from the Base rail at Alex's approval
(Dec 21, 2026), handler logic ported verbatim. Base prices
($0.01–$0.10) all sit below this rail's 1.2 ADA floor tier
(min-UTxO; ≈ $0.15 at ADA ≈ $0.126), so all 14 price at **T1
(1.2 ADA)** — the closest tier to the Base USD value for every one
of them; USDM/USDCx accepts derive from the tier at the live rate
as usual. None is SIWX browse-tier.

| Path | Name | Tier | Base price |
|------|------|------|------------|
| /receipts/verify | Signed Receipt Verification | T1 | $0.01 |
| /receipts/status/{call_id} | Signed Receipt Settlement Status | T1 | $0.02 |
| /premium/agent-jobs | Premium Agent Jobs Board | T1-10 | $0.10 |
| /premium/agent-jobs/{source} | Premium Agent Jobs by Source | T1-05 | $0.05 |
| /premium/surplus-board-intelligence | Premium Surplus Board Intelligence | T1-05 | $0.05 |
| /predict/movers | Prediction Market Movers | T1 | $0.02 |
| /predict/event/{slug} | Prediction Event Odds | T1 | $0.02 |
| /predict/market/{slug}/odds | Prediction Market CLOB Odds | T1 | $0.02 |
| /predict/market/{slug}/history | Prediction Market Odds History | T1 | $0.02 |
| /perps/majors | Perps Majors Snapshot | T1 | $0.02 |
| /perps/funding/top | Perps Funding Extremes | T1 | $0.02 |
| /perps/open-interest/top | Perps Open Interest Leaders | T1 | $0.02 |
| /perps/funding/predicted/{coin} | Perps Predicted Funding | T1 | $0.02 |
| /perps/{coin} | Perp Market Snapshot | T1 | $0.01 |

Receipt-verification logic lives in `receipt_verify.py` (ported
unchanged from Base). These are this rail's first path-parameter
routes: the payment middleware keys them as `:param` patterns and
static routes register first, so `/perps/majors` is never shadowed
by `/perps/{coin}`.

## E. Dec 21, 2026 premium composites (3) — `catalog_d.py`

Composite briefs built by internal handler composition over the
catalog D families (agent-jobs, surplus-board-intelligence,
predict/movers, perps majors/funding/OI) plus a Koios wallet risk
report. Priced at the closest ADA tier to the USD price (T2 ≈
$0.25, T3 ≈ $0.50), as with the Dec 21 replication pricing method.

| Path | Name | Tier | USD price |
|------|------|------|-----------|
| /premium/agent-market-brief | Premium Agent Market Brief | T4 | $0.50 |
| /premium/wallet-risk-report/{address} | Premium Wallet Risk Report | T3 | $0.25 |
| /premium/derivatives-risk-brief | Premium Derivatives Risk Brief | T3 | $0.25 |

Dec 26, 2026 harmonisation (14-day test): the three composites above
and agent-jobs / agent-jobs/{source} / surplus-board-intelligence /
agent-economy-report ($0.15, T1-15) now price at the same USD stable
amounts as the other rails; ADA legs are 4 / 2 / 2 ADA above and the
1.2 ADA min-UTxO floor for the $0.05-$0.15 tiers.
