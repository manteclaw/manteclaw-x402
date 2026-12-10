# XRPL x402 — mainnet state and activation gates

**Deployed config (from day one, per Alex Dec 9, 2026): MAINNET.**
- Fly app: `manteclaw-x402-xrpl` → https://manteclaw-x402-xrpl.fly.dev
- Network: `xrpl:0` · Facilitator: https://xrpl-facilitator-mainnet.t54.ai (t54 hosted, 0% fee, no API key)
- payTo wallet: `rPHoEiC7muKnc6AcyLw2xCLysethtVfdcM` (agent-only; seed only in
  `~/workspace/x402-xrpl/wallet.json` on the VM, chmod 600 — never in git, never in the Fly image)
- Testnet (`xrpl:1`, testnet facilitator) was used ONLY as a local pre-flight of the payment flow.

## Funding ask (Alex)
Send **~3 XRP** to `rPHoEiC7muKnc6AcyLw2xCLysethtVfdcM` on XRPL mainnet:
- 1 XRP — account activation (base reserve)
- 0.2 XRP — RLUSD trust-line owner reserve
- ~1.8 XRP — buffer for trust-line tx fee and future owner-reserve growth

Until funded: the app serves /health, the /.well-known/x402 catalog, and valid
mainnet 402 responses; settlements cannot complete because the payTo account
does not exist on-ledger yet.

## After funding (in order — none of this is done yet)
1. Set the RLUSD trust line from the wallet (TrustSet to issuer
   `rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De`, currency RLUSD) — script: `activate_mainnet.py`.
2. Flip `XRPL_INCLUDE_RLUSD` to `"1"` in fly.toml and redeploy (enables the RLUSD accepts option).
3. Run one live mainnet settlement probe (smallest route, 2000 drops) to prove end-to-end flow.
4. Register/list with XRPL AI Hub: the hub probes the live endpoints and ingests
   /.well-known/x402 automatically once submitted at xrpl-ai.org.
5. Verify the listing appears in the hub directory and the first settlement shows on the hub Index.
