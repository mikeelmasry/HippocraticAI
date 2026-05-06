# HealthCo Operations Monitoring Dashboard

A Streamlit dashboard for triaging the HealthCo data ingestion pipeline and AI agent call runtime over the Feb 9-15, 2026 window.

## Setup

```bash
pip install -r requirements.txt
```

## Run

```bash
streamlit run dashboard.py
```

The app opens at `http://localhost:8501`. All four sample data files are expected in `sample_data/` next to `dashboard.py`.

## Project structure

```
.
├── dashboard.py           # Streamlit app
├── requirements.txt
├── README.md
├── FINDINGS.md            # Top 3 issues and recommended actions
└── sample_data/
    ├── ingestion_logs.csv
    ├── agent_call_outcomes.csv
    ├── api_health_metrics.csv
    └── system_alerts.json
```

## Approach

I built this around the question an on-call analyst actually asks on Monday morning: what is broken, why, and who do I escalate to. The dashboard is structured to answer those in order.

The top of the page is a fixed briefing panel. Five headline KPIs and an auto-generated incident summary that surfaces the most important findings without needing any clicks. The idea is that if the analyst only has 30 seconds, they get the right picture from the briefing alone.

Below that, six tabs go progressively deeper.

1. **Ingestion Health.** Daily outcome stacks, per-customer failure rates, and a heatmap of validation layer failures by customer. The heatmap is the key chart here, it surfaces customer-specific issues like CUS-103's BUSINESS_RULE concentration that a simple bar chart would hide.
2. **Agent Calls.** Outcome distribution over time, customer failure rates, and a z-score table for provider outliers.
3. **Alerts.** Severity counts, type breakdown, daily volume, and an open alerts table for triage.
4. **Cross-System.** The most operationally valuable view. Overlays call failure rate, API error rate, and circuit breaker OPEN windows on a single timeline. Also includes a customer scatter plot of ingestion vs call failure rates.
5. **Anomaly Detection.** Z-score outliers on providers, rolling-window spike detection on hourly call failures, and a customer-validation-layer concentration heatmap. Statistical methods, not just visual inspection.
6. **Action Plan.** A prioritized list of the top issues with specific recommended next steps for each.

## Anomaly detection methods

Two statistical methods do the heavy lifting:

- **Z-score outlier detection** on aggregate failure rates per provider, with a minimum sample threshold of 20 calls so we don't flag tiny groups with one bad call as 100% failures.
- **Rolling 1-hour window spike detection** on call failures, flagging buckets that are 2+ standard deviations above the weekly mean.

Both methods surfaced real issues in the data, not just the obvious customer-level differences.

## Notes on definitions

- **Ingestion failure** excludes `WARNING_PROCEED` since that data still flows through. `SUCCESS` and `WARNING_PROCEED` count as delivered.
- **Call failure** excludes `PATIENT_HANGUP` and `NO_AVAILABILITY`. Those are not great UX outcomes but they're not system failures, they happen with healthy infrastructure.
- **Hard call failures** (`TOOL_ERROR`, `TIMEOUT`, `CALL_FAILED`) are the ones that should fire alerts.
