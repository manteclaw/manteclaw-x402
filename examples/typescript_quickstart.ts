/**
 * Manteclaw x402 — TypeScript quickstart (Base rail, USDC, x402 v2 "exact").
 *
 * Default run is FREE: it probes an endpoint unpaid, prints the 402 terms,
 * and stops. It never signs or spends unless you pass --pay AND set
 * X402_PRIVATE_KEY AND the price is at/under MAX_USD.
 *
 *   npm install viem
 *   npx tsx typescript_quickstart.ts                 # free 402 probe, $0
 *   X402_PRIVATE_KEY=0x... MAX_USD=0.01 npx tsx typescript_quickstart.ts --pay
 *
 * Flow: GET -> 402 (payment-required header, base64 JSON)
 *       -> sign EIP-3009 transferWithAuthorization (off-chain, no gas)
 *       -> retry with PAYMENT-SIGNATURE header
 *       -> 200 JSON + X-MANTECLAW-RECEIPT signed receipt header.
 * Receipt verification steps: GET /.well-known/receipt-key (Ed25519; v2
 * signs the receipt bytes exactly as transmitted, minus `signature`).
 *
 * Terms: failed calls are never charged, a payment is single-use, and
 * there are no refunds. Validate params BEFORE paying — the server
 * answers 402 before parameter validation.
 */
import { randomBytes } from "node:crypto";
import { createWalletClient, http, type Hex } from "viem";
import { privateKeyToAccount } from "viem/accounts";
import { base } from "viem/chains";

const BASE_URL = process.env.BASE_URL ?? "https://manteclaw-x402.fly.dev";
const ENDPOINT = process.env.ENDPOINT ?? "/defi/gas-tracker"; // $0.01
const BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
const MAX_USD = Number(process.env.MAX_USD ?? "0.01");

type Accept = {
  scheme: string; network: string; asset: string; amount: string;
  payTo: string; maxTimeoutSeconds?: number; extra?: Record<string, unknown>;
};

async function probeTerms(url: string): Promise<{ accepts: Accept[]; resource?: { description?: string } }> {
  const res = await fetch(url);
  if (res.status !== 402) throw new Error(`expected 402, got ${res.status}: ${(await res.text()).slice(0, 300)}`);
  const header = res.headers.get("payment-required") ?? res.headers.get("x-payment-required");
  if (header) return JSON.parse(Buffer.from(header, "base64").toString("utf8"));
  return res.json();
}

function pickUsdcAccept(accepts: Accept[]): Accept {
  const accept = accepts.find(
    (a) => a.network === "eip155:8453" && a.asset.toLowerCase() === BASE_USDC.toLowerCase() && !a.extra?.introOffer,
  );
  if (!accept) throw new Error("no Base USDC accept in 402 terms");
  return accept;
}

async function main(): Promise<void> {
  const url = BASE_URL.replace(/\/$/, "") + ENDPOINT;
  const terms = await probeTerms(url);
  const accept = pickUsdcAccept(terms.accepts);
  const priceUsd = Number(accept.amount) / 1_000_000;
  console.log(`402 terms: $${priceUsd.toFixed(6)} USDC on ${accept.network} -> ${accept.payTo}`);
  console.log(`resource: ${(terms.resource?.description ?? "").slice(0, 200)}`);

  if (!process.argv.includes("--pay")) {
    console.log("Free probe only — nothing signed, nothing spent. Re-run with --pay to call it for real.");
    return;
  }
  if (priceUsd > MAX_USD) throw new Error(`price $${priceUsd} exceeds MAX_USD $${MAX_USD}; refusing to sign`);
  const privateKey = process.env.X402_PRIVATE_KEY as Hex | undefined;
  if (!privateKey) throw new Error("set X402_PRIVATE_KEY (wallet holding USDC on Base; no ETH/gas needed)");

  const account = privateKeyToAccount(privateKey);
  const wallet = createWalletClient({ account, chain: base, transport: http() });
  const nonce = `0x${randomBytes(32).toString("hex")}` as Hex;
  const validAfter = BigInt(Math.floor(Date.now() / 1000) - 60);
  const validBefore = BigInt(Math.floor(Date.now() / 1000) + (accept.maxTimeoutSeconds ?? 300));
  const signature = await wallet.signTypedData({
    account,
    domain: { name: "USD Coin", version: "2", chainId: 8453, verifyingContract: BASE_USDC as Hex },
    types: {
      TransferWithAuthorization: [
        { name: "from", type: "address" }, { name: "to", type: "address" },
        { name: "value", type: "uint256" }, { name: "validAfter", type: "uint256" },
        { name: "validBefore", type: "uint256" }, { name: "nonce", type: "bytes32" },
      ],
    },
    primaryType: "TransferWithAuthorization",
    message: {
      from: account.address, to: accept.payTo as Hex, value: BigInt(accept.amount),
      validAfter, validBefore, nonce,
    },
  });
  const payment = {
    x402Version: 2,
    accepted: accept, // echo the exact terms you are fulfilling
    payload: {
      signature,
      authorization: {
        from: account.address, to: accept.payTo, value: accept.amount,
        validAfter: validAfter.toString(), validBefore: validBefore.toString(), nonce,
      },
    },
  };
  const res = await fetch(url, {
    headers: { "PAYMENT-SIGNATURE": Buffer.from(JSON.stringify(payment)).toString("base64") },
  });
  console.log(`paid call: HTTP ${res.status}`);
  console.log((await res.text()).slice(0, 2000));
  const receipt = res.headers.get("x-manteclaw-receipt");
  console.log(receipt
    ? "signed receipt present in X-MANTECLAW-RECEIPT — verify per /.well-known/receipt-key"
    : "WARNING: no X-MANTECLAW-RECEIPT header — keep the payment header for /receipt retrieval");
  if (res.status !== 200) process.exitCode = 1;
}

main().catch((err) => { console.error(err); process.exitCode = 1; });
