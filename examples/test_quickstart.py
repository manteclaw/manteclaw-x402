#!/usr/bin/env python3
"""Offline tests: signing payload shape + receipt canonicalisation.
No network payment, no spend. Run: python3 test_quickstart.py"""
import base64, hashlib, json, sys
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from eth_account import Account
from python_quickstart import pick_usdc_accept, sign_payment, BASE_USDC

terms = {"accepts": [
    {"network": "eip155:8453", "asset": BASE_USDC, "amount": "10000",
     "payTo": "0xea0aad6dfa33d6ea4aec842c24d2015e3a4b3175", "extra": {"introOffer": "first100_50pct"}},
    {"network": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp", "asset": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
     "amount": "10000", "payTo": "x", "extra": {}},
    {"network": "eip155:8453", "asset": BASE_USDC, "amount": "10000",
     "payTo": "0xea0aad6dfa33d6ea4aec842c24d2015e3a4b3175", "maxTimeoutSeconds": 300,
     "extra": {"name": "USD Coin", "version": "2"}},
]}
accept = pick_usdc_accept(terms)
assert accept["extra"].get("name") == "USD Coin", "must skip intro + cross-rail accepts"
header = sign_payment(Account.create(), accept)  # ephemeral key, never sent
payment = json.loads(base64.b64decode(header))
assert payment["x402Version"] == 2 and payment["accepted"] == accept
auth = payment["payload"]["authorization"]
assert auth["value"] == "10000" and auth["nonce"].startswith("0x") and len(auth["nonce"]) == 66
assert payment["payload"]["signature"].startswith("0x")
# Receipt v2 canonical bytes: key order preserved, separators (",", ":")
receipt = {"version": 2, "call_id": "x", "response_sha256": hashlib.sha256(b"{}").hexdigest()}
assert json.dumps(receipt, separators=(",", ":")).encode() == \
    b'{"version":2,"call_id":"x","response_sha256":"' + receipt["response_sha256"].encode() + b'"}'
print("OK: accept selection, EIP-3009 payload shape, receipt v2 canonical form")
