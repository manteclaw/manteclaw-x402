#!/usr/bin/env python3
"""Catalog tag/sort enhancement + public receipt verifier page.

Worker C items 4+5 (Dec 28, 2026). Delivered as one small module the
front proxy imports fail-soft, so all five rail catalogs get the same
client-side behaviour without five template edits (same pattern as the
ToolIndex backlink injection, which this does not touch):

Item 4 — catalog filters/sort (client-side only):
  * Tag filter: built from each card's own data. Base/Solana catalogs
    embed ``ENDPOINTS`` with real ``tags``; the server-rendered rails
    (XRPL/Cardano/Polygon) carry no tag field, so tags there are the
    card's category/group plus its first path segment and tier —
    derived from what the page already shows, never fetched.
    Category pills already exist on every rail and keep working; the
    tag filter composes with search/category/price (all must match).
  * "Most exercised" sort: lazy-fetches ``/catalog-exercised.json``
    (served by the front proxy from the registry's secret-authed
    aggregate; counts only, endpoint paths normalised so no address
    or id from a concrete path can appear) only when the visitor
    picks that sort. No manifest fetch — the ~1MiB discovery
    documents are untouched and catalog counts/pricing do not move.
    If counts are unavailable the sort falls back to name order and
    says so; it never invents numbers.

Item 5 — public paste-a-receipt verifier (``/verify-receipt``):
  * Verification is client-side (WebCrypto Ed25519) against the
    published key at ``/.well-known/receipt-key``; the pasted receipt
    is never sent to a server. An optional caller-supplied key is
    supported and labelled as NOT issuer-authenticating.
  * No addresses are shown (Alex, Dec 27, 2026): ``payer`` and
    ``pay_to`` render only as present/absent + masked, and the
    payment fingerprint (a retrieval lookup key) is omitted. The
    non-address bound fields are shown: tx/settlement hash, amount,
    asset, rail, network, resource, method, request/response
    digests, call_id, timestamp, key_id, and the ``not_bound``
    boundary, with the stateless-verification caveat in plain text.

Pure helpers here (``mask_address``, ``receipt_public_summary``,
``normalize_endpoint_path``, ``aggregate_exercised``) are the tested
server-side twins of the page JS rules.
"""

import re

# ---------------------------------------------------------------- masking

MASKED = "present — masked (addresses are never shown publicly)"


def mask_address(value):
    """Public rendering of an address field: presence only, no chars."""
    if value is None or value == "":
        return "absent / null"
    return MASKED


# Fields safe to show publicly, in display order. payer/pay_to are
# handled separately (masked); payment_fingerprint and signature are
# deliberately absent (lookup key / bulk, neither is a bound claim a
# reader needs rendered).
PUBLIC_RECEIPT_FIELDS = (
    "type", "version", "call_id", "issued_at", "rail", "network",
    "resource", "method", "amount", "asset", "settlement_hash",
    "request_sha256", "response_sha256", "client_reference_sha256",
    "not_bound", "key_id", "algorithm",
)


def receipt_public_summary(receipt):
    """Aggregate-safe summary of a receipt dict for public display.

    Never includes a payer/payTo address or the payment fingerprint,
    whatever the input contains."""
    if not isinstance(receipt, dict):
        return {}
    out = {}
    for field in PUBLIC_RECEIPT_FIELDS:
        if field in receipt:
            out[field] = receipt[field]
    out["payer"] = mask_address(receipt.get("payer"))
    # Receipts use pay_to; tolerate payTo from other issuers.
    out["pay_to"] = mask_address(
        receipt.get("pay_to", receipt.get("payTo")))
    return out


# ------------------------------------------------- exercised aggregation

# Kinds that mean a payment was actually presented for the endpoint
# ("exercised"). Unpaid 402 probes, discovery and free browsing are
# excluded, so a catalog sweep cannot inflate the ranking.
EXERCISED_KINDS = (
    "paid_success", "paid_200_no_settle_header", "paid_attempt_failed",
)

_SEG_ID_RE = re.compile(
    r"^(0[xX][0-9a-fA-F]{8,}|[0-9]+|"
    r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}|"
    r"addr1[0-9a-z]{20,}|stake1[0-9a-z]{20,}|"
    r"r[1-9A-HJ-NP-Za-km-z]{24,}|"
    r"[1-9A-HJ-NP-Za-km-z]{32,}|[0-9a-fA-F]{32,})$")


def normalize_endpoint_path(path):
    """Concrete request path -> publishable pattern.

    Any segment that looks like an address, hash, UUID or numeric id
    becomes ``{}`` so a public aggregate can never carry a wallet
    address that happened to sit in a path parameter. Template
    segments (``{address}``) also become ``{}`` so concrete and
    catalog-template spellings meet in the middle."""
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    parts = []
    for seg in path.split("/"):
        if not seg:
            continue
        if (seg.startswith("{") and seg.endswith("}")) \
                or _SEG_ID_RE.match(seg):
            parts.append("{}")
        else:
            # Keep only plain slug segments; anything exotic is an id.
            parts.append(seg if re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._~-]{0,63}", seg) else "{}")
    return "/" + "/".join(parts)


def aggregate_exercised(rows):
    """[(endpoint, kind, count), ...] -> {pattern: exercised_count}.

    Only EXERCISED_KINDS count; paths are normalised (address-safe);
    unusable rows are dropped, never guessed at."""
    counts = {}
    for row in rows or []:
        try:
            endpoint, kind, n = row[0], row[1], int(row[2])
        except (TypeError, ValueError, IndexError):
            continue
        if kind not in EXERCISED_KINDS or n <= 0:
            continue
        pattern = normalize_endpoint_path(endpoint)
        if pattern is None:
            continue
        counts[pattern] = counts.get(pattern, 0) + n
    return counts


# ------------------------------------------------------- catalog enhance

CATALOG_ENHANCE_MARKER = "data-mc-catalog-enhance"

CATALOG_ENHANCE_JS = r"""
<script data-mc-catalog-enhance="1">
/* Manteclaw catalog enhancement (Dec 28, 2026): tag filter +
   most-exercised sort, client-side only. Composes with the page's
   own search/category/price controls; counts are fetched lazily
   from /catalog-exercised.json (aggregate counts only) only when
   that sort is chosen. No manifest fetch, no pricing/count change. */
(function(){
  "use strict";
  var grids = Array.prototype.slice.call(document.querySelectorAll(".grid"));
  if (!grids.length) return;
  function cards(){ return Array.prototype.slice.call(
    document.querySelectorAll(".grid .card")); }
  function cardPath(c){
    var pay = c.querySelector("[data-pay]");
    if (pay) return pay.getAttribute("data-pay");
    var el = c.querySelector(".pathrow code, .path, code");
    if (!el) return "";
    var t = el.textContent.trim().replace(/^GET\s+/i, "");
    var i = t.indexOf("/", t.indexOf("://") + 3);
    return t.indexOf("://") !== -1 && i !== -1 ? t.slice(i) : t;
  }
  var tagByPath = {};
  if (typeof ENDPOINTS !== "undefined" && ENDPOINTS.length) {
    ENDPOINTS.forEach(function(e){
      if (e.path && e.tags) tagByPath[e.path] = e.tags.slice();
    });
  }
  function cardTags(c){
    var p = cardPath(c);
    if (tagByPath[p]) return tagByPath[p];
    var tags = [];
    var g = c.getAttribute("data-group") || c.getAttribute("data-cat");
    if (!g) { var t = c.querySelector(".tag"); g = t ? t.textContent : ""; }
    if (g) tags.push(g.trim().toLowerCase().replace(/\s+/g, "-"));
    var seg = p.split("/").filter(Boolean)[0];
    if (seg) tags.push(seg.toLowerCase());
    if (c.getAttribute("data-tier")) tags.push(c.getAttribute("data-tier"));
    return tags;
  }
  var state = { tag: "all", exercised: false, counts: null, failed: false };
  var original = new Map(); /* card -> {parent, index} for restore */
  function remember(){
    cards().forEach(function(c){
      if (!original.has(c)) original.set(c, {
        parent: c.parentNode,
        index: Array.prototype.indexOf.call(c.parentNode.children, c),
        path: cardPath(c), tags: cardTags(c),
        name: (c.querySelector("h3, .name") || {}).textContent || ""
      });
    });
  }
  remember();

  /* --- toolbar --- */
  var bar = document.createElement("div");
  bar.className = "mc-enhance-bar";
  bar.setAttribute("style",
    "display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:12px 0");
  var tagCounts = {};
  original.forEach(function(info){
    info.tags.forEach(function(t){ tagCounts[t] = (tagCounts[t] || 0) + 1; });
  });
  var tagSel = document.createElement("select");
  tagSel.setAttribute("aria-label", "Filter by tag");
  tagSel.innerHTML = '<option value="all">All tags</option>' +
    Object.keys(tagCounts).sort().map(function(t){
      return '<option value="' + t + '">Tag: ' + t +
        " (" + tagCounts[t] + ")</option>";
    }).join("");
  bar.appendChild(tagSel);
  var sortSel = document.getElementById("sortBy");
  var ownSort = null;
  if (sortSel) {
    if (!sortSel.querySelector('option[value="exercised"]')) {
      var opt = document.createElement("option");
      opt.value = "exercised";
      opt.textContent = "Sort: most exercised";
      sortSel.appendChild(opt);
    }
  } else {
    ownSort = document.createElement("select");
    ownSort.setAttribute("aria-label", "Sort endpoints");
    ownSort.innerHTML =
      '<option value="default">Sort: by category</option>' +
      '<option value="exercised">Sort: most exercised</option>';
    bar.appendChild(ownSort);
  }
  var note = document.createElement("span");
  note.setAttribute("aria-live", "polite");
  note.setAttribute("style", "font-size:.85rem;opacity:.8");
  bar.appendChild(note);
  var verifyLink = document.createElement("a");
  verifyLink.href = "/verify-receipt";
  verifyLink.textContent = "Verify a signed receipt";
  bar.appendChild(verifyLink);
  grids[0].parentNode.insertBefore(bar, grids[0]);

  function exercisedCount(info){
    if (!state.counts) return 0;
    var segs = info.path.split("/").filter(Boolean).map(function(s){
      return /^\{.*\}$/.test(s) ? "{}" : s;
    });
    var total = 0;
    Object.keys(state.counts).forEach(function(pattern){
      var ps = pattern.split("/").filter(Boolean);
      if (ps.length !== segs.length) return;
      for (var i = 0; i < ps.length; i++) {
        if (ps[i] !== "{}" && segs[i] !== "{}" && ps[i] !== segs[i]) return;
      }
      total += state.counts[pattern];
    });
    return total;
  }
  var applying = false;
  function apply(){
    if (applying) return;
    applying = true;
    try {
      remember();
      var list = cards();
      list.forEach(function(c){
        var info = original.get(c);
        var match = state.tag === "all" ||
          info.tags.indexOf(state.tag) !== -1;
        c.style.display = match ? "" : "none";
        var badge = c.querySelector(".mc-exercised");
        if (state.exercised && state.counts) {
          var n = exercisedCount(info);
          if (!badge) {
            badge = document.createElement("span");
            badge.className = "mc-exercised";
            badge.setAttribute("style",
              "font-size:.75rem;font-weight:700;opacity:.75");
            c.appendChild(badge);
          }
          badge.textContent = n ? "exercised ×" + n : "";
        } else if (badge) { badge.textContent = ""; }
      });
      if (state.exercised) {
        var sorted = list.slice().sort(function(a, b){
          var d = exercisedCount(original.get(b)) -
                  exercisedCount(original.get(a));
          return d || original.get(a).name.localeCompare(
            original.get(b).name);
        });
        sorted.forEach(function(c){ grids[0].appendChild(c); });
        grids.slice(1).forEach(function(g){ g.style.display = "none"; });
        document.querySelectorAll("h2[data-group]").forEach(function(h){
          h.style.display = "none";
        });
        note.textContent = state.failed
          ? "Exercised counts unavailable right now — showing name order."
          : state.counts
            ? "Most exercised: paid attempts recorded for this rail " +
              "(unpaid 402 probes excluded), all time."
            : "Loading exercised counts…";
      } else {
        /* restore original grouping/order */
        list.slice().sort(function(a, b){
          return original.get(a).index - original.get(b).index;
        }).forEach(function(c){
          original.get(c).parent.appendChild(c);
        });
        grids.forEach(function(g){ g.style.display = ""; });
        document.querySelectorAll("h2[data-group]").forEach(function(h){
          h.style.display = "";
        });
        note.textContent = state.tag === "all" ? "" :
          "Tag filter: " + state.tag + " (composes with search/category).";
      }
    } finally { applying = false; }
  }
  function loadCounts(){
    if (state.counts || state.failed) { apply(); return; }
    fetch("/catalog-exercised.json").then(function(r){ return r.json(); })
      .then(function(d){
        if (d && d.counts && Object.keys(d.counts).length) {
          state.counts = d.counts;
        } else { state.failed = true; }
        apply();
      }).catch(function(){ state.failed = true; apply(); });
  }
  function setExercised(on){
    state.exercised = on;
    if (on) loadCounts(); else apply();
  }
  tagSel.addEventListener("change", function(){
    state.tag = tagSel.value; apply();
  });
  if (sortSel) sortSel.addEventListener("change", function(){
    setExercised(sortSel.value === "exercised");
  });
  if (ownSort) ownSort.addEventListener("change", function(){
    setExercised(ownSort.value === "exercised");
  });
  /* Native controls re-render/reorder cards (Base/Solana rebuild the
     grid); re-apply our filter/sort after they do. */
  var observer = new MutationObserver(function(){
    if (!applying && (state.tag !== "all" || state.exercised)) apply();
  });
  grids.forEach(function(g){
    observer.observe(g, { childList: true });
  });
  var params = new URLSearchParams(location.search);
  if (params.get("tag") && tagCounts[params.get("tag")]) {
    state.tag = params.get("tag"); tagSel.value = state.tag;
  }
  if (params.get("sort") === "exercised") {
    if (sortSel) sortSel.value = "exercised";
    if (ownSort) ownSort.value = "exercised";
    setExercised(true);
  } else { apply(); }
})();
</script>
"""


def inject_catalog_enhance(html_bytes):
    """Insert the enhancement script before </body>; idempotent.

    Returns the input unchanged when the marker is already present or
    there is no </body> to anchor on (fail-soft: catalog still serves)."""
    if not html_bytes or CATALOG_ENHANCE_MARKER.encode() in html_bytes:
        return html_bytes
    script = CATALOG_ENHANCE_JS.encode()
    if b"</body>" in html_bytes:
        return html_bytes.replace(b"</body>", script + b"</body>", 1)
    return html_bytes


# ---------------------------------------------------- verifier page

# Synthetic demo fixture (tests/fixtures/sample_receipt.json): dummy
# addresses, sample key — labelled as such wherever it appears.
SAMPLE_RECEIPT_B64 = (
    "eyJ0eXBlIjoibWFudGVjbGF3LXg0MDItcmVjZWlwdCIsInZlcnNpb24iOjIsImNh"
    "bGxfaWQiOiIwMDAwMDAwMC0wMDAwLTQwMDAtODAwMC0wMDAwMDAwMDAwMDEiLCJp"
    "c3N1ZWRfYXQiOiIyMDI2LTEyLTI4VDAwOjAwOjAwWiIsInJhaWwiOiJiYXNlIiwi"
    "bmV0d29yayI6ImVpcDE1NTo4NDUzIiwicmVzb3VyY2UiOiIvZGV4L2NoYWlucyIs"
    "Im1ldGhvZCI6IkdFVCIsImFtb3VudCI6IjEwMDAwIiwiYXNzZXQiOiJVU0RDIiwi"
    "cGF5X3RvIjoiMHgwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAw"
    "MGFhIiwicGF5ZXIiOiIweDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAw"
    "MDAwMDAwYmIiLCJzZXR0bGVtZW50X2hhc2giOiIweDExMTExMTExMTExMTExMTEx"
    "MTExMTExMTExMTExMTExMTExMTExMTExMTExMTExMTExMTExMTExMTExMTExMTEi"
    "LCJyZXF1ZXN0X3NoYTI1NiI6IjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy"
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIiLCJyZXNwb25zZV9z"
    "aGEyNTYiOiIzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMz"
    "MzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzIiwicGF5bWVudF9maW5nZXJwcmludCI6"
    "IjQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0"
    "NDQ0NDQ0NDQ0NDQ0NDQ0NDQiLCJub3RfYm91bmQiOlsicmVzdWx0X2NvdmVyYWdl"
    "IiwicmVzcG9uc2VfaGVhZGVycyJdLCJrZXlfaWQiOiJzYW1wbGUtZml4dHVyZS1r"
    "ZXktbm90LW1hbnRlY2xhdyIsImFsZ29yaXRobSI6IkVkMjU1MTkiLCJzaWduYXR1"
    "cmUiOiJCaENDUXpaSmNzaE1jOTI1M0Qrd09hQVB0L3lZdVcvWi9jZEk3Vm5RMCtO"
    "MXRTU0t1VnBtYTVDbGFacTF3dnVWZFNGZ0hTZGxhV1ljeTd2NFVEYWVBdz09In0=")
SAMPLE_PUBLIC_KEY_B64 = "A6EHv/POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg="

VERIFIER_PAGE_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Manteclaw x402 — Verify a signed receipt</title>
<meta name="description" content="Paste a Manteclaw x402 signed receipt (X-MANTECLAW-RECEIPT header value or JSON) and verify its Ed25519 signature in your browser. Payer and pay-to addresses are masked, never shown.">
<style>
:root{color-scheme:light dark;--bg:#f5f6f8;--card:#fff;--line:#d8dee8;
--tx:#0c1322;--mut:#45566c;--acc:#0a6330;--bad:#b3261e;--link:#0052ff}
@media (prefers-color-scheme:dark){:root{--bg:#070b12;--card:#0f1624;
--line:#24314a;--tx:#edf2fa;--mut:#a9b8cc;--acc:#63d68f;--bad:#ff8a80;
--link:#5b8cff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);
font:16px/1.55 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif}
main{max-width:860px;margin:0 auto;padding:32px 18px 64px}
h1{font-size:28px;margin:0 0 6px}.sub{color:var(--mut);margin:0 0 24px}
.card{background:var(--card);border:1px solid var(--line);
border-radius:12px;padding:20px;margin:0 0 18px}
textarea,input{width:100%;background:var(--bg);color:var(--tx);
border:1px solid var(--line);border-radius:8px;padding:10px;
font:13px ui-monospace,Menlo,Consolas,monospace}
textarea{min-height:110px;resize:vertical}
button{background:var(--acc);color:#fff;border:0;border-radius:8px;
padding:10px 18px;font-weight:600;cursor:pointer;margin:10px 8px 0 0;
min-height:2.5rem}button.secondary{background:transparent;color:var(--tx);
border:1px solid var(--line)}
a{color:var(--link)}code{font:13px ui-monospace,Menlo,Consolas,monospace;
word-break:break-all}
.out{margin-top:14px;white-space:pre-wrap;word-break:break-word;
font:13px ui-monospace,Menlo,Consolas,monospace}
.ok{color:var(--acc);font-weight:700}.err{color:var(--bad);font-weight:700}
.mut{color:var(--mut);font-size:14px}
</style></head><body><main>
<h1>Verify a signed receipt</h1>
<p class="sub">Every settled Manteclaw x402 call returns an
Ed25519-signed receipt in the <code>X-MANTECLAW-RECEIPT</code> response
header, binding the settlement transaction hash, amount, asset, payer,
pay-to, rail, resource, request/response digests, call ID and
timestamp. Paste one here to check its signature
<strong>in your browser</strong> against the published key at
<a href="/.well-known/receipt-key">/.well-known/receipt-key</a> —
nothing you paste is sent to a server.
<strong>Payer and pay-to addresses are masked and never shown.</strong></p>

<section class="card">
<label for="receipt"><strong>Receipt</strong> (base64 header value or
JSON)</label>
<textarea id="receipt" placeholder="Paste base64 receipt header value or receipt JSON here"></textarea>
<label for="pubkey" class="mut">Optional: issuer public key (base64).
Leave empty for Manteclaw's published key. A caller-supplied key only
proves self-consistency — it does not authenticate the issuer.</label>
<input id="pubkey" placeholder="Optional Ed25519 public key (base64)">
<button id="verifyBtn">Verify signature</button>
<button id="sampleBtn" class="secondary">Load synthetic sample</button>
<div class="out" id="verifyOut" aria-live="polite"></div>
</section>

<section class="card">
<h2>What a valid verdict does and does not prove</h2>
<p class="mut">Valid means: this exact receipt document was issued by
the holder of the key and is unaltered — the bound fields above are
what was signed. It is a <strong>stateless document check</strong>: it
does not by itself prove the payment settled on-chain (check
<code>settlement_hash</code> against the chain) and it cannot detect
replay. Fields listed in the receipt's <code>not_bound</code> (for
example <code>result_coverage</code>, <code>response_headers</code>)
are explicitly outside the signature. For Manteclaw-issued receipts,
the registry-backed settlement check is
<a href="https://manteclaw-x402-registry.fly.dev/receipts/lookup">the
receipt lookup page</a> (by call_id, payer never returned). Hosted
equivalent: paid <code>GET /receipts/verify</code> ($0.01) on any rail;
the reference verifier and test vectors are public and free.
<a href="/catalog">Back to the catalog</a>.</p>
</section>
</main>
<script>
"use strict";
var $=function(id){return document.getElementById(id);};
var SAMPLE_B64="__SAMPLE_B64__", SAMPLE_KEY="__SAMPLE_KEY__";
function b64ToBytes(s){
  s=s.replace(/\\s+/g,"").replace(/-/g,"+").replace(/_/g,"/");
  while(s.length%4)s+="=";
  return Uint8Array.from(atob(s),function(c){return c.charCodeAt(0);});
}
function hasDuplicateKeys(text){
  /* Reject ambiguous documents: duplicate keys at any object level
     (the hosted verifier's strict-parse gate, mirrored client-side). */
  var stack=[],i=0,n=text.length;
  function readString(){
    var out="";i++;
    while(i<n){var c=text[i++];
      if(c==="\\\\"){out+=text[i++];}
      else if(c==='"'){break;}else{out+=c;}}
    return out;
  }
  while(i<n){
    var c=text[i];
    if(c==='"'){
      var s=readString();
      var j=i;while(j<n&&/\\s/.test(text[j]))j++;
      var top=stack[stack.length-1];
      if(text[j]===":"&&top&&top.type==="obj"){
        if(top.keys[s])return s;
        top.keys[s]=1;
      }
    }else if(c==="{"){stack.push({type:"obj",keys:{}});i++;}
    else if(c==="["){stack.push({type:"arr"});i++;}
    else if(c==="}"||c==="]"){stack.pop();i++;}
    else{i++;}
  }
  return null;
}
function canonical(obj,version){
  if(version===2)return JSON.stringify(obj);
  var sort=function(v){
    if(Array.isArray(v))return v.map(sort);
    if(v&&typeof v==="object"){var o={};
      Object.keys(v).sort().forEach(function(k){o[k]=sort(v[k]);});
      return o;}
    return v;
  };
  return JSON.stringify(sort(obj));
}
function mask(v){
  return (v===undefined||v===null||v==="")
    ? "absent / null"
    : "present \\u2014 masked (addresses are never shown publicly)";
}
$("sampleBtn").onclick=function(){
  $("receipt").value=SAMPLE_B64;
  $("pubkey").value=SAMPLE_KEY;
  $("verifyOut").textContent=
    "Synthetic sample loaded (dummy addresses, sample key, not a "+
    "real settlement). Press Verify signature.";
};
$("verifyBtn").onclick=async function(){
  var out=$("verifyOut");out.textContent="Verifying\\u2026";
  try{
    var raw=$("receipt").value.trim();
    if(!raw)throw new Error("Paste a receipt first.");
    if(raw.length>16384)throw new Error("Receipt input too large.");
    var text=raw.charAt(0)==="{"
      ? raw : new TextDecoder().decode(b64ToBytes(raw));
    var dup=hasDuplicateKeys(text);
    if(dup)throw new Error(
      "Ambiguous receipt: duplicate key \\""+dup+"\\" \\u2014 rejected "+
      "before any signature check.");
    var receipt=JSON.parse(text);
    if(!receipt||typeof receipt!=="object"||Array.isArray(receipt))
      throw new Error("Receipt is not a JSON object.");
    if(!receipt.signature)
      throw new Error("No signature field \\u2014 not a signed receipt.");
    var supplied=$("pubkey").value.trim();
    var pubB64=supplied, keyId=null;
    if(!supplied){
      var r=await fetch("/.well-known/receipt-key");
      if(!r.ok)throw new Error("receipt-key fetch failed: HTTP "+r.status);
      var km=await r.json();
      pubB64=km.public_key;keyId=km.key_id;
    }
    var unsigned={};
    Object.keys(receipt).forEach(function(k){
      if(k!=="signature")unsigned[k]=receipt[k];
    });
    var msg=new TextEncoder().encode(
      canonical(unsigned,receipt.version));
    var valid;
    try{
      var key=await crypto.subtle.importKey(
        "raw",b64ToBytes(pubB64),{name:"Ed25519"},false,["verify"]);
      valid=await crypto.subtle.verify(
        {name:"Ed25519"},key,b64ToBytes(receipt.signature),msg);
    }catch(e){
      throw new Error("This browser does not support Ed25519 in "+
        "WebCrypto ("+e.message+"). Use the hosted verifier "+
        "GET /receipts/verify on any rail, or the public reference "+
        "verifier.");
    }
    var fields=["type","version","call_id","issued_at","rail","network",
      "resource","method","amount","asset","settlement_hash",
      "request_sha256","response_sha256","client_reference_sha256",
      "not_bound","key_id","algorithm"]
      .filter(function(k){return receipt[k]!==undefined;})
      .map(function(k){
        var v=Array.isArray(receipt[k])
          ? receipt[k].join(", ") : receipt[k];
        return k+": "+v;
      });
    if(receipt.verdict_label===undefined)
      fields.push("verdict_label: backfilled (absent \u2014 issued "+
        "before the label existed; provenance not attested at "+
        "issuance, not a validity failure)");
    else
      fields.push("verdict_label: "+receipt.verdict_label+
        (receipt.verdict_label==="native"
          ? " (label bound in the signature at issuance)"
          : " (no label attested at issuance)"));
    fields.push("payer: "+mask(receipt.payer));
    fields.push("pay_to: "+mask(
      receipt.pay_to!==undefined?receipt.pay_to:receipt.payTo));
    var head;
    if(valid&&!supplied){
      head='<span class="ok">VALID</span> \\u2014 signature verifies '+
        "against Manteclaw's published key"+
        (keyId?" ("+keyId+")":"")+".";
    }else if(valid){
      head='<span class="ok">VALID under the supplied key</span> '+
        "\\u2014 issuer NOT authenticated: anyone can self-sign under "+
        "their own key. Omit the key to check against Manteclaw's "+
        "published key.";
    }else{
      head='<span class="err">INVALID</span> \\u2014 signature does '+
        "not verify against the "+
        (supplied?"supplied":"Manteclaw published")+" key.";
    }
    out.innerHTML=head+"\\n"+
      fields.join("\\n").replace(/</g,"&lt;")+
      "\\n\\nStateless document check only: settlement and replay "+
      "are not checked here. not_bound fields are outside the "+
      "signature. Check settlement_hash on-chain for the payment "+
      "itself.";
  }catch(e){
    out.innerHTML='<span class="err">Error:</span> '+
      String(e.message||e).replace(/</g,"&lt;");
  }
};
</script></body></html>
""".replace("__SAMPLE_B64__", SAMPLE_RECEIPT_B64) \
   .replace("__SAMPLE_KEY__", SAMPLE_PUBLIC_KEY_B64)
