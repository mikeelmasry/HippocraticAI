"""
HealthCo Operations Monitoring Dashboard
=========================================

Built for the on-call ops analyst. The goal here is not pretty charts, it is
fast triage: when an analyst opens this on a Monday morning they should be
able to answer three questions in under a minute.

  1. What is on fire right now?
  2. Why is it on fire? (cross-system correlation)
  3. Who do we escalate to?

Run: streamlit run dashboard.py
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------

DATA_DIR = Path(__file__).parent / "sample_data"

# Outcomes that count as "the call worked end to end". Hangups and no-availability
# are not great UX but they are not system failures, so I keep them out of the
# failure rate denominator. TIMEOUT, TOOL_ERROR, CALL_FAILED are real failures.
CALL_SUCCESS_OUTCOMES = {"SCHEDULED", "TRANSFER", "PATIENT_HANGUP", "NO_AVAILABILITY"}
CALL_HARD_FAILURES = {"TOOL_ERROR", "TIMEOUT", "CALL_FAILED"}

# Ingestion: WARNING_PROCEED still made it through, so I treat it as a soft
# success for top-line failure rate. SUCCESS+WARNING_PROCEED = data delivered.
INGESTION_SUCCESS = {"SUCCESS", "WARNING_PROCEED"}

st.set_page_config(
    page_title="HealthCo Ops Monitor",
    page_icon="🏥",
    layout="wide",
)


# ----------------------------------------------------------------------------
# Data loading (cached so the dashboard does not reparse on every interaction)
# ----------------------------------------------------------------------------

@st.cache_data
def load_data():
    """Load and lightly enrich all four data sources."""
    ingestion = pd.read_csv(DATA_DIR / "ingestion_logs.csv", parse_dates=["timestamp"])
    calls = pd.read_csv(DATA_DIR / "agent_call_outcomes.csv", parse_dates=["timestamp"])
    api = pd.read_csv(DATA_DIR / "api_health_metrics.csv", parse_dates=["timestamp"])
    with open(DATA_DIR / "system_alerts.json") as f:
        alerts = pd.DataFrame(json.load(f))
    alerts["timestamp"] = pd.to_datetime(alerts["timestamp"])

    # Derived columns I will reuse everywhere.
    ingestion["failed"] = ~ingestion["status"].isin(INGESTION_SUCCESS)
    ingestion["date"] = ingestion["timestamp"].dt.date
    ingestion["hour"] = ingestion["timestamp"].dt.hour

    calls["failed"] = ~calls["outcome"].isin(CALL_SUCCESS_OUTCOMES)
    calls["hard_failure"] = calls["outcome"].isin(CALL_HARD_FAILURES)
    calls["date"] = calls["timestamp"].dt.date
    calls["hour"] = calls["timestamp"].dt.hour

    api["date"] = api["timestamp"].dt.date
    alerts["date"] = alerts["timestamp"].dt.date

    return ingestion, calls, api, alerts


ingestion, calls, api, alerts = load_data()


# ----------------------------------------------------------------------------
# Anomaly detection helpers
# ----------------------------------------------------------------------------

def zscore_outliers(df, value_col, group_col, min_count_col=None, min_count=20, threshold=2.0):
    """
    Flag groups whose value is a z-score >= threshold outlier from the rest.
    I require a minimum sample size so we are not flagging providers with
    3 calls and 1 failure as "100% failure rate".
    """
    if min_count_col is not None:
        df = df[df[min_count_col] >= min_count].copy()
    if len(df) < 3:
        df["z"] = 0.0
        return df
    mu = df[value_col].mean()
    sigma = df[value_col].std() or 1.0
    df = df.copy()
    df["z"] = (df[value_col] - mu) / sigma
    return df


def rolling_failure_spike(df, time_col, fail_col, window="1H", threshold=2.0):
    """
    Bucket failures by hour and flag buckets that are z-score outliers vs the
    week. Useful for catching short bursts that get hidden in daily averages.
    """
    s = df.set_index(time_col)[fail_col].resample(window).agg(["sum", "count"])
    s["rate"] = s["sum"] / s["count"].replace(0, np.nan)
    s["z"] = (s["rate"] - s["rate"].mean()) / (s["rate"].std() or 1.0)
    s["spike"] = s["z"] >= threshold
    return s


# ----------------------------------------------------------------------------
# Top of page: the Monday morning briefing
# ----------------------------------------------------------------------------

st.title("🏥 HealthCo Operations Monitor")
st.caption("Window: 2026-02-09 to 2026-02-15 · Refreshes on data reload")

# Headline KPIs. These are the numbers I would put on a wall display.
col1, col2, col3, col4, col5 = st.columns(5)

ing_rate = ingestion["failed"].mean()
call_fail_rate = calls["failed"].mean()
unresolved = (~alerts["resolved"]).sum()
critical_unresolved = ((~alerts["resolved"]) & (alerts["severity"] == "CRITICAL")).sum()
cb_minutes = (api["circuit_breaker_status"] == "OPEN").sum() * 5  # 5-min snapshots

col1.metric("Ingestion failure rate", f"{ing_rate:.1%}", help="Excludes WARNING_PROCEED")
col2.metric("Call failure rate", f"{call_fail_rate:.1%}", help="Excludes hangups and no-availability")
col3.metric("Unresolved alerts", unresolved, delta=f"{critical_unresolved} CRITICAL", delta_color="inverse")
col4.metric("Circuit breaker open", f"{cb_minutes} min", help="Total minutes in OPEN state across the week")
col5.metric("Total batches / calls", f"{len(ingestion):,} / {len(calls):,}")

st.markdown("---")

# Auto-generated incident summary. I want the analyst to see the headlines
# without clicking anything.
with st.container(border=True):
    st.subheader("⚠️ Monday morning briefing")

    # Critical item 1: the Feb 13 incident window
    cb_open = api[api["circuit_breaker_status"] == "OPEN"]
    if len(cb_open) > 0:
        cb_start = cb_open["timestamp"].min()
        cb_end = cb_open["timestamp"].max()
        cb_window_calls = calls[(calls["timestamp"] >= cb_start) & (calls["timestamp"] <= cb_end)]
        cb_fail_rate = cb_window_calls["failed"].mean() if len(cb_window_calls) else 0
        st.error(
            f"**API DEGRADATION on {cb_start.strftime('%a %b %d')}**: Circuit breaker was OPEN from "
            f"{cb_start.strftime('%H:%M')} to {cb_end.strftime('%H:%M')} ({cb_minutes} min). "
            f"Call failure rate during this window: **{cb_fail_rate:.1%}** "
            f"(baseline {call_fail_rate:.1%}). {len(cb_window_calls)} calls affected."
        )

    # Critical item 2: customers with elevated ingestion failure
    cust_fail = ingestion.groupby("customer_id").agg(
        total=("batch_id", "count"), failed=("failed", "sum")
    )
    cust_fail["rate"] = cust_fail["failed"] / cust_fail["total"]
    worst = cust_fail.sort_values("rate", ascending=False).head(2)
    for cid, row in worst.iterrows():
        if row["rate"] > 0.30:
            st.warning(
                f"**{cid}** ingestion failure rate is **{row['rate']:.1%}** "
                f"({int(row['failed'])}/{int(row['total'])} batches). Sustained customer issue, recommend escalation."
            )

    # Critical item 3: provider outliers
    prov = calls.groupby("provider_id").agg(total=("call_id", "count"), failed=("failed", "sum"))
    prov["rate"] = prov["failed"] / prov["total"]
    prov_z = zscore_outliers(prov.reset_index(), "rate", "provider_id",
                              min_count_col="total", min_count=20, threshold=2.0)
    severe = prov_z[prov_z["z"] >= 2.0].sort_values("z", ascending=False)
    if len(severe) > 0:
        names = ", ".join(f"{r.provider_id} ({r.rate:.0%})" for r in severe.itertuples())
        st.warning(
            f"**Provider failure outliers (z >= 2)**: {names}. "
            f"Suggests provider-specific tool integration or scheduling rule issues."
        )


# ----------------------------------------------------------------------------
# Tabs for the deep dives
# ----------------------------------------------------------------------------

tab_ing, tab_calls, tab_alerts, tab_corr, tab_anom, tab_actions = st.tabs([
    "📥 Ingestion Health",
    "📞 Agent Calls",
    "🚨 Alerts",
    "🔗 Cross-System",
    "🔍 Anomaly Detection",
    "✅ Action Plan",
])


# ----------------------------------------------------------------------------
# Tab 1: Ingestion Health
# ----------------------------------------------------------------------------

with tab_ing:
    st.subheader("Ingestion success and failure")

    c1, c2 = st.columns([3, 2])

    with c1:
        # Stacked bar of statuses by day. I keep status grouped by severity color.
        status_order = ["SUCCESS", "WARNING_PROCEED", "VALIDATION_FAILED",
                        "PARSE_ERROR", "TIMEOUT", "BLOCKER"]
        daily = ingestion.groupby(["date", "status"]).size().reset_index(name="count")
        fig = px.bar(daily, x="date", y="count", color="status",
                     category_orders={"status": status_order},
                     color_discrete_map={
                         "SUCCESS": "#2ecc71", "WARNING_PROCEED": "#f1c40f",
                         "VALIDATION_FAILED": "#e67e22", "PARSE_ERROR": "#e74c3c",
                         "TIMEOUT": "#c0392b", "BLOCKER": "#8e44ad",
                     },
                     title="Daily ingestion outcomes")
        fig.update_layout(height=380, xaxis_title="", yaxis_title="Batches")
        st.plotly_chart(fig, use_container_width=True)

    with c2:
        # Failure rate by customer. The bars are sorted so the worst offender
        # is at the top, which is what the analyst is looking for.
        fig = px.bar(cust_fail.reset_index().sort_values("rate"),
                     x="rate", y="customer_id", orientation="h",
                     text=cust_fail.reset_index().sort_values("rate")["rate"].apply(lambda x: f"{x:.1%}"),
                     title="Failure rate by customer")
        fig.update_traces(textposition="outside", marker_color="#e74c3c")
        fig.update_layout(height=380, xaxis_tickformat=".0%", xaxis_title="", yaxis_title="")
        st.plotly_chart(fig, use_container_width=True)

    st.subheader("Validation layer breakdown")
    st.caption(
        "Where in the pipeline are batches dying? A customer with mostly SCHEMA failures "
        "means their file format is broken. Mostly BUSINESS_RULE means their data is internally inconsistent. "
        "AI_SEMANTIC failures suggest semantic conflicts the engine flagged."
    )
    layer_pivot = pd.crosstab(
        ingestion.dropna(subset=["validation_layer_failed"])["customer_id"],
        ingestion.dropna(subset=["validation_layer_failed"])["validation_layer_failed"],
    )
    fig = px.imshow(layer_pivot, text_auto=True, aspect="auto",
                    color_continuous_scale="Reds",
                    title="Validation layer failures by customer (count)")
    fig.update_layout(height=300)
    st.plotly_chart(fig, use_container_width=True)

    # The CUS-103 BUSINESS_RULE finding gets surfaced explicitly.
    layer_max = layer_pivot.stack().idxmax()
    layer_max_val = layer_pivot.stack().max()
    layer_total = layer_pivot[layer_max[1]].sum()
    if layer_max_val / max(layer_total, 1) >= 0.40:
        st.info(
            f"💡 **{layer_max[0]}** accounts for **{layer_max_val}/{layer_total} "
            f"({layer_max_val/layer_total:.0%})** of all {layer_max[1]} failures across all customers. "
            f"This is a customer-specific data quality issue, not a platform bug."
        )


# ----------------------------------------------------------------------------
# Tab 2: Agent Calls
# ----------------------------------------------------------------------------

with tab_calls:
    st.subheader("Call outcomes over time")

    # Outcome distribution by day, normalized so the analyst can see whether
    # a given day was unusually bad (rate matters more than count here).
    daily_calls = calls.groupby(["date", "outcome"]).size().reset_index(name="count")
    outcome_order = ["SCHEDULED", "TRANSFER", "NO_AVAILABILITY", "PATIENT_HANGUP",
                     "TOOL_ERROR", "TIMEOUT", "CALL_FAILED"]
    fig = px.bar(daily_calls, x="date", y="count", color="outcome",
                 category_orders={"outcome": outcome_order},
                 color_discrete_map={
                     "SCHEDULED": "#2ecc71", "TRANSFER": "#3498db",
                     "NO_AVAILABILITY": "#95a5a6", "PATIENT_HANGUP": "#bdc3c7",
                     "TOOL_ERROR": "#e74c3c", "TIMEOUT": "#c0392b", "CALL_FAILED": "#8e44ad",
                 },
                 title="Daily call outcomes")
    fig.update_layout(height=350, xaxis_title="", yaxis_title="Calls")
    st.plotly_chart(fig, use_container_width=True)

    c1, c2 = st.columns(2)

    with c1:
        # Failure rate by customer. Less variance here than ingestion, but
        # worth surfacing.
        cust_calls = calls.groupby("customer_id").agg(
            total=("call_id", "count"), failed=("failed", "sum")
        )
        cust_calls["rate"] = cust_calls["failed"] / cust_calls["total"]
        fig = px.bar(cust_calls.reset_index().sort_values("rate"),
                     x="rate", y="customer_id", orientation="h",
                     title="Call failure rate by customer",
                     text=cust_calls.reset_index().sort_values("rate")["rate"].apply(lambda x: f"{x:.1%}"))
        fig.update_traces(textposition="outside", marker_color="#e67e22")
        fig.update_layout(height=320, xaxis_tickformat=".0%", xaxis_title="", yaxis_title="")
        st.plotly_chart(fig, use_container_width=True)

    with c2:
        # Top failing providers, with z-score so the analyst sees which ones
        # are statistically out of band.
        st.markdown("**Provider failure outliers (z-score)**")
        st.dataframe(
            prov_z[prov_z["z"] >= 1.5].sort_values("z", ascending=False)[
                ["provider_id", "total", "failed", "rate", "z"]
            ].style.format({"rate": "{:.1%}", "z": "{:.2f}"}),
            hide_index=True,
            height=320,
        )

    # Latency check. The p99 in api_health_metrics tracks the API. The
    # call_duration_s in this file is end-to-end. Median is more honest than mean.
    st.subheader("Call latency by hour")
    hourly_lat = calls.groupby("hour")["api_latency_ms"].agg(["median", "mean", "count"]).reset_index()
    fig = px.line(hourly_lat, x="hour", y=["median", "mean"],
                  title="API latency by hour of day (ms)",
                  labels={"value": "ms", "variable": "stat"})
    fig.update_layout(height=300)
    st.plotly_chart(fig, use_container_width=True)


# ----------------------------------------------------------------------------
# Tab 3: Alerts
# ----------------------------------------------------------------------------

with tab_alerts:
    st.subheader("Alert summary")

    c1, c2, c3 = st.columns(3)
    sev_counts = alerts["severity"].value_counts()
    c1.metric("CRITICAL", sev_counts.get("CRITICAL", 0))
    c2.metric("HIGH", sev_counts.get("HIGH", 0))
    c3.metric("Unresolved + Unack", int((~alerts["resolved"] & ~alerts["acknowledged"]).sum()))

    c1, c2 = st.columns(2)

    with c1:
        sev_type = alerts.groupby(["alert_type", "severity"]).size().reset_index(name="count")
        fig = px.bar(sev_type, x="count", y="alert_type", color="severity", orientation="h",
                     color_discrete_map={"CRITICAL": "#c0392b", "HIGH": "#e67e22",
                                          "MEDIUM": "#f1c40f", "LOW": "#95a5a6"},
                     title="Alerts by type and severity")
        fig.update_layout(height=400, yaxis_title="", xaxis_title="Alerts")
        st.plotly_chart(fig, use_container_width=True)

    with c2:
        # Alert volume by day shows incident clustering.
        alert_daily = alerts.groupby(["date", "severity"]).size().reset_index(name="count")
        fig = px.bar(alert_daily, x="date", y="count", color="severity",
                     color_discrete_map={"CRITICAL": "#c0392b", "HIGH": "#e67e22",
                                          "MEDIUM": "#f1c40f", "LOW": "#95a5a6"},
                     title="Alerts per day")
        fig.update_layout(height=400, xaxis_title="", yaxis_title="Alerts")
        st.plotly_chart(fig, use_container_width=True)

    st.subheader("Open alerts (unresolved)")
    open_alerts = alerts[~alerts["resolved"]].sort_values(
        ["severity", "timestamp"],
        key=lambda s: s.map({"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}) if s.name == "severity" else s,
    )
    st.dataframe(
        open_alerts[["timestamp", "severity", "alert_type", "system", "customer_id",
                     "message", "acknowledged"]],
        hide_index=True,
        height=300,
    )


# ----------------------------------------------------------------------------
# Tab 4: Cross-system correlation
# ----------------------------------------------------------------------------

with tab_corr:
    st.subheader("Circuit breaker overlay vs call failures")
    st.caption(
        "The cleanest cross-system signal in this dataset. When the API's circuit breaker "
        "trips OPEN, downstream agent calls fail at much higher rates. This is the chart "
        "that tells the on-call team 'the API team owns this incident, not us'."
    )

    # Resample calls to 30-min buckets and compute failure rate, then overlay
    # the circuit breaker state and the API error rate.
    bucket = "30min"
    calls_bucket = (calls.set_index("timestamp")[["failed"]]
                    .resample(bucket)
                    .agg(["sum", "count"]))
    calls_bucket.columns = ["fails", "total"]
    calls_bucket["rate"] = calls_bucket["fails"] / calls_bucket["total"].replace(0, np.nan)

    api_bucket = (api.set_index("timestamp")[["error_rate_pct"]]
                  .resample(bucket).mean())
    cb_bucket = (api.set_index("timestamp")
                 .assign(open=lambda d: (d["circuit_breaker_status"] == "OPEN").astype(int))
                 [["open"]].resample(bucket).max())

    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_trace(
        go.Scatter(x=calls_bucket.index, y=calls_bucket["rate"],
                   name="Call failure rate", line=dict(color="#e74c3c", width=2)),
        secondary_y=False,
    )
    fig.add_trace(
        go.Scatter(x=api_bucket.index, y=api_bucket["error_rate_pct"] / 100,
                   name="API error rate", line=dict(color="#3498db", width=1, dash="dot")),
        secondary_y=False,
    )
    # Shade the circuit breaker OPEN windows.
    for ts, val in cb_bucket["open"].items():
        if val == 1:
            fig.add_vrect(x0=ts, x1=ts + pd.Timedelta(bucket),
                          fillcolor="red", opacity=0.15, line_width=0)
    fig.update_yaxes(title_text="Failure rate", tickformat=".0%", secondary_y=False)
    fig.update_layout(height=420, title="Call failures + API error rate (red bands = circuit breaker OPEN)")
    st.plotly_chart(fig, use_container_width=True)

    # Side-by-side comparison: in-window vs out-of-window failure rates.
    st.subheader("In-window vs out-of-window comparison")
    cb_open = api[api["circuit_breaker_status"] == "OPEN"]
    if len(cb_open) > 0:
        cb_windows = []
        # Build contiguous windows from the 5-min snapshots.
        cb_open = cb_open.sort_values("timestamp").reset_index(drop=True)
        cb_open["gap"] = cb_open["timestamp"].diff().dt.total_seconds() > 600
        cb_open["window_id"] = cb_open["gap"].cumsum()
        for _, grp in cb_open.groupby("window_id"):
            cb_windows.append((grp["timestamp"].min(), grp["timestamp"].max() + pd.Timedelta(minutes=5)))

        in_mask = pd.Series(False, index=calls.index)
        for s, e in cb_windows:
            in_mask |= (calls["timestamp"] >= s) & (calls["timestamp"] <= e)

        in_calls = calls[in_mask]
        out_calls = calls[~in_mask]

        comp = pd.DataFrame({
            "Window": ["Circuit breaker OPEN", "Normal operation"],
            "Calls": [len(in_calls), len(out_calls)],
            "Failure rate": [in_calls["failed"].mean(), out_calls["failed"].mean()],
            "TOOL_ERROR rate": [
                (in_calls["outcome"] == "TOOL_ERROR").mean(),
                (out_calls["outcome"] == "TOOL_ERROR").mean(),
            ],
            "TIMEOUT rate": [
                (in_calls["outcome"] == "TIMEOUT").mean(),
                (out_calls["outcome"] == "TIMEOUT").mean(),
            ],
        })
        st.dataframe(
            comp.style.format({"Failure rate": "{:.1%}", "TOOL_ERROR rate": "{:.1%}", "TIMEOUT rate": "{:.1%}"}),
            hide_index=True,
        )

    # Customer-level cross-system view: do customers with bad ingestion
    # also have bad calls? Useful to see if it is the same root or different.
    st.subheader("Customer health: ingestion vs calls")
    cross = cust_fail.rename(columns={"rate": "ing_fail_rate"}).join(
        cust_calls.rename(columns={"rate": "call_fail_rate"})[["call_fail_rate"]]
    ).reset_index()
    fig = px.scatter(cross, x="ing_fail_rate", y="call_fail_rate",
                     text="customer_id", size_max=20,
                     title="Customer failure rates: ingestion (x) vs calls (y)")
    fig.update_traces(textposition="top center", marker=dict(size=14, color="#3498db"))
    fig.update_xaxes(tickformat=".0%", title="Ingestion failure rate")
    fig.update_yaxes(tickformat=".0%", title="Call failure rate")
    fig.update_layout(height=380)
    st.plotly_chart(fig, use_container_width=True)
    st.caption(
        "Note: customers with high ingestion failure rates do NOT have proportionally "
        "higher call failure rates here. That tells me the validation layers are doing "
        "their job (bad data is being caught before it reaches the agent runtime). "
        "The call failures are mostly driven by API and provider issues, not data quality."
    )


# ----------------------------------------------------------------------------
# Tab 5: Anomaly Detection
# ----------------------------------------------------------------------------

with tab_anom:
    st.subheader("Statistical anomaly detection")
    st.caption(
        "Two methods running here: z-score outlier detection on aggregate failure rates, "
        "and rolling-window spike detection on the time series."
    )

    st.markdown("### 1. Provider failure z-scores")
    st.markdown(
        "Providers with at least 20 calls. Z >= 2 means they are statistically out of band "
        "compared to peers and worth investigating."
    )
    st.dataframe(
        prov_z.sort_values("z", ascending=False).head(15)[
            ["provider_id", "total", "failed", "rate", "z"]
        ].style.format({"rate": "{:.1%}", "z": "{:.2f}"})
        .background_gradient(subset=["z"], cmap="Reds"),
        hide_index=True,
    )

    st.markdown("### 2. Hourly call failure spikes")
    st.markdown(
        "Hourly buckets where the failure rate is >=2 standard deviations above the weekly mean. "
        "These are the moments an on-call would have wanted to be paged."
    )
    spike = rolling_failure_spike(calls, "timestamp", "failed", window="1H", threshold=2.0)
    spike_hits = spike[spike["spike"]].copy()
    if len(spike_hits) > 0:
        spike_hits = spike_hits.reset_index().rename(columns={"timestamp": "hour"})
        st.dataframe(
            spike_hits[["hour", "sum", "count", "rate", "z"]]
            .rename(columns={"sum": "fails", "count": "calls"})
            .style.format({"rate": "{:.1%}", "z": "{:.2f}"}),
            hide_index=True,
            height=240,
        )

    st.markdown("### 3. Customer-validation-layer concentration")
    st.markdown(
        "For each (customer, layer) pair, what share of all failures in that layer "
        "comes from this customer? High concentration = customer-specific issue."
    )
    layer_share = layer_pivot.div(layer_pivot.sum(axis=0), axis=1)
    fig = px.imshow(layer_share, text_auto=".0%", aspect="auto",
                    color_continuous_scale="Oranges",
                    title="Share of layer failures by customer")
    fig.update_layout(height=300)
    st.plotly_chart(fig, use_container_width=True)


# ----------------------------------------------------------------------------
# Tab 6: Action plan
# ----------------------------------------------------------------------------

with tab_actions:
    st.subheader("Recommended on-call actions, prioritized")

    st.markdown("""
    ### 🔴 Priority 1 · Confirm the Feb 13 API incident is fully resolved
    **Finding**: Circuit breaker was OPEN for ~4.5 hours on Feb 13 (14:00-18:55).
    Call failure rate during the window was 27.4% vs 16.5% baseline. 22 alerts fired
    that day, 4 of them CIRCUIT_BREAKER_OPEN at CRITICAL severity.

    **Action**: Page the Platform API team. Verify the underlying cause was patched,
    not just that the breaker re-closed. Pull the post-incident review. Confirm no
    data was silently dropped during the window (check batch reconciliation alerts).

    ---

    ### 🟠 Priority 2 · Escalate CUS-103 to the integrations team
    **Finding**: CUS-103 has a 39% ingestion failure rate, with 23 BUSINESS_RULE
    failures (vs 4-9 for every other customer). 18 of those 23 failures clustered
    on Feb 10-11.

    **Action**: This is not a platform issue, the validation layer is working as
    designed. Open a ticket with CUS-103's integration owner. Pull a sample of
    their failed batches from Feb 10-11 to see what business rule they violated
    (likely scheduling coherence or capacity). Schedule a customer call.

    ---

    ### 🟡 Priority 3 · Investigate provider PRV-012 (and PRV-007)
    **Finding**: PRV-012 is a z=3.05 outlier on call failure rate (40.5% vs 16.4%
    population mean across providers with 20+ calls). PRV-007 is z=2.01 at 32.3%.

    **Action**: This looks like provider-specific tool integration breakage. Pull
    the workflow_steps_completed distribution and error_codes for these two
    providers. If they are failing at the same workflow step, it is a provider
    config issue. If randomly distributed, it is a data quality issue with that
    provider's record.

    ---

    ### 🟢 Watch list
    - **28 unresolved alerts** on the books (19 unacknowledged). Worth a sweep
      before end of day to ack or close.
    - **Feb 12-13 alert volume** was elevated (25 + 22 alerts vs ~15 baseline).
      Worth checking whether this represents a real spike or a noisier monitoring
      config that needs tuning.
    - **AI_SEMANTIC failures are uniform across customers** (6 each). That looks
      like a systematic platform-side rate, not a customer behavior. Confirm with
      the AI team that this is expected.
    """)


st.markdown("---")
st.caption("Built for the Operations Analyst assessment · Data window 2026-02-09 to 2026-02-15")
