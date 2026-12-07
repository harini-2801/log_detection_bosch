# Agent 2 (Anomaly Detection): Step 1, data inspection and algorithm selection

Date: 2026-12-07. Status: **proposal, awaiting approval**. No implementation code written,
nothing installed, Agent 1 not changed for this step.

## Decisions needed

1. Build first: **VM step-timing detector, rolling robust Z-score, template novelty**, all
   measured against a **severity-rule baseline** (section 4).
2. Add `scikit-learn` later, only for the Isolation Forest comparison.
3. Add `timing` to `AnomalySignal.detector_type` (section 6).
4. Use **BGL** as the independent dataset. The Day 1 plan says Hadoop, for which there is no
   data or parser here.

## Key findings

- **The labelled OpenStack anomalies are visible only in timing.** All 4 labelled VMs log
  exactly the same event sequence as the most common healthy VM. Log volume, warnings and p95
  latency around them look normal.
- **OpenStack has too few labels to rank algorithms:** 4 positive VMs out of 2,070.
- **A one-line rule is a strong baseline on BGL.** Every BGL alert line has severity FATAL.
  "Any FATAL in a 5-minute window" scores precision 0.69, recall 1.00, F1 0.82 on the whole
  dataset. A detector that does not beat this adds nothing there.
- **BGL changes heavily over time.** 77% of lines in the last 20% use a template never seen in
  the first 60%, so "new template" alone will raise many false alarms.

## 1. Data actually available

Source: `data/processed/<dataset>/logs.parquet`.

| | OpenStack | BGL |
|---|---|---|
| Records | 207,820 | 4,747,963 |
| Time span | three separate files: 14 May 2017 (2.3 h), 16 May (6.4 h), 16–17 May (20.8 h) | 3 June 2005 to 4 January 2006 |
| `timestamp`, `severity`, `component` | yes | yes (316 without severity or component) |
| `service` | nova-api, nova-compute, nova-scheduler | **none** |
| `instance_id` | 51,553 records | **none** |
| `request_id` | 192,174 records | **none** |
| `latency_ms` | 98,733 records (HTTP requests) | **none** |
| Node name | none | in the `attributes` JSON |
| Templates | 62 | 1,204 (647 seen once in the Agent 1 run) |

`features.parquet` holds record-level flags (`is_error`, `is_warning`, `is_critical`,
`has_request_id`, `has_instance_id`, `message_length`). All can be derived from `logs.parquet`.
There are **no window metrics**: Agent 2 must compute them.

Caveats:

- OpenStack's timezone (UTC) and latency unit (seconds) are unconfirmed assumptions.
- Tracebacks are stored one line per record, so one fault produces about 24 ERROR rows.
- Template IDs are valid only within one Agent 1 run. Compare templates by text across runs.

### Ground truth

| | OpenStack | BGL |
|---|---|---|
| Where | `data/raw/openstack/anomaly_labels.txt` | first column of `BGL.log` |
| Level | 4 VM instance IDs | every line |
| Positives | 4 VMs, all in `openstack_abnormal.log` | 348,460 lines (7.3%), 41 alert types, 762 episodes (split at 10-minute gaps) |

OpenStack's "normal" files contain real ERROR bursts (disk-info failures, token validation
failures) that are **not labelled**. The abnormal file has no ERROR line at all. An error-spike
detector will correctly flag these bursts, and they must not be counted simply as false alarms.

### Evidence for the timing finding

| Measure | Healthy VMs | 4 labelled VMs |
|---|---|---|
| "Creating image" to "VM Started" | median 13.1 s, maximum 19.8 s | 22.4 to 44.5 s |
| First to last event for the VM | maximum 49.7 s | 52.9 to 74.6 s |

The first row covers VMs with the standard 25-event sequence. This was found **by looking at the
labels**, so it shows what is detectable, not how well a detector will perform on unseen faults.

## 2. What can be detected

| Anomaly type | OpenStack | BGL |
|---|---|---|
| Slow step in a VM lifecycle | yes, matches the labels | no (no instance ID) |
| Error or warning spike | yes (unlabelled bursts) | yes (labelled) |
| Log volume surge or drop | yes, no labels | yes, weakly labelled |
| New or rare template | yes, little variety | yes, but heavy drift |
| Latency surge | yes, no labels | no |
| Wrong or missing event in a sequence | possible, no labelled example | not without a session key |

## 3. Candidate algorithms

| Candidate | Fit | Verdict |
|---|---|---|
| Z-score (whole dataset) | Uses future data; skewed by bursts | Skip |
| **Rolling Z-score** (median and MAD) | Explainable, online, handles drift | **First** |
| EWMA | Better for slow drift; same inputs | Cheap variant, compare with rolling |
| **Step-timing deviation** (Z-score per template-to-template gap, per VM) | Only candidate that reaches the OpenStack labels | **First** |
| **Rare or new template** | Strong evidence for a user to read; noisy on BGL | **First**, limited to WARNING and above |
| Template frequency deviation | Rolling Z-score applied to template counts | Include as features of the Z-score |
| Isolation Forest | Combines several window features; less explainable | Second wave |
| Local Outlier Factor | Sensitive to scaling and to many identical windows; costly to score | Defer |
| Sequence models (n-grams, DeepLog) | Labelled OpenStack anomalies have normal order, so order cannot find them; BGL has no session key | Defer |

On OpenStack, an unseen-trigram check learned from the normal files flagged 0 of the 4 labelled
VMs and 1 of the 194 others in the abnormal file.

## 4. Recommended first implementation

| Order | Item | Why | New package |
|---|---|---|---|
| 0 | Severity-rule baseline and evaluation harness | Sets the bar before any tuning | none |
| 1 | Rolling robust Z-score (EWMA variant) on log, error and warning counts and p95 latency | Covers the milestone's "error spikes"; gives baseline and observed values | none |
| 2 | VM step-timing detector | Covers the labelled OpenStack faults | none |
| 3 | Rare or new template, WARNING and above | Gives concrete log evidence | none |
| 4 | Isolation Forest, kept only if it beats 1 to 3 | Fulfils the plan's machine-learning signal | scikit-learn |

NumPy, DuckDB and PyArrow, which are already installed, are enough for 0 to 3. This keeps the
plan's three signals and adds the timing detector.

## 5. Evaluation method

### Units and splits

| | OpenStack (development) | BGL (independent) |
|---|---|---|
| Unit | one VM for timing; 5-minute window for the rest | non-empty 5-minute window (14,494; 7.3% positive); 1-minute as a sensitivity check |
| Positive | labelled instance ID | window containing at least one alert line |
| Fit | `openstack_normal1.log` | first 60% of records (to 28 July 2005) |
| Calibrate | `openstack_normal2.log` | next 20% (to 3 November 2005), scores only, no labels |
| Test | `openstack_abnormal.log` | last 20% (4.9% of lines are alerts) |

Settings are chosen on OpenStack and frozen. On BGL, thresholds come from a fixed quantile of
unlabelled scores, so BGL labels never tune anything. The BGL fit period contains alerts; they
are left in, because removing them would use the labels.

OpenStack window detectors have no labels to score against. Report alarms per hour and review
what was flagged.

### Metrics

| Metric | Notes |
|---|---|
| Precision, recall, F1 | At the frozen threshold. For OpenStack give raw counts too: one VM moves recall by 25 points |
| PR-AUC | Only for detectors with a continuous score, on BGL. Not for rules |
| False-positive rate and alarms per day | |
| Episode recall | Share of BGL alert episodes with at least one alarm |
| Detection delay | Episode start to the **end** of the first alarming window, the earliest a live system could alert |
| Runtime and peak memory | Same machine, full dataset |

For fairness: same windows, features and splits for every detector. Scores from different
detectors are not probabilities and are not comparable, so also compare them at an equal alarm
budget (for example the top 5% of windows). Run Isolation Forest with several seeds.

### Preventing label leakage

- Agent 2 reads only Agent 1's processed files, which do not contain the BGL label. Only the
  evaluation script reads labels, joining on `source_line` (BGL) or `instance_id` (OpenStack).
- `source_file` is never a feature: the file name says "abnormal". Neither is the numeric value
  of `template_id`, which follows order of appearance.
- Rolling baselines use past windows only.
- Severity is a legitimate input, but on BGL it nearly gives the answer. Always report results
  next to the severity baseline.
- Known limit: Drain3 mined templates over the whole dataset, so template text reflects some
  later records. Accepted, because changing it means changing Agent 1.
- Already seen: label totals for both datasets and the timing of the 4 OpenStack VMs were
  examined for this report.

## 6. Proposed contracts

### Input (read-only)

`data/processed/<dataset>/logs.parquet`: `timestamp`, `severity`, `service`, `component`,
`template_id`, `template`, `instance_id`, `latency_ms`, `raw_message`, `source_file`,
`source_line`. When `service` is empty (BGL), group by `component`.

### Output

`data/processed/<dataset>/metrics.parquet` (`WindowMetric`, as in the plan): `window_start`,
`window_end`, `service`, `log_count`, `error_count`, `warn_count`, `restart_count`,
`slow_count`, `timeout_count`, `error_rate`, `p50_latency_ms`, `p95_latency_ms`. The restart,
slow and timeout counts need agreed rules.

`data/processed/<dataset>/anomalies.parquet` (`AnomalySignal`):

| Field | Meaning |
|---|---|
| `anomaly_id` | stable hash of detector, entity and window |
| `window_start`, `window_end`, `service` | where and when |
| `detector_type` | `zscore`, `isoforest`, `rare_template`, **`timing` (new)** |
| `severity` | `low`, `medium`, `high`, from score relative to threshold |
| `score` | detector's own scale |
| `baseline_value`, `observed_value` | for the explanation |
| `template_ids`, `evidence_snippets` | 3 to 5 raw lines |
| **`entity_id`** (new, optional) | VM instance ID for timing signals |
| **`metric`, `threshold`** (new) | what was measured and the limit crossed |
| **`evidence_refs`** (new) | `source_file:source_line` for each snippet |

### Mismatch with the Member 4 branch

The query tools on `feat/m4-agent` expect `level`, `correlation_id`, `resource_id`,
`event_tag` and `raw_line`. Agent 1 writes `severity`, `request_id`, `instance_id` and
`raw_message`, and no `event_tag`. Those tools will not run on the current outputs. The team
needs to agree on one set of names or add a mapping view. Agent 2 should follow Agent 1's names.

## 7. Proposed structure and sequence

```
src/logpulse/agent2/
    windows.py     window and per-VM tables from logs.parquet
    detectors.py   baseline, rolling Z-score, timing, rare template
    evidence.py    pick supporting lines
    pipeline.py    orchestration and output
    __main__.py    python -m logpulse.agent2 (leaves Agent 1's CLI unchanged)
configs/agent2.json              window size, thresholds
scripts/evaluate_anomalies.py    the only code that reads labels
tests/agent2/                    small synthetic fixtures
reports/agent2/                  results
```

| Milestone | Deliverable | Done when |
|---|---|---|
| 2.1 | Contracts and window tables | `metrics.parquet` built for both datasets; counts reconcile with Agent 1 |
| 2.2 | Evaluation harness and severity baseline | Baseline results reported |
| 2.3 | Three detectors | Compared on OpenStack, settings frozen |
| 2.4 | BGL evaluation | One run with frozen settings |
| 2.5 | Isolation Forest comparison | Keep or drop, decided on the numbers |
| 2.6 | Evidence packs and `anomalies.parquet` | Every signal has traceable log lines |

If the checkpoint is close, do 2.1 to 2.3 and 2.6 first.
