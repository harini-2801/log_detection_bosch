"""Agent 2 views. They only display what Agent 2 and the evaluation script wrote."""

import altair as alt
import pandas as pd
import streamlit as st

import ui

METRICS = {"log_count": "Log records", "error_count": "Errors", "warn_count": "Warnings",
           "p95_latency_ms": "p95 latency (ms)"}
METRIC_COLORS = {"log_count": ui.VIOLET, "error_count": ui.CRITICAL, "warn_count": ui.WARNING,
                 "p95_latency_ms": ui.AQUA}
SCORES = ("precision", "recall", "f1")


def label(detector: str) -> str:
    return ui.DETECTORS.get(detector, (detector,))[0]


def _ready(ds) -> bool:
    if ds.has_anomalies():
        return True
    st.info("Agent 2 has not run on this dataset yet. Run this, then refresh:")
    st.code(f"python -m logpulse.agent2 --dataset {ds.name}", language="powershell")
    return False


def command_center(ds, get):
    if not _ready(ds):
        return
    totals, summary = get.anomaly_totals(), get.agent2_report("run_summary") or {}
    levels = {r["label"]: r["signals"] for r in totals["severity"]}
    ui.cards([
        ("Incidents", f"{totals['incidents']:,}", "grouped from signals", ui.VIOLET),
        ("Detectors agree", f"{totals['agreed']:,}", "incidents seen by 2 or more", ui.AQUA),
        ("Strong incidents", f"{totals['strong']:,}", "seen by 3 or more", ui.MAGENTA),
        ("Signals", f"{totals['signals']:,}", f"{len(totals['detectors'])} detectors fired",
         ui.BLUE),
        ("High severity", f"{levels.get('high', 0):,}", "far above threshold", ui.CRITICAL),
        ("Run time", f"{summary.get('seconds', '–')} s", "Agent 2, whole dataset", ui.YELLOW),
    ])
    ui.section("How Agent 2 works")
    ui.flow([("Window", f"{ds.window_minutes()}-minute counts per service"),
             ("Detect", "five independent detectors"),
             ("Threshold", "set from unlabelled data"),
             ("Evidence", "raw lines with file and line"),
             ("Group", "nearby signals become incidents"),
             ("Rank", "more detectors agreeing ranks higher")])

    bucket, rows = get.signal_buckets()
    if not rows:
        st.success("No anomaly was signalled in this dataset.")
        return
    frame = pd.DataFrame(rows)
    names = [d for d in ui.DETECTORS if d in set(frame["detector"])]
    frame["name"] = frame["detector"].map(label)

    left, right = st.columns([1, 1])
    with left:
        ui.section("Signals by detector")
        counts = [{"name": label(r["detector"]), "signals": r["signals"]}
                  for r in totals["detectors"]]
        ui.bars(counts, "name", "signals",
                colors={label(n): ui.DETECTORS[n][1] for n in names})
    with right:
        ui.section("Share of signals", "Same colours as the bars")
        share = pd.DataFrame(counts)
        ui.show(alt.Chart(share).mark_arc(innerRadius=62, outerRadius=105, padAngle=0.02,
                                          cornerRadius=4).encode(
            theta="signals:Q",
            color=alt.Color("name:N", scale=ui.detector_scale(names), legend=None),
            tooltip=["name:N", "signals:Q"]).properties(height=250))

    ui.section("When did it happen?", f"Signals per {bucket}, stacked by detector. Times are UTC.")
    unit = "yearmonthdate" if bucket == "day" else "yearmonthdatehours"
    ui.show(alt.Chart(frame).mark_bar().encode(
        x=alt.X(f"{unit}(time):T", title=None),
        y=alt.Y("sum(signals):Q", title="signals"),
        color=alt.Color("name:N", scale=ui.detector_scale(names)),
        tooltip=[alt.Tooltip(f"{unit}(time):T", title="time"), "name:N",
                 alt.Tooltip("sum(signals):Q", title="signals")]).properties(height=260))

    ui.section("Heat map: which service, when", "Brighter means more signals")
    ui.show(alt.Chart(frame).mark_rect(cornerRadius=3).encode(
        x=alt.X(f"{unit}(time):O", title=None, axis=alt.Axis(labelOverlap=True)),
        y=alt.Y("service:N", title=None),
        color=alt.Color("sum(signals):Q", legend=alt.Legend(title="signals"),
                        scale=alt.Scale(type="symlog",
                                        range=["#23235a", "#3b3ba8", "#7a5fe0", "#e24d8b",
                                               "#ffc857"])),
        tooltip=[alt.Tooltip(f"{unit}(time):O", title="time"), "service:N",
                 alt.Tooltip("sum(signals):Q", title="signals")])
        .properties(height=max(frame["service"].nunique() * 34, 90)))


def timeline(ds, get):
    if not _ready(ds):
        return
    left, middle = st.columns(2)
    service = left.selectbox("Service", get.metric_services(), key=f"{ds.name}-tl-service")
    days = get.signal_days(service)
    options = [None] + [d["day"] for d in days]
    counts = {d["day"]: d["signals"] for d in days}
    day = middle.selectbox(
        "Period (busiest days first)", options, key=f"{ds.name}-tl-{service}",
        index=1 if len(options) > 1 else 0,
        format_func=lambda d: "Whole dataset" if d is None else f"{d} · {counts[d]} signals")
    metric = st.radio("Measure", list(METRICS), format_func=METRICS.get, horizontal=True)
    data = get.timeline(service, day)
    frame = pd.DataFrame(data["metrics"])
    if frame.empty or frame[metric].isna().all():
        st.info("This service has no values for that measure in this period.")
        return
    ui.section(METRICS[metric], f"{service} · {data['grain']} · UTC. Diamonds below mark signals.")
    frame[metric] = pd.to_numeric(frame[metric])
    main = alt.Chart(frame).mark_bar(color=METRIC_COLORS[metric], orient="vertical").encode(
        x=alt.X("start:T", title=None), x2="end",
        y=alt.Y(f"{metric}:Q", title=METRICS[metric]),
        tooltip=[alt.Tooltip("start:T", format="%d %b %H:%M"),
                 alt.Tooltip(f"{metric}:Q", title=METRICS[metric], format=",.0f")]
    ).properties(height=270)
    marks = pd.DataFrame(data["marks"])
    if marks.empty:
        ui.show(main)
        st.caption("No signals for this service in this period.")
        return
    marks["name"] = marks["detector"].map(label)
    names = [d for d in ui.DETECTORS if d in set(marks["detector"])]
    strip = alt.Chart(marks).mark_point(filled=True, size=120, shape="diamond",
                                        opacity=0.95).encode(
        x=alt.X("time:T", title=None),
        y=alt.Y("name:N", title=None),
        color=alt.Color("name:N", scale=ui.detector_scale(names), legend=None),
        tooltip=[alt.Tooltip("time:T", format="%d %b %H:%M"), "name:N", "signals:Q"]
    ).properties(height=34 * len(names) + 10)
    ui.show(alt.vconcat(main, strip, spacing=8).resolve_scale(x="shared"))


def explain(s: dict) -> str:
    kind, seen, usual = s["detector_type"], s["observed_value"], s["baseline_value"]
    if kind == "zscore":
        what = METRICS.get(s["metric"], s["metric"]).lower()
        return f"{what} reached {seen:,.0f}; recent windows were typically {usual:,.0f}."
    if kind == "rare_template":
        before = ("never seen before" if not usual
                  else f"against {usual:,.0f} in all earlier history")
        return (f"Template {', '.join(s['template_ids'][:3])} appeared {seen:,.0f} time(s), "
                f"{before}.")
    if kind == "timing":
        return (f"VM {s['entity_id']}: one step took {seen:.1f} s; healthy VMs typically take "
                f"{usual:.1f} s.")
    if kind == "isoforest":
        return (f"This window's mix of volume, errors and templates is unusual "
                f"(score {s['score']:.2f}, typical {usual:.2f}).")
    return f"{seen:,.0f} record(s) with severity CRITICAL or FATAL."


def incidents(ds, get):
    if not _ready(ds):
        return
    left, middle, right = st.columns([3, 2, 2])
    picked = left.multiselect("Detectors", list(ui.DETECTORS), format_func=label,
                              key=f"{ds.name}-inc-detectors")
    agree = middle.slider("At least this many detectors agree", 1, 4, 1, key=f"{ds.name}-agree")
    service = right.selectbox("Service", [""] + get.metric_services(),
                              format_func=lambda s: s or "All", key=f"{ds.name}-inc-service")
    rows = get.incidents(tuple(picked), agree, service)
    if not rows:
        st.info("No incident matches these filters.")
        return
    ui.section("Ranked incidents", f"{len(rows)} shown (up to 200). Select a row for evidence.")
    view = [{"rank": r["rank"],
             "severity": f"{ui.LEVELS[r['severity']][1]} {r['severity']}",
             "service": r["service"], "start (UTC)": r["start_utc"], "minutes": r["minutes"],
             "detectors": " ".join(ui.DETECTORS[d][2] for d in r["detectors"]),
             "agree": r["detector_count"], "signals": r["signal_count"]} for r in rows]
    event = st.dataframe(view, width="stretch", hide_index=True, on_select="rerun",
                         selection_mode="single-row", height=320,
                         key=f"inc-{ds.name}-{picked}-{agree}-{service}")
    chosen = rows[event.selection.rows[0] if event.selection.rows else 0]

    ui.section(f"Incident #{chosen['rank']} · {chosen['service']} · {chosen['start_utc']} UTC")
    color, icon = ui.LEVELS[chosen["severity"]]
    ui.html(ui.pill(f"{chosen['severity']} severity", color, icon) + "".join(
        ui.pill(label(d), ui.DETECTORS[d][1], ui.DETECTORS[d][2]) for d in chosen["detectors"]))
    signals = get.incident_signals(chosen["anomaly_ids"])
    if chosen["signal_count"] > len(signals):
        st.caption(f"Showing {len(signals)} of {chosen['signal_count']} signals.")
    for position, s in enumerate(signals):
        kind = s["detector_type"]
        ui.signal_card(kind, f"{ui.DETECTORS[kind][2]} {label(kind)} · {s['start_utc']}",
                       explain(s))
        with st.expander("Evidence log lines", expanded=position == 0):
            st.code("\n".join(f"[{ref}]  {text}" for ref, text in
                              zip(s["evidence_refs"], s["evidence_snippets"])),
                    language=None, wrap_lines=True)


def vm_timing(ds, get):
    if not _ready(ds):
        return
    vms = get.vm_durations()
    if not vms:
        st.info("This dataset has no VM instance IDs, so there is no step timing to show. "
                "Choose OpenStack.")
        return
    flagged = get.vm_flagged()
    frame = pd.DataFrame(vms)
    frame["status"] = ["Flagged: slow step" if f else "Not flagged" for f in frame["flagged"]]
    ui.cards([
        ("VM instances", f"{len(vms):,}", "with at least one event", ui.BLUE),
        ("Flagged", f"{len(flagged):,}", "one step unusually slow", ui.MAGENTA),
        ("Median lifetime", f"{frame['seconds'].median():.1f} s", "first to last event", ui.AQUA),
        ("Longest", f"{frame['seconds'].max():.1f} s", "first to last event", ui.YELLOW),
    ])
    ui.section("Every VM's lifetime", "Each dot is one VM. Flagged ones are larger and pink.")
    ui.show(alt.Chart(frame).mark_circle().encode(
        x=alt.X("seconds:Q", title="seconds from first to last event (compressed scale)",
                scale=alt.Scale(type="symlog", constant=60),
                axis=alt.Axis(values=[0, 15, 30, 45, 60, 75, 120, 600, 3600, 36000])),
        y=alt.Y("source_file:N", title=None),
        yOffset=alt.YOffset("jitter:Q"),
        color=alt.Color("status:N", scale=alt.Scale(
            domain=["Not flagged", "Flagged: slow step"], range=[ui.BLUE, ui.MAGENTA])),
        size=alt.Size("flagged:N", legend=None, scale=alt.Scale(domain=[False, True],
                                                                range=[28, 150])),
        opacity=alt.condition("datum.flagged", alt.value(1), alt.value(0.45)),
        tooltip=["instance_id:N", alt.Tooltip("seconds:Q", format=".1f"), "events:Q"]
    ).transform_calculate(jitter="random()").properties(height=270))
    if not flagged:
        return
    ui.section("Flagged VMs", "Select a row to see its steps")
    event = st.dataframe(flagged, width="stretch", hide_index=True, on_select="rerun",
                         selection_mode="single-row", key=f"vm-{ds.name}", height=260)
    chosen = flagged[event.selection.rows[0] if event.selection.rows else 0]["instance_id"]
    steps = pd.DataFrame(get.vm_steps(chosen))
    if steps.empty:
        return
    steps["name"] = [f"{p:02d} · {s[:46]}" for p, s in zip(steps["position"], steps["step"])]
    long = pd.concat([
        steps.assign(series="This VM", value=steps["seconds"]),
        steps.assign(series="Typical VM", value=steps["median_seconds"])])
    ui.section(f"Step by step: {chosen}", "Seconds since the previous event of the same VM")
    ui.show(alt.Chart(long).mark_bar(cornerRadiusEnd=3).encode(
        y=alt.Y("name:N", sort=list(steps["name"]), title=None),
        yOffset=alt.YOffset("series:N", sort=["This VM", "Typical VM"]),
        x=alt.X("value:Q", title="seconds"),
        color=alt.Color("series:N", scale=alt.Scale(domain=["This VM", "Typical VM"],
                                                    range=[ui.MAGENTA, ui.BLUE])),
        tooltip=["name:N", "series:N", alt.Tooltip("value:Q", format=".2f")]
    ).properties(height=len(steps) * 26))


def _score_chart(rows: list[dict], order: list[str]):
    long = pd.DataFrame([{"detector": r["detector"], "measure": m, "value": r[m]}
                         for r in rows for m in SCORES])
    base = alt.Chart(long).encode(
        y=alt.Y("detector:N", sort=order, title=None),
        yOffset=alt.YOffset("measure:N", sort=list(SCORES)),
        x=alt.X("value:Q", scale=alt.Scale(domain=[0, 1.1]), title=None,
                axis=alt.Axis(format="%")),
        tooltip=["detector:N", "measure:N", alt.Tooltip("value:Q", format=".2f")])
    bars = base.mark_bar(cornerRadiusEnd=3).encode(
        color=alt.Color("measure:N", sort=list(SCORES), scale=alt.Scale(
            domain=list(SCORES), range=[ui.BLUE, ui.ORANGE, ui.AQUA])))
    text = base.mark_text(align="left", dx=4, color=ui.INK, fontSize=10).encode(
        text=alt.Text("value:Q", format=".2f"))
    ui.show((bars + text).properties(height=len(order) * 62))


def scorecard(ds, get):
    result = get.agent2_report("evaluation")
    if not result:
        st.info("No evaluation is recorded for this dataset. It needs ground-truth labels:")
        st.code(f"python scripts/evaluate_anomalies.py {ds.name}", language="powershell")
        return
    if "timing" in result:
        _openstack_score(result)
    else:
        _bgl_score(ds, result)


def _openstack_score(result: dict):
    timing = result["timing"]
    chosen = timing["by_quantile"].get("0.99") or next(iter(timing["by_quantile"].values()))
    ui.cards([
        ("Faulty VMs found", f"{chosen['tp']} of {timing['labelled']}", "slow-step detector",
         ui.AQUA),
        ("False alarms", f"{chosen['fp']}", f"among {timing['test_instances']} VMs", ui.ORANGE),
        ("Precision", f"{chosen['precision']:.2f}", "99th percentile threshold", ui.BLUE),
        ("F1", f"{chosen['f1']:.2f}", "99th percentile threshold", ui.MAGENTA),
    ])
    st.warning("Read with care: this detector was designed after the labelled VMs were seen to be "
               "slow, and there are only 4 of them. It shows these faults are detectable, not how "
               "well other faults will be found.")
    ui.section("Threshold sensitivity")
    ui.table([{"calibration percentile": q, **{k: v[k] for k in
              ("threshold", "flagged", "tp", "fp", "precision", "recall", "f1")}}
              for q, v in timing["by_quantile"].items()])
    ui.section("Window detectors", "No labels exist for these: alarm load and error coverage only")
    ui.table([{"detector": label(n), "error windows flagged": v["error_windows_flagged"],
               **{f"alarms/hour · {f}": x for f, x in v["alarm_windows_per_hour"].items()}}
              if n in ui.DETECTORS else
              {"detector": n.upper() + " (comparison only)",
               "error windows flagged": v["error_windows_flagged"],
               **{f"alarms/hour · {f}": x for f, x in v["alarm_windows_per_hour"].items()}}
              for n, v in result["window_detectors"].items()])


def _bgl_score(ds, result: dict):
    sizes = [k for k in result if k.endswith("_minute")]
    size = st.radio("Window size", sizes, format_func=lambda s: s.replace("_", "-"),
                    horizontal=True)
    data = result[size]
    ui.cards([
        ("Test windows", f"{data['test_windows']:,}", "last 20% of the data", ui.BLUE),
        ("With a real alert", f"{data['positive_windows']:,}",
         f"{data['prevalence']:.1%} of windows", ui.ORANGE),
        ("Best single F1", f"{max(d['f1'] for d in data['detectors'].values()):.2f}",
         "the simple severity rule" if max(
             data["detectors"], key=lambda n: data["detectors"][n]["f1"]) == "severity_rule"
         else "see chart", ui.MAGENTA),
    ])
    names = {**{n: label(n) for n in ui.DETECTORS}, "ewma": "EWMA (comparison only)"}
    rows = [{"detector": names.get(n, n), **v} for n, v in data["detectors"].items()]
    rows.sort(key=lambda r: -r["f1"])
    ui.section("Detector comparison", "Against BGL's own alert labels")
    _score_chart(rows, [r["detector"] for r in rows])
    if "agreement" in data:
        agree = [{"detector": f"{k[0]}+ detectors agree", **v}
                 for k, v in data["agreement"].items()]
        ui.section("Does agreement help?", "More agreement: fewer false alarms, but more missed. "
                   "This view was added after the first results were seen.")
        _score_chart(agree, [r["detector"] for r in agree])
    ui.section("All numbers")
    keys = ("precision", "recall", "f1", "pr_auc", "false_positive_rate",
            "alarm_windows_per_data_day", "episode_recall", "median_delay_min")
    ui.table([{"detector": r["detector"], **{k: r.get(k) for k in keys}} for r in rows])
    st.caption("Every BGL alert line is FATAL, which is why the severity rule finds all of them. "
               "That is a property of this dataset.")
