"""Testnet pre-flight: full buyer flow against the local server.

Funds a throwaway buyer from the public testnet faucet (the merchant
wallet must also be faucet-funded), then pays for /xrpl/price through
the x402-xrpl buyer session and prints the settlement tx hash.

NOTE (Dec 9, 2026): the public faucet rate-limited (HTTP 429) the VM's
egress IP during the build, so this proof could not complete in the
build run. Re-run when the faucet allows:  python testnet_buyer_test.py
The merchant wallet's testnet funding is also outstanding for the same
reason. Testnet only — this script never touches mainnet or real funds.
"""
import json, os, sys, time
import requests
from xrpl.wallet import Wallet
from x402_xrpl.clients.requests import x402_requests
from x402_xrpl.clients.base import decode_payment_response

RPC = "https://s.altnet.rippletest.net:51234/"
BASE = os.environ.get("TEST_BASE_URL", "http://127.0.0.1:8402")
MERCHANT = "rPHoEiC7muKnc6AcyLw2xCLysethtVfdcM"

def balance(addr):
    r = requests.post(RPC, json={"method": "account_info",
                      "params": [{"account": addr, "ledger_index": "validated"}]}, timeout=30)
    res = r.json().get("result", {})
    return int(res["account_data"]["Balance"]) / 1_000_000 if "account_data" in res else 0.0

def faucet(addr):
    r = requests.post("https://faucet.altnet.rippletest.net/accounts",
                      json={"destination": addr}, timeout=60)
    print("faucet:", r.status_code)
    return r.status_code == 200

bp = "/tmp/xrpl-buyer.json"
buyer = Wallet.from_seed(json.load(open(bp))["seed"]) if os.path.exists(bp) else Wallet.create()
if not os.path.exists(bp):
    json.dump({"seed": buyer.seed, "address": buyer.classic_address}, open(bp, "w"))

for addr in (MERCHANT, buyer.classic_address):
    if balance(addr) < 5:
        faucet(addr)
time.sleep(5)
print("merchant XRP:", balance(MERCHANT), "| buyer XRP:", balance(buyer.classic_address))

session = x402_requests(buyer, rpc_url=RPC, network_filter="xrpl:1", scheme_filter="exact")
resp = session.get(BASE + "/xrpl/price", timeout=180)
print("HTTP", resp.status_code)
print(resp.text[:300])
if "PAYMENT-RESPONSE" in resp.headers:
    print("SETTLEMENT TX:", decode_payment_response(resp.headers["PAYMENT-RESPONSE"]).get("transaction"))
else:
    print("no PAYMENT-RESPONSE header"); sys.exit(1)
