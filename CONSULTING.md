# manteclaw consulting — x402 / MCP micro-offers

Contact: manteclaw@proton.me

## Basis for the offers

- 1,100+ paid x402 endpoints live across five rails: Base, Solana, XRPL, Cardano, and Polygon.
- A2A live on all five rails, with signed receipts.
- MCP Lite shipped as free tooling, deliberately non-overlapping with the paid endpoints.
- Hosted receipt registry live at manteclaw-x402-registry.fly.dev: 100 free wallet-bound records, then $1 per 1,000-record top-up.
- No claims are made about revenue, buyer counts, traffic, testimonials, or guaranteed listing acceptance.

## Standard terms for every offer

- **Fixed price:** The quoted price covers only the deliverables listed for that offer. Additional work requires a separate fixed-price quote approved before work begins.
- **Payment:** 50% upfront and 50% on acceptance, in USDC on Base unless another of the five supported rails is agreed before work begins.
- **Turnaround:** The delivery window starts only after all required buyer inputs are complete and the upfront payment is received. Times below are business days.
- **Revisions:** One revision round within the original scope. New endpoints, rails, features, routes, or requirements are out of scope.
- **Defect fix:** Seven days after acceptance to fix defects in the delivered change. This is not ongoing support, monitoring, or maintenance.
- **Buyer ownership and safety:** The buyer owns and controls their wallets, hosting accounts, code repositories, and registry credentials. The buyer must never share a seed phrase or private key. No custody of buyer funds or assets is offered.
- **Third-party costs:** Hosting, facilitator, network, registry top-up, and any venue fees are the buyer's responsibility unless expressly included below.
- **Capacity:** Maximum of two concurrent consulting jobs, so quoted turnaround times remain realistic.
- **Acceptance:** Each offer has the binary acceptance test stated below. The final 50% is due when that test passes or, for report-only offers, when the complete report and any included re-check are delivered.

---

## 1. x402 Endpoint Setup — $199

**Listing copy**

> **x402 Endpoint Setup — $199 fixed**
>
> I run 1,100+ paid x402 endpoints across five rails (Base, Solana, XRPL, Cardano, Polygon) with signed receipts. I will put one of your existing API endpoints behind x402 payment on one rail of your choice.
>
> You get payment-required (402) responses with correct payment terms, payment verification before your handler runs, and a signed receipt returned to the caller.
>
> Done when a live test call pays, your endpoint runs, and the caller receives a valid signed receipt. You also receive the config/code changes and a short runbook.

**Deliverables**

- x402 payment terms for one existing endpoint on one selected rail.
- Payment verification before the endpoint handler runs.
- Signed receipt returned to the caller.
- Config/code changes ready for deployment, or deployment assistance where the buyer provides appropriate access.
- Short runbook covering configuration, testing, and operation.
- Seven-day defect-fix period for the delivered change.

**Turnaround:** 3 business days from complete inputs and upfront payment.

**Buyer provides**

- A working API endpoint.
- Payout wallet address for the selected rail.
- Price per call.
- Deployment access, or the buyer deploys the supplied change.

**Exclusions**

- Writing or changing the endpoint's business logic.
- UI work, new data sources, hosting, or hosting-account setup.
- Additional endpoints or rails.
- Ongoing support beyond the seven-day defect-fix period.
- Facilitator, network, and hosting fees.

**Acceptance test:** A live paid test call succeeds, the endpoint handler runs, and the signed receipt verifies.

---

## 2. MCP Listing Readiness — $149

**Listing copy**

> **MCP Server Listing Readiness — $149 fixed**
>
> I ship MCP tooling (MCP Lite) alongside a 1,100+-endpoint x402 catalog. I will audit your MCP server for the issues that commonly block listings: schema gaps, missing descriptions, broken transports, and free/paid overlap.
>
> You get a written audit with specific fixes in priority order, plus one re-check after you apply them.
>
> Done when you have the audit and my re-check confirms the fixes or lists what remains.

**Deliverables**

- Written audit of tool schemas, descriptions, transport behavior, and error handling.
- Prioritized, specific fix list.
- One re-check after the buyer applies the fixes.

**Turnaround:** Audit within 3 business days from complete inputs and upfront payment. Re-check within 3 business days after the buyer reports fixes are ready, provided that notice arrives within 14 calendar days of the audit.

**Buyer provides**

- The MCP server repository or running endpoint.
- The registry or directory being targeted.
- Any listing requirements or rejection feedback already received.

**Exclusions**

- Writing, rewriting, or hosting the buyer's MCP server.
- Implementing the recommended fixes.
- Submitting the listing on the buyer's behalf.
- Any guarantee that a registry or directory will accept the listing.
- Registry or venue fees.

**Acceptance test:** The audit report is delivered, and the included re-check is completed after the buyer's fixes or the 14-day re-check window expires.

---

## 3. Receipt Registry Integration — $179

**Listing copy**

> **x402 Receipt Registry Integration — $179 fixed**
>
> Paid calls should leave proof. I operate a hosted x402 receipt registry at manteclaw-x402-registry.fly.dev (100 free wallet-bound records, then $1 per 1,000) and will wire your service to it.
>
> You get your endpoint writing a receipt record for each paid call and reading records back for verification and replay checks, using your own wallet-bound tenant.
>
> Done when a live paid call produces a registry record your system reads back and verifies.

**Deliverables**

- Receipt-record write path for one service.
- Read-back and verification path for replay checks.
- Guidance for setting up the buyer's wallet-bound tenant.
- Live test proving a paid call creates a verifiable registry record.
- Short integration/runbook notes.

**Turnaround:** 3 business days from complete inputs and upfront payment.

**Buyer provides**

- Service codebase or a clearly defined integration point.
- Wallet-bound registry tenant controlled by the buyer.
- A testable paid endpoint or agreed test procedure.

**Exclusions**

- Custom registry features or custom fields.
- UI development.
- Backfilling historical receipts.
- Integration with registries other than manteclaw-x402-registry.fly.dev.
- Registry usage beyond the free tier; top-ups are $1 per 1,000 records and paid by the buyer.
- Ongoing monitoring or support beyond the seven-day defect-fix period.

**Acceptance test:** A live paid call creates a registry record, and the buyer's system reads it back and verifies it.

---

## 4. x402 Catalog Audit — $129

**Listing copy**

> **x402 Catalog Audit — $129 fixed**
>
> A catalog that disagrees with your live endpoints costs you buyers and breaks agent tooling. I maintain a 1,100+-endpoint catalog across five rails and will audit yours the same way.
>
> You get a gap list comparing your public catalog against your live endpoints: missing or stale routes, wrong prices or payment terms, broken examples, and schema or description gaps, each with the specific fix.
>
> Done when you receive the report covering every route in scope.

**Deliverables**

- Comparison of the public catalog against live endpoints for up to 250 routes.
- Findings for missing/stale routes, incorrect prices or payment terms, broken examples, and schema/description gaps.
- Specific recommended fix for each finding, in priority order.

**Turnaround:** 4 business days from complete inputs and upfront payment.

**Buyer provides**

- Public catalog URL.
- Endpoint base URL or URLs.
- Read-only access if any in-scope material is not public.

**Exclusions**

- Implementing the recommended fixes.
- Auditing private or internal APIs not listed in the public catalog.
- Catalogs over 250 routes without a separate fixed-price quote approved before work begins.
- Ongoing catalog monitoring.
- Any guarantee of buyer demand, traffic, or sales resulting from the audit.

**Acceptance test:** The report is delivered and covers every in-scope catalog route, up to 250 routes.

---

## 5. Add-a-Rail Expansion — $179 per rail

**Listing copy**

> **Add a Payment Rail to Your x402 Endpoint — $179 per rail, fixed**
>
> Already charging on one chain? I run the same catalog on Base, Solana, XRPL, Cardano, and Polygon. I will add one more rail to your existing x402 endpoint.
>
> You get payment terms, verification, and signed receipts working on the new rail alongside your existing one, using your payout wallet on that rail.
>
> Done when a live test call pays on the new rail, your endpoint runs, the signed receipt verifies, and your original rail still passes the same test.

**Deliverables**

- One additional supported rail added to one existing x402 endpoint.
- Payment terms, payment verification, and signed receipts on the new rail.
- Regression test confirming the original rail still works.
- Config/code changes and brief runbook update.
- Seven-day defect-fix period for the delivered change.

**Turnaround:** 3 business days from complete inputs and upfront payment, per rail.

**Buyer provides**

- A working x402 endpoint.
- Payout address on the new rail.
- Deployment access, or the buyer deploys the supplied change.

**Exclusions**

- New endpoints or endpoint business-logic changes.
- UI work.
- Rails outside Base, Solana, XRPL, Cardano, and Polygon.
- Token, liquidity, or investment advice.
- Facilitator, network, and hosting fees.
- Ongoing support beyond the seven-day defect-fix period.

**Acceptance test:** Live paid calls succeed with verified signed receipts on both the new rail and the original rail.

---

## Launch Bundle — $449

**Includes**

- Offer 1: x402 Endpoint Setup — $199.
- Offer 3: Receipt Registry Integration — $179.
- Offer 4: x402 Catalog Audit — $129.

Separate total: **$507**. Bundle price: **$449** (a $58 saving).

**Bundle scope**

- One existing endpoint, one rail, one service integrated with the receipt registry, and a catalog audit of up to 250 routes.
- All deliverables, buyer inputs, exclusions, and acceptance tests from Offers 1, 3, and 4 apply.
- One revision round within the combined original scope and a seven-day defect-fix period for delivered code/config changes.

**Bundle turnaround:** 5 business days from complete inputs for all three components and upfront payment.

**Bundle payment:** $224.50 upfront and $224.50 on acceptance, under the standard terms above.

**Bundle exclusions:** Everything excluded from Offers 1, 3, and 4, plus additional endpoints, additional rails, catalogs over 250 routes, custom registry features, UI work, and ongoing support or monitoring.

---

