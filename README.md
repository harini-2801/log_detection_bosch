# LogPulse

LogPulse is an AIOps project for the Bosch hackathon. The goal is to find operational
problems in logs, relate them to each other, predict failures and explain the findings. The
planned pipeline has five agents: Log Intelligence, Anomaly Detection, Event Correlation,
Failure Prediction and AI Advisor.

**Implemented here:** Agent 1 (Log Intelligence) and a [dashboard](#dashboard) that shows its
outputs. Agents 2 to 5 are not part of this work.

## What Agent 1 does

It turns raw logs from different sources into one structured, validated format, so no later
agent has to read raw text or write its own parser.

```mermaid
flowchart LR
    A[Raw files] --> B[Ingest and inspect]
    B --> C{Approved config?}
    C -- yes --> E[Guardrail validation]
    C -- no --> D[AI provider proposes a config] --> E
    E -- REJECTED --> X[Stop with reasons]
    E -- NEEDS_REVIEW --> R[Human reviews, then 'approve']
    R --> E
    E -- APPROVED --> F[Generic parser]
    F --> G[Normalise] --> H[Drain3 templates] --> I[Record features]
    I --> J[(Parquet + DuckDB)]
    F -- failed records --> K[data/interim/rejected.jsonl]
```

## Design choices

| Choice | Reason |
|---|---|
| One canonical schema | Every later agent reads the same fields whatever the source. Extra source fields are kept in `attributes`. |
| AI proposes a configuration | A new format should need a new JSON file, not a new Python parser. |
| Configuration, not code | A configuration can only extract and map fields. Model output is never executed, even if a log line contains instructions aimed at the model. |
| Independent guardrails | Valid JSON can still parse nothing, or the wrong thing. Each configuration is checked for schema, safe regexes and real results on sampled records, including a held-out half the model never sees. |
| Deterministic parser | The same input and configuration always give the same records, with no model call per line. |
| Drain3 | Groups messages that differ only in variable parts into templates. It does not split a line into time, level or service; the parser does that. |
| Record-level features here | They depend on one record only. Windows, rates, scores and correlation belong to later agents. |
| Features stored separately | Normalised records stay a stable contract while features can change. Join on `source_file` and `source_line`. |
| Parquet and DuckDB | Parquet is compact and typed. DuckDB queries it with SQL without a server. |

## Setup

Python 3.11 or newer.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m pip install -e .
.venv\Scripts\python -m pytest -q
```

Raw data is not in the repository. Download `OpenStack.tar.gz` and `BGL.zip` from
[Loghub on Zenodo](https://zenodo.org/records/8196385) and extract them into
`data/raw/openstack/` and `data/raw/bgl/`.

## Running Agent 1

```powershell
.venv\Scripts\python -m logpulse.cli inspect --input data/raw/openstack --dataset openstack
.venv\Scripts\python -m logpulse.cli run --input data/raw/openstack --dataset openstack
.venv\Scripts\python -m logpulse.cli run --input data/raw/bgl --dataset bgl
```

`run` uses `configs/parsers/approved/<dataset>.json` if it exists, or the file given with
`--config`. Files whose names contain `label` or start with `readme` are never ingested.

### A new log format

1. Configure a provider (below), then `run`. An `APPROVED` proposal is used and saved.
2. On `NEEDS_REVIEW`, read `data/interim/<dataset>/proposed_config.json` and
   `reports/agent1/<dataset>/validation.json`, then:

   ```powershell
   .venv\Scripts\python -m logpulse.cli approve --input <path> --dataset <id> --config data/interim/<id>/proposed_config.json
   ```

3. On `REJECTED`, nothing is parsed. `validation.json` says why.

You can also write the configuration by hand and `approve` it. Adaptation is a help, not a
guarantee: some formats (multi-line records, for example) are not supported.

**Datasets with ground-truth labels:** on the first `inspect`, `run` or `approve`, pass
`--mask` with a regex whose first group is the label, for example `--mask "^(\S+)"`
when it is the first word. The label is then hidden from reports, diagnostics and the AI
provider, and a configuration that does not list it in `withhold` is rejected. Once a
configuration with `withhold` exists, it applies automatically. Without a mask or such a
configuration, nothing can know which text is a label.

### Optional AI provider

Off by default. Without one, `run` on an unknown format stops and says adaptation is
unavailable.

```powershell
.venv\Scripts\python -m pip install groq
$env:LOGPULSE_LLM_PROVIDER = "groq"
$env:GROQ_API_KEY = "<your key>"   # from https://console.groq.com/keys
# optional: $env:GROQ_MODEL (default openai/gpt-oss-120b)
```

This sends file statistics and 20 sample log lines to the API. Do not enable it for logs you
may not share. The Groq provider is tested against a fake client only, not the live API.
Another vendor needs one class with a `propose(profile)` method in `adaptation.py`.

## Agent 2: anomaly detection

Run after Agent 1 has processed a dataset:

```powershell
.venv\Scripts\python -m logpulse.agent2 --dataset openstack
.venv\Scripts\python scripts\evaluate_anomalies.py openstack bgl   # needs data/raw labels
```

It writes `metrics.parquet`, `anomalies.parquet` and `incidents.parquet` next to
`logs.parquet` in `data/processed/<dataset>/`. The dashboard
(`.venv\Scripts\python -m streamlit run dashboard/app.py`) shows them. Settings are in `configs/agent2.json`. Results and limits:
`reports/agent2/IMPLEMENTATION_REPORT.md`.

## Outputs

| Path | Content |
|---|---|
| `data/processed/<dataset>/logs.parquet` | Canonical records ([schema](configs/schemas/canonical_log_schema.json)) |
| `data/features/<dataset>/features.parquet` | One feature row per record |
| `data/logpulse.duckdb` | Views `<dataset>.logs` and `<dataset>.features` |
| `data/interim/<dataset>/rejected.jsonl` | Failed records with the reason |
| `artifacts/drain3/<dataset>/state.bin` | Drain3 state, rebuilt on each run |
| `reports/agent1/<dataset>/` | Profile, validation and run summary |

All timestamps are UTC. Run `SET TimeZone = 'UTC';` in DuckDB, or it displays them in local
time. The DuckDB views store absolute paths, so rerun the pipeline after moving the folder.
Template IDs are only meaningful within one dataset and one run.

## Dashboard

```powershell
.venv\Scripts\python -m streamlit run dashboard/app.py
```

Run it from the project folder after at least one `run`, then open <http://localhost:8501>.
Pick a dataset and a view in the sidebar.

| View | Shows |
|---|---|
| Command Center | Incident and signal totals, signals over time, service heat map |
| Anomaly Timeline | Window metrics for a service, with each detector's signals marked |
| Incidents | Ranked incidents with plain-language reasons and evidence log lines |
| VM Timing | Every VM's lifetime, and step-by-step timing of flagged VMs |
| Detector Scorecard | Evaluation against ground truth (after running the evaluation script) |
| Overview | Record counts, processing time, pipeline steps, severity, services, components |
| Ingestion | Input files and hashes, detected field patterns, line shapes, sample lines |
| Parser & Guardrails | Validation result, field extraction rates, the parser configuration |
| Normalisation | One raw line beside its canonical record and features |
| Templates | Drain3 templates, frequencies and sample messages |
| Record Features | Feature flag counts and message lengths |
| Log Explorer | Paged records with text search and filters |
| Quality & Outputs | Parse status, failure reasons, stored files |

It only reads Agent 1's reports and Parquet files; it does not parse logs or compute new
features. It listens on localhost only. It shows raw log lines, so check what they contain
before sharing the screen or exposing the port.

## Checking the outputs

```powershell
.venv\Scripts\python scripts\verify_outputs.py openstack bgl
.venv\Scripts\python scripts\evaluate_reference.py
```

The first compares stored records with counts taken straight from the raw files. The second
scores the 2,000-line sample against Loghub's reference parse
(`OpenStack_2k.log_structured.csv`); its docstring gives the run command it needs first.

## Pending and possible improvements

- Run the AI provider against a real, unseen format.
- Confirm the OpenStack timezone and HTTP duration unit; both are assumptions.
- Stream `.json` arrays (they are loaded whole; `.jsonl` is streamed).
- Multi-line records, such as stack traces joined into one event.
- Check template quality on data other than the sample it was tuned on.

Measured results are in the [implementation report](reports/agent1/IMPLEMENTATION_REPORT.md).
