# Manteclaw x402 — XRPL variant

Pay-per-call data APIs settled in **XRP on XRPL mainnet** via x402 (t54
facilitator + `x402-xrpl` SDK). Sibling of the Base (`server-v5.py`) and
Solana (`server-solana.py`) services: 15 DexScreener market-data handlers
ported from the Base server, plus 8 fresh XRPL-native/service endpoints —
**210 paid endpoints** total (200 standard + 10 premium), XRP-priced (2,000–6,000 drops standard; 100,000 drops premium), RLUSD accepts
ready behind an env flag (enabled after the payTo trust line is set).

- App: `manteclaw-x402-xrpl` → https://manteclaw-x402-xrpl.fly.dev
- Catalog: `/.well-known/x402` (auto-ingested by XRPL AI Hub once listed)
- Config: env-driven — see `.env.example`; mainnet state/gates: `MAINNET.md`
- Wallet: `wallet.json` is VM-only (chmod 600) and is **never** committed;
  the server needs only the address, via `XRPL_PAY_TO`.

Paths use query parameters (e.g. `/tokens/price?address=0x…`) because the
x402-xrpl `require_payment` middleware matches exact URL paths only.
