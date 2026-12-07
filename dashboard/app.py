"""LogPulse dashboard:  streamlit run dashboard/app.py"""

import json
import os

import streamlit as st

import anomaly_views
import queries
import ui

st.set_page_config(page_title="LogPulse", page_icon="⚡", layout="wide")
ui.html(ui.CSS)

NAMES = {"openstack": "OpenStack", "bgl": "BGL", "openstack_sample": "OpenStack sample"}


@st.cache_resource(show_spinner=False)
def load(root: str, name: str, version: float) -> queries.Dataset:
    return queries.Dataset(queries.Path(root), name)


@st.cache_data(show_spinner="Reading records…")
def cached(root: str, name: str, version: float, method: str, *args):
    return getattr(load(root, name, version), method)(*args)


def number(value) -> str:
    return "–" if value is None else f"{value:,.0f}"


def size(value) -> str:
    if value is None:
        return "–"
    for unit in ("B", "KB", "MB"):
        if value < 1024:
            return f"{value:,.0f} {unit}"
        value /= 1024
    return f"{value:,.1f} GB"


def duration(seconds: float) -> str:
    return f"{seconds:.1f} s" if seconds < 90 else f"{seconds / 60:.1f} min"


# ---- views -----------------------------------------------------------------------------

def overview(ds, get):
    summary, validation = get.report("run_summary"), get.report("validation")
    records = summary["records"]
    total = records["total"]
    ui.cards([
        ("Total records", number(total), f"{len(summary['input_sha256'])} input file(s)"),
        ("Parsed", number(records["parsed"]), f"{records['parsed'] / total:.2%} of total"),
        ("Partial", number(records["partial"]), "kept, some fields missing"),
        ("Rejected", number(records["rejected"]), f"{number(records['empty'])} empty lines"),
        ("Templates", number(summary["templates"]), "found by Drain3"),
        ("Processing time", duration(summary["seconds"]), f"finished {summary['finished_at'][:16]} UTC"),
    ])
    ui.section("What Agent 1 did on this run")
    ui.flow([
        ("Ingest", f"{number(total)} records read"),
        ("Inspect", "profile and two random samples"),
        ("Configure", summary["config"]),
        ("Validate", validation["status"] if validation else summary["validation_status"]),
        ("Parse and normalise", f"{number(records['parsed'] + records['partial'])} records"),
        ("Mine templates", f"{number(summary['templates'])} templates"),
        ("Features and storage", "Parquet and DuckDB"),
    ])
    left, right = st.columns(2)
    with left:
        ui.section("Severity")
        ui.bars(get.counts("severity"), "label", "records", order=ui.SEVERITY_ORDER,
                colors=ui.SEVERITY_COLORS)
    with right:
        ui.section("Services")
        services = get.counts("service")
        if [s["label"] for s in services] == [queries.NONE]:
            st.info("This dataset records no service field. See components instead.")
        else:
            ui.bars(services, "label", "records", color=ui.AQUA)
    ui.section("Components", "Top 15")
    ui.bars(get.counts("component"), "label", "records", color=ui.VIOLET)


def ingestion(ds, get):
    profile, summary = get.report("dataset_profile"), get.report("run_summary")
    if not profile:
        st.info("No dataset profile was found for this dataset.")
        return
    ui.cards([
        ("Input records", number(profile["total_records"]), "counted during inspection"),
        ("Files read", number(len(profile["files"])), "supported formats only"),
        ("Files skipped", number(len(profile["skipped_files"])),
         ", ".join(profile["skipped_files"]) or "none"),
        ("Encoding issues", number(sum(f["encoding_issues"] for f in profile["files"])), "lines"),
        ("Malformed", number(sum(f["malformed"] for f in profile["files"])), "records"),
    ])
    ui.section("Input files", "Raw files are only read. Their SHA-256 is checked after the run.")
    ui.table([{**f, "bytes": size(f["bytes"]),
               "sha256": summary["input_sha256"].get(f["name"], "")[:16] + "…"}
              for f in profile["files"]])
    left, right = st.columns(2)
    with left:
        ui.section("Candidate fields detected", "Share of sampled records containing each pattern")
        ui.bars([{"label": k, "share": v} for k, v in profile["candidate_match_rates"].items()],
                "label", "share", percent=True, color=ui.AQUA)
    with right:
        ui.section("Common line shapes", "Digits shown as 9, words as a")
        ui.table(profile["common_shapes"])
    ui.section("Sample records used as evidence", "Withheld fields are removed before saving.")
    st.code("\n".join(profile["samples"][:12]) or "(none)", language=None)


def guardrails(ds, get):
    validation, summary = get.report("validation"), get.report("run_summary")
    proposal = get.report("proposal")
    config, config_name = ds.config()
    ui.section("Validation result")
    ui.badge(validation["status"])
    st.caption(f"{len(validation['errors'])} error(s), {len(validation['warnings'])} warning(s). "
               f"Configuration used: {summary['config']}.")
    for message in validation["errors"] + validation["warnings"]:
        st.warning(message)

    samples = [(name, validation[name]) for name in ("design", "holdout") if name in validation]
    ui.cards([(f"{name} sample", f"{m['valid_rate']:.1%}",
               f"valid of {number(m['records'])}; {m['match_rate']:.1%} matched")
              for name, m in samples])
    columns = st.columns(max(len(samples), 1))
    for column, (name, metrics) in zip(columns, samples):
        with column:
            ui.section(f"Field extraction, {name} sample")
            ui.bars([{"label": k, "share": v} for k, v in metrics["coverage"].items()],
                    "label", "share", percent=True, color=ui.MAGENTA)
    st.caption("Optional fields such as request ID need not appear on every line. "
               "The holdout sample is never shown to an AI provider.")

    ui.section("Checks every configuration must pass")
    st.markdown("- Matches the configuration schema; only supported operations\n"
                "- Regexes compile, with no backreferences or nested unbounded repeats\n"
                "- Required fields mapped, named groups exist, timezone is real\n"
                "- At least 98% valid records on both samples (80–98% needs human review)\n"
                "- More than 2% failures on the full data publishes nothing\n"
                "- Withheld fields can be located by every pattern")

    ui.section("AI-assisted adaptation")
    provider = os.environ.get("LOGPULSE_LLM_PROVIDER") or "none"
    key = bool(os.environ.get("GROQ_API_KEY"))
    ui.cards([
        ("Provider", provider, "from LOGPULSE_LLM_PROVIDER", ui.VIOLET),
        ("Model", os.environ.get("GROQ_MODEL") or "openai/gpt-oss-120b", "used by the Groq provider",
         ui.AQUA),
        ("API key", "set" if key else "not set", "in this dashboard's environment",
         ui.GOOD if key else ui.WARNING),
    ])
    if proposal:
        st.info(f"Proposed by provider: {proposal['provider']}")
        st.text(proposal["explanation"])
    else:
        st.info("No AI proposal is recorded for this dataset: the configuration was supplied "
                "as a file.")

    if not config:
        return
    ui.section("Declarative parser configuration", f"{config_name} · {config['source_format']}")
    left, right = st.columns(2)
    with left:
        ui.table([{"canonical field": k, "source field": v} for k, v in config["fields"].items()])
    with right:
        rules = [("input type", config["input_type"]),
                 ("time format", config["timestamp"]["format"]),
                 ("time zone", config["timestamp"]["timezone"]),
                 ("severity map", ", ".join(f"{k}→{v}" for k, v in
                                            config.get("severity_map", {}).items()) or "none"),
                 ("latency unit", config.get("latency_unit", "not set")),
                 ("withheld", ", ".join(config.get("withhold", [])) or "nothing")]
        ui.table([{"rule": k, "value": v} for k, v in rules])
    with st.expander("Full configuration (JSON)"):
        st.code(json.dumps(config, indent=2), language="json")


def normalisation(ds, get):
    ui.section("From raw line to canonical record", "Choose an example, or enter any file and line.")
    examples = get.examples()
    labels = [f"{e['severity']} · {e['parse_status']} · {e['source_file']}:{e['source_line']}"
              for e in examples]
    choice = st.selectbox("Example record", range(len(labels)), format_func=labels.__getitem__)
    left, right = st.columns([3, 1])
    source = left.text_input("Source file", examples[choice]["source_file"], key=f"f{choice}")
    line = right.number_input("Line", min_value=1, value=examples[choice]["source_line"],
                              key=f"l{choice}")
    record, features = ds.record(source, line)
    if not record:
        st.warning("No normalised record at that file and line.")
        return
    ui.section("Raw record")
    st.code(record["raw_message"], language=None, wrap_lines=True)
    left, right = st.columns([3, 2])
    with left:
        ui.section("Canonical record", "Times are UTC")
        ui.table([{"field": k, "value": "—" if v is None else str(v)}
                  for k, v in record.items() if k not in ("raw_message", "attributes")],
                 height=500)
    with right:
        ui.section("Other source fields kept")
        st.json(json.loads(record["attributes"] or "{}"))
        ui.section("Record-level features")
        st.json({k: v for k, v in (features or {}).items()
                 if k not in ("source_file", "source_line")})
    ui.section("Canonical field completeness", "Share of all records with a value")
    ui.bars([{"label": r["field"], "share": r["share"]} for r in get.field_fill()],
            "label", "share", order=queries.FIELDS, percent=True, color=ui.VIOLET)


def templates(ds, get):
    totals = get.template_totals()
    ui.cards([
        ("Templates", number(totals["templates"]), "distinct message patterns"),
        ("Top 10 cover", f"{totals['top10_share'] or 0:.1%}", "of templated records"),
        ("Used once", number(totals["single_record"]), "templates with a single record"),
    ])
    search = st.text_input("Search templates", placeholder="e.g. instance, error, cache")
    rows = get.templates(search)
    if not rows:
        st.info("No template matches that search.")
        return
    ui.section("Most frequent")
    ui.bars([{"label": f"{r['template_id']}  {r['template'][:48]}", "records": r["records"]}
             for r in rows[:12]], "label", "records", color=ui.ORANGE)
    ui.section("Template explorer", f"{len(rows)} shown (up to 200). Select a row for samples.")
    event = st.dataframe(
        [{**r, "share": f"{r['share']:.2%}"} for r in rows], width="stretch", hide_index=True,
        on_select="rerun", selection_mode="single-row", key=f"templates-{ds.name}-{search}")
    picked = event.selection.rows[0] if event.selection.rows else 0
    chosen = rows[picked]
    ui.section(f"Sample messages for {chosen['template_id']}")
    st.code(chosen["template"], language=None, wrap_lines=True)
    ui.table(get.template_samples(chosen["template_id"]))


def record_features(ds, get):
    flags = get.feature_flags()
    total = flags["total"]
    ui.cards([
        ("Feature rows", number(total), "one per record"),
        ("Median message", number(flags["median_length"]), "characters"),
        ("Longest message", number(flags["max_length"]), "characters"),
    ])
    left, right = st.columns(2)
    names = ["is_error", "is_warning", "is_critical", "has_request_id", "has_instance_id"]
    with left:
        ui.section("Boolean features", "Records where the flag is true")
        ui.bars([{"label": n, "records": flags[n]} for n in names], "label", "records", order=names, color=ui.MAGENTA)
    with right:
        ui.section("Message length", "Records per length range, in characters")
        lengths = get.message_lengths()
        ui.bars(lengths, "label", "records", order=[r["label"] for r in lengths], color=ui.AQUA)
    st.caption("Also stored per record: severity, component and template ID. "
               "Is_error includes ERROR, CRITICAL and FATAL.")


def explorer(ds, get):
    text = st.text_input("Search the raw record", placeholder="any text, e.g. a request or instance ID")
    columns = st.columns(5)
    filters = {}
    for column, name, label in zip(columns, queries.FILTERABLE,
                                   ("Severity", "Service", "Component", "Parse status")):
        options = [r["label"] for r in get.counts(name, 200)]
        filters[name] = column.multiselect(label, options, key=f"{ds.name}-{name}")
    template_id = columns[4].text_input("Template ID", placeholder="T00001", key=f"{ds.name}-tid")
    left, middle, _ = st.columns([1, 1, 4])
    page_size = left.selectbox("Rows per page", [25, 50, 100], index=1)
    signature = (ds.name, text, template_id, page_size, str(filters))
    page = middle.number_input("Page", min_value=1, value=1, key=f"page-{hash(signature)}")
    with st.spinner("Searching…"):
        total, records = ds.search(text, filters, template_id, page, page_size)
    pages = max((total + page_size - 1) // page_size, 1)
    st.caption(f"{number(total)} matching records · page {page} of {number(pages)} · times in UTC")
    if records:
        ui.table(records, height=min(38 * len(records) + 40, 720))
    else:
        st.info("No records on this page.")


def quality(ds, get):
    summary = get.report("run_summary")
    records = summary["records"]
    ok = records["parsed"] + records["partial"]
    ui.cards([
        ("Usable records", f"{ok / records['total']:.2%}", f"{number(ok)} stored"),
        ("Fully parsed", f"{records['parsed'] / records['total']:.2%}", number(records["parsed"])),
        ("Partial", number(records["partial"]), "stored with a parse_status flag"),
        ("Rejected", number(records["rejected"]), "kept with a reason"),
    ])
    left, right = st.columns(2)
    with left:
        ui.section("Parse status")
        ui.bars(get.counts("parse_status"), "label", "records", color=ui.AQUA)
    with right:
        ui.section("Failure reasons")
        if summary["failure_reasons"]:
            ui.bars([{"label": k, "records": v} for k, v in summary["failure_reasons"].items()],
                    "label", "records")
        else:
            st.success("No record failed to parse in this run.")
    rejected = ds.rejected()
    if rejected:
        ui.section("Rejected records", "First 100")
        ui.table(rejected)
    ui.section("Stored outputs", "What later agents read")
    ui.table([{**o, "size_bytes": size(o["size_bytes"])} for o in ds.outputs()], height=360)


AGENT2 = {"Command Center": anomaly_views.command_center,
          "Anomaly Timeline": anomaly_views.timeline,
          "Incidents": anomaly_views.incidents,
          "VM Timing": anomaly_views.vm_timing,
          "Detector Scorecard": anomaly_views.scorecard}
VIEWS = {**AGENT2, "Overview": overview, "Ingestion": ingestion, "Parser & Guardrails": guardrails,
         "Normalisation": normalisation, "Templates": templates,
         "Record Features": record_features, "Log Explorer": explorer,
         "Quality & Outputs": quality}
ICONS = {"Command Center": "🛰️", "Anomaly Timeline": "📈", "Incidents": "🚨", "VM Timing": "⏱️",
         "Detector Scorecard": "🏆", "Overview": "🧭", "Ingestion": "📥",
         "Parser & Guardrails": "🛡️", "Normalisation": "🧹", "Templates": "🧩",
         "Record Features": "🧬", "Log Explorer": "🔎", "Quality & Outputs": "✅"}


class Cached:
    """Dataset methods with results cached until the data file changes."""

    def __init__(self, *key):
        self.key = key

    def __getattr__(self, method):
        return lambda *args: cached(*self.key, method, *args)


def main():
    root = queries.project_root()
    names = queries.available(root)
    if not names:
        ui.hero("LogPulse", "No Agent 1 output found. Run: python -m logpulse.cli run "
                            "--input <logs> --dataset <name>")
        return
    wanted_name, wanted_view = st.query_params.get("dataset"), st.query_params.get("view")
    views = list(VIEWS)
    with st.sidebar:
        ui.html('<p class="brand">⚡ LogPulse</p>')
        st.caption("Predictive incident intelligence")
        name = st.radio("Dataset", names, format_func=lambda n: NAMES.get(n, n),
                        index=names.index(wanted_name) if wanted_name in names else 0)
        view = st.radio("View", views, format_func=lambda v: f"{ICONS[v]}  {v}",
                        index=views.index(wanted_view) if wanted_view in views else 0)
        st.caption("First five: Agent 2 (anomalies). The rest: Agent 1 (log intelligence).")
        files = [root / "data/processed" / name / f for f in
                 ("logs.parquet", "anomalies.parquet", "incidents.parquet")]
        files.append(root / "reports/agent2" / name / "evaluation.json")
        version = max(f.stat().st_mtime for f in files if f.exists())
        ds = load(str(root), name, version)
        validation = ds.report("validation")
        if validation:
            st.divider()
            st.caption("Parser configuration")
            ui.badge(validation["status"])
    about = ("Anomalies Agent 2 found, with the log lines behind them." if view in AGENT2
             else "What Agent 1 produced from the raw logs.")
    ui.hero(f"{ICONS[view]} {NAMES.get(name, name)} · {view}",
            f"{about} Values come from stored outputs.")
    VIEWS[view](ds, Cached(str(root), name, version))

main()
