#!/usr/bin/env python3
"""Generate ARD ai-catalog.json + ard.json + llms.txt from live rails.

Single-source counts (Dec 26, 2026): every rail's endpoint count comes
from that rail's live /health paid_endpoints (the paid registry), NOT
from scraping the catalog meta description — the scrape is how llms.txt
ended up printing 234 Base endpoints against a live 233. The catalog
meta description still supplies the prose; its leading count is
rewritten to the /health value, and a description with no count gets
one inserted. The llms.txt header total is the sum of the five
/health counts. Hand-written llms.txt sections from
"## Receipt registry" onward are preserved from the existing file
(out dir first, then ../llms.txt beside this script's parent).
Draft only — publishing needs Alex approval of host + wording.
"""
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
def paid_count(name,host):
    """Live paid-registry count from /health. The Base host answers the
    consolidated aggregate ({rails:{base:{paid_endpoints}}}); legacy
    rail hostnames answer their own rail health. Fail loud: a count we
    cannot read must never be guessed into a published file."""
    h=json.loads(fetch(f"https://{host}/health"))
    if isinstance(h.get("rails"),dict):
        return int(h["rails"][name.lower()]["paid_endpoints"])
    return int(h["paid_endpoints"])
def with_count(desc,count):
    # Rewrite the first "<n> [premium ]pay-per-call" count; insert one
    # after the catalog name if the prose carries none (Polygon did).
    new,n=re.subn(r"\b\d[\d,]*\s+(?=(?:premium\s+)?pay-per-call)",f"{count} ",desc,count=1)
    if n:
        return new
    if "Catalog" in desc:
        return re.sub(r"(Catalog\s+—\s+|Catalog\s+-\s+)",rf"\g<1>{count} ",desc,count=1)
    return f"{count} pay-per-call endpoints. {desc}"
def rail_entry(name,host):
    html=fetch(f"https://{host}/catalog")
    m=re.search(r'<meta name="description" content="([^"]+)"',html)
    desc=m.group(1) if m else f"Manteclaw x402 API Catalog — pay-per-call endpoints on {name}."
    count=paid_count(name,host)
    return {"identifier":f"urn:ai:{host}:api:x402-{name.lower()}",
      "displayName":f"Manteclaw x402 API — {name} rail","type":"application/vnd.x402.api+json",
      "url":f"https://{host}/catalog","description":with_count(desc,count),
      "representativeQueries":QUERIES[name]},count
def build(host="manteclaw-x402.fly.dev"):
    entries=[]; total=0
    for n,h in RAILS:
        e,c=rail_entry(n,h); entries.append(e); total+=c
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
    return {"specVersion":"1.0","host":{"displayName":"Manteclaw","identifier":host},"entries":entries},total
def llms(cat,total,tail=""):
    lines=["# Manteclaw x402","",
      f"> {total:,} pay-per-call x402 endpoints across five rails (Base, Solana, Polygon, XRPL, Cardano). No API key, no subscription; signed receipts on every settled call; free daily sample per rail.",""]
    for e in cat["entries"]:
        lines += [f"## {e['displayName']}","",e["description"],"",f"- Catalog: {e['url']}",""]
    text="\n".join(lines)
    if tail:
        text=text.rstrip()+"\n\n"+tail.strip()+"\n"
    return text
def existing_tail(out):
    for cand in (out/"llms.txt",pathlib.Path(__file__).resolve().parent.parent/"llms.txt"):
        if cand.exists():
            t=cand.read_text(encoding="utf-8")
            i=t.find("## Receipt registry")
            if i>=0:
                return t[i:]
    return ""
if __name__=="__main__":
    out=pathlib.Path(sys.argv[1] if len(sys.argv)>1 else "."); out.mkdir(parents=True,exist_ok=True)
    tail=existing_tail(out)
    cat,total=build()
    for name in ("ai-catalog.json","ard.json"):
        (out/name).write_text(json.dumps(cat,indent=2)+"\n")
    (out/"llms.txt").write_text(llms(cat,total,tail))
    print(f"entries={len(cat['entries'])} total_paid_endpoints={total} -> {out}")
