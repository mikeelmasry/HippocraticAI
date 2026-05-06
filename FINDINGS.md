# Operational Findings, Feb 9-15, 2026

## TL;DR

Three issues need attention in priority order: a confirmed Platform API incident on Feb 13, a customer-specific data quality problem at CUS-103, and two provider-level outliers in the agent call runtime. The validation pipeline itself is working as designed.

---

## Issue 1: Platform API incident on Feb 13 (PRIORITY 1, CRITICAL)

**What I found.** The circuit breaker was OPEN for roughly 4.5 hours on Feb 13, from 14:00 to 18:55. During that window, agent call failure rate jumped to 27.4% versus a baseline of 16.5%. 95 calls were affected. Feb 13 also fired 22 alerts (vs ~15 on a baseline day), four of them CIRCUIT_BREAKER_OPEN at CRITICAL severity, plus a cluster of SCHEDULING_FAILURE_CLUSTER and AI_BLOCKER_FINDING alerts that overlap the window.

**How I found it.** The cross-system tab overlays call failure rate, API error rate, and circuit breaker state on one timeline. The visual correlation is unambiguous, the call failure curve tracks the API error curve almost perfectly during the window. Statistically: in-window failure rate (27.4%) vs out-of-window (16.0%) is a clear signal. TOOL_ERROR rate jumped from 9% to 19% specifically.

**Recommended action.** Page the Platform API team this morning. Confirm the root cause was actually patched and not just that the breaker re-closed when error rates dropped. Pull the post-incident review. Check the BATCH_RECONCILIATION_MISMATCH alerts from that day to confirm no data was silently dropped.

---

## Issue 2: CUS-103 has a customer-specific data quality problem (PRIORITY 2)

**What I found.** CUS-103's ingestion failure rate is 39%, the highest of any customer. The signal is concentrated: 23 of their failures are at the BUSINESS_RULE validation layer, versus 4 to 9 BUSINESS_RULE failures for every other customer. CUS-103 alone accounts for 48% of all BUSINESS_RULE failures across the entire customer base. Even more telling, 18 of those 23 failures clustered specifically on Feb 10 and Feb 11.

**How I found it.** The validation layer heatmap on the Ingestion tab. A simple per-customer failure rate chart would have shown CUS-103 as bad, but it would not have told me where in the pipeline they were failing. The layer breakdown is what makes this finding actionable.

**Recommended action.** This is not a platform issue, the validation engine is doing its job by catching this data before it reaches the agent runtime. Open a customer ticket with CUS-103's integration owner. Pull a sample of the failed batches from Feb 10-11 and identify which business rule they violated, likely scheduling coherence or capacity limits. The clustering on those two days suggests they may have rolled out a config change or an upstream system issue. Recommend a customer call.

---

## Issue 3: Two provider-level outliers in the call runtime (PRIORITY 3)

**What I found.** Two providers are statistical outliers on call failure rate among the 50 providers with 20+ calls in the window. PRV-012 has a 40.5% failure rate, z-score of 3.05. PRV-007 has a 32.3% rate, z-score of 2.01. The population mean is 16.4% with a 7.9% standard deviation. PRV-012 in particular is an unambiguous outlier.

**How I found it.** Z-score outlier detection on the per-provider failure rate, computed only over providers with enough calls to be statistically meaningful (n>=20). I would not have caught this with a top-10 bar chart since PRV-012 has only 42 total calls, it gets buried by higher-volume providers in raw count views.

**Recommended action.** Pull workflow_steps_completed and error_code distributions for PRV-012 and PRV-007. If failures cluster at a specific workflow step, this is a provider-config issue (their integration is broken in a specific way). If failures are distributed across steps, this is a data quality issue with the provider record itself. Either way, this is a relatively contained issue that probably does not warrant paging anyone, but it should be in the inbox of whichever team owns provider integrations.

---

## What I deliberately did not flag

- **The simple ingestion-to-call lag correlation is weak.** Customers with high ingestion failure rates do not have proportionally higher call failure rates. That is good news, it means the validation layers are working. Bad data is being rejected before it reaches the runtime. If this dashboard had shown a strong correlation it would have been a red flag.
- **AI_SEMANTIC failures are uniform across all five customers (6 each).** That looks like a systematic platform-side rate, not customer behavior. Worth confirming with the AI team but it does not warrant escalation today.
- **28 unresolved alerts and 19 unacknowledged.** Worth a triage sweep before end of day, but most are MEDIUM and LOW severity. Lower priority than the three issues above.
