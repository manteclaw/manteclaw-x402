#!/usr/bin/env python3
"""
Manteclaw x402 — Python quickstart (Base rail, USDC, x402 v2 "exact").

Default run is FREE: it probes an endpoint unpaid, prints the 402 terms,
and stops. It never signs or spends unless you pass --pay AND set
X402_PRIVATE_KEY AND the price is at/under --max-usd.

    pip install requests eth-account cryptography
    python3 python_quickstart.py                 # free 402 probe, $0
    python3 python_quickstart.py --endpoint /premium/agent-market-brief
    X402_PRIVATE_KEY=0x... python3 python_quickstart.py --pay --max-usd 0.01

Flow:  GET -> 402 (payment-required header, base64 JSON)
       -> sign EIP-3009 transferWithAuthorization (off-chain, no gas)
       -> retry with PAYMENT-SIGNATURE header
       -> 200 JSON + X-MANTECLAW-RECEIPT signed receipt header
       -> verify the receipt offline against /.well-known/receipt-key

Terms that matter: failed calls are never charged, a payment is single-use,
and there are no refunds (a settled payment was for a call that succeeded).
Validate your path/query params BEFORE paying: the server answers 402
before parameter validation, so a bad param can waste a signed payment
attempt (it will not settle on a failed call, but do not rely on that).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import time

import requests

BASE_URL = "https://manteclaw-x402.fly.dev"
BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
BASE_CHAIN_ID = 8453


def probe_terms(url: str) -> dict:
    """Unpaid GET. Expect HTTP 402 with terms in header and body."""
    resp = requests.get(url, timeout=30)
    if resp.status_code != 402:
        raise SystemExit(f"expected 402 from unpaid probe, got {resp.status_code}: {resp.text[:300]}")
    header = resp.headers.get("payment-required") or resp.headers.get("x-payment-required")
    if header:
        return json.loads(base64.b64decode(header))
    return resp.json()  # same JSON, unencoded, in the body


def pick_usdc_accept(terms: dict) -> dict:
    """First Base-USDC accept (not the intro-offer duplicate, not cross-rail)."""
    for accept in terms.get("accepts", []):
        extra = accept.get("extra") or {}
        if (
            accept.get("network") == "eip155:8453"
            and accept.get("asset", "").lower() == BASE_USDC.lower()
            and not extra.get("introOffer")
        ):
            return accept
    raise SystemExit("no Base USDC accept in 402 terms")


def sign_payment(account, accept: dict) -> str:
    """Sign EIP-3009 transferWithAuthorization; return base64 PAYMENT-SIGNATURE."""
    nonce = secrets.token_bytes(32)
    valid_after = int(time.time()) - 60
    valid_before = int(time.time()) + int(accept.get("maxTimeoutSeconds", 300))
    authorization = {
        "from": account.address,
        "to": accept["payTo"],
        "value": int(accept["amount"]),
        "validAfter": valid_after,
        "validBefore": valid_before,
        "nonce": nonce,
    }
    domain = {"name": "USD Coin", "version": "2", "chainId": BASE_CHAIN_ID,
              "verifyingContract": BASE_USDC}
    types = {"TransferWithAuthorization": [
        {"name": "from", "type": "address"}, {"name": "to", "type": "address"},
        {"name": "value", "type": "uint256"}, {"name": "validAfter", "type": "uint256"},
        {"name": "validBefore", "type": "uint256"}, {"name": "nonce", "type": "bytes32"}]}
    signature = account.sign_typed_data(domain, types, authorization).signature.hex()
    if not signature.startswith("0x"):
        signature = "0x" + signature
    payment = {
        "x402Version": 2,
        "accepted": accept,  # echo the exact terms you are fulfilling
        "payload": {
            "signature": signature,
            "authorization": {
                "from": account.address, "to": accept["payTo"],
                "value": str(accept["amount"]), "validAfter": str(valid_after),
                "validBefore": str(valid_before), "nonce": "0x" + nonce.hex(),
            },
        },
    }
    return base64.b64encode(json.dumps(payment).encode()).decode()


def verify_receipt(receipt_header: str, response_body: bytes, base_url: str = BASE_URL) -> dict:
    """Offline Ed25519 check of X-MANTECLAW-RECEIPT (v1 sorted / v2 as-sent)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    key_doc = requests.get(base_url + "/.well-known/receipt-key", timeout=30).json()
    public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(key_doc["public_key"]))
    receipt = json.loads(base64.b64decode(receipt_header))  # dict preserves key order
    signature = base64.b64decode(receipt.pop("signature"))
    if receipt.get("version") == 2:
        signed_bytes = json.dumps(receipt, separators=(",", ":")).encode()
    else:
        signed_bytes = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
    public_key.verify(signature, signed_bytes)  # raises on a bad signature
    digest_ok = receipt.get("response_sha256") == hashlib.sha256(response_body).hexdigest()
    return {"signature_valid": True, "response_digest_matches": digest_ok,
            "call_id": receipt.get("call_id"), "settlement_hash": receipt.get("settlement_hash")}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default="/defi/gas-tracker",
                        help="paid path, e.g. /defi/gas-tracker ($0.01) or /premium/agent-market-brief ($0.50)")
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument("--pay", action="store_true", help="actually sign and pay (needs X402_PRIVATE_KEY)")
    parser.add_argument("--max-usd", type=float, default=0.01,
                        help="hard price ceiling for --pay (default $0.01)")
    args = parser.parse_args()

    url = args.base_url.rstrip("/") + args.endpoint
    terms = probe_terms(url)
    accept = pick_usdc_accept(terms)
    price_usd = int(accept["amount"]) / 1_000_000
    print(f"402 terms: ${price_usd:.6f} USDC on {accept['network']} -> {accept['payTo']}")
    print(f"resource: {(terms.get('resource') or {}).get('description', '')[:200]}")

    if not args.pay:
        print("Free probe only — nothing signed, nothing spent. Re-run with --pay to call it for real.")
        return 0
    if price_usd > args.max_usd:
        raise SystemExit(f"price ${price_usd} exceeds --max-usd ${args.max_usd}; refusing to sign")
    private_key = os.environ.get("X402_PRIVATE_KEY")
    if not private_key:
        raise SystemExit("set X402_PRIVATE_KEY (a wallet holding USDC on Base; no ETH/gas needed)")

    from eth_account import Account
    account = Account.from_key(private_key)
    payment_header = sign_payment(account, accept)
    resp = requests.get(url, headers={"PAYMENT-SIGNATURE": payment_header}, timeout=60)
    print(f"paid call: HTTP {resp.status_code}")
    print(resp.text[:2000])
    receipt = resp.headers.get("x-manteclaw-receipt")
    if resp.status_code == 200 and receipt:
        print("receipt:", verify_receipt(receipt, resp.content, args.base_url))
    elif resp.status_code == 200:
        print("WARNING: 200 without X-MANTECLAW-RECEIPT — keep the payment header for /receipt retrieval")
    return 0 if resp.status_code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
