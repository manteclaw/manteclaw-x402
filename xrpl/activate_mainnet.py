"""Post-funding mainnet activation step 1: set the RLUSD trust line.

PREPARED, NOT RUN. Run only after Alex funds the wallet (~3 XRP) and
only from the main chat with Alex's go-ahead — this spends real XRP
(a 0.2 XRP owner reserve is locked while the trust line exists).

Reads the seed from wallet.json (chmod 600) at run time; never prints it.
After this succeeds: flip XRPL_INCLUDE_RLUSD to "1" in fly.toml, redeploy,
then run the mainnet settlement probe (see MAINNET.md).
"""
import json, sys
import requests
from xrpl.clients import JsonRpcClient
from xrpl.models.transactions import TrustSet
from xrpl.models.amounts import IssuedCurrencyAmount
from xrpl.transaction import submit_and_wait
from xrpl.wallet import Wallet

RPC = "https://xrplcluster.com/"
RLUSD_ISSUER = "rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De"
RLUSD_HEX = "524C555344000000000000000000000000000000"

w = json.load(open("wallet.json"))
addr = w["address"]

r = requests.post(RPC, json={"method": "account_info",
                  "params": [{"account": addr, "ledger_index": "validated"}]}, timeout=30)
res = r.json().get("result", {})
if "account_data" not in res:
    print("Wallet not funded/activated on mainnet yet — aborting."); sys.exit(1)
bal = int(res["account_data"]["Balance"]) / 1_000_000
print(f"{addr} balance: {bal} XRP")
if bal < 1.3:
    print("Balance below 1.3 XRP (reserve + trust line + fee) — aborting."); sys.exit(1)

wallet = Wallet.from_seed(w["seed"])
client = JsonRpcClient(RPC)
tx = TrustSet(
    account=addr,
    limit_amount=IssuedCurrencyAmount(currency=RLUSD_HEX, issuer=RLUSD_ISSUER,
                                      value="1000000000"),
)
result = submit_and_wait(tx, client, wallet)
print("TrustSet result:", result.result.get("meta", {}).get("TransactionResult"))
print("tx hash:", result.result.get("hash"))
