#!/usr/bin/env python3
"""Generate ARD ai-catalog.json + ard.json + llms.txt from live rail catalogs.
Draft only — publishing needs Alex approval of host + wording.
Entries derive from each rail's canonical /catalog meta description (count, price, assets)."""
import json, re, sys, urllib.request, pathlib
RAILS=[("Base","manteclaw-x402.fly.dev"),("Solana","manteclaw-x402-solana.fly.dev"),
("Polygon","manteclaw-x402-polygon.fly.dev"),("XRPL","manteclaw-x402-xrpl.fly.dev"),
("Cardano","manteclaw-x402-cardano.fly.dev")]
QUERIES={"Base":["token prices and wallet analytics on Base paid per call","DeFi yields and DEX data API no API key","x402 micropayment API Base USDC"],
"Solana":["Solana token and DEX data pay per call","x402 API Solana USDC no signup"],
"Polygon":["Polygon DeFi and token data pay per call","x402 API Polygon USDC"],
"XRPL":["XRPL ledger and token data pay per call","x402 API XRP RLUSD"],
"Cardano":["Cardano chain and token data pay per call","x402 API Cardano ADA"]}
def fetch(url):
    req=urllib.request.Request(url,headers={"User-Agent":"manteclaw-ai-catalog-generator"})
    return urllib.request.urlopen(req,timeout=30).read().decode("utf-8","replace")
def rail_entry(name,host):
    html=fetch(f"https://{host}/catalog")
    m=re.search(r'<meta name="description" content="([^"]+)"',html)
    desc=m.group(1) if m else f"Manteclaw x402 pay-per-call endpoints on {name}."
    return {"identifier":f"urn:ai:{host}:api:x402-{name.lower()}",
      "displayName":f"Manteclaw x402 API — {name} rail","type":"application/vnd.x402.api+json",
      "url":f"https://{host}/catalog","description":desc,
      "representativeQueries":QUERIES[name]}
def build(host="manteclaw-x402.fly.dev"):
    entries=[rail_entry(n,h) for n,h in RAILS]
    entries.append({"identifier":"urn:ai:manteclaw-mcp-lite.fly.dev:mcp:mcp-lite",
      "displayName":"Manteclaw MCP Lite — 100 free tools","type":"application/mcp-server+json",
      "url":"https://manteclaw-mcp-lite.fly.dev/",
      "description":"100 free MCP tools for crypto data lookups. Free tools never overlap paid x402 endpoints.",
      "representativeQueries":["free MCP crypto tools","MCP server token price lookup free"]})
    entries.append({"identifier":f"urn:ai:{host}:knowledge:llms-txt",
      "displayName":"Manteclaw x402 knowledge index (llms.txt)","type":"text/plain",
      "url":f"https://{host}/llms.txt",
      "description":"Curated index of Manteclaw x402 rails, catalogs and docs for AI agents.",
      "representativeQueries":["what does Manteclaw x402 offer and what does it cost"]})
    return {"specVersion":"1.0","host":{"displayName":"Manteclaw","identifier":host},"entries":entries}
def llms(cat):
    lines=["# Manteclaw x402","",
      "> 1,100+ pay-per-call x402 endpoints across five rails (Base, Solana, Polygon, XRPL, Cardano). No API key, no subscription; signed receipts on every settled call; free daily sample per rail.",""]
    for e in cat["entries"]:
        lines += [f"## {e['displayName']}","",e["description"],"",f"- Catalog: {e['url']}",""]
    lines += ["## Bug reports (free)","",
      "Something wrong with an endpoint? File a free bug report (no payment, no API key) on any rail; GET the endpoint for the schema/example. Signed acknowledgment returned.","",
      "- Bug reports (free, no payment, every rail): POST https://manteclaw-x402.fly.dev/bug-report",""]
    return "\n".join(lines)
if __name__=="__main__":
    out=pathlib.Path(sys.argv[1] if len(sys.argv)>1 else "."); out.mkdir(parents=True,exist_ok=True)
    cat=build()
    for name in ("ai-catalog.json","ard.json"):
        (out/name).write_text(json.dumps(cat,indent=2)+"\n")
    (out/"llms.txt").write_text(llms(cat))
    print(f"entries={len(cat['entries'])} -> {out}")
