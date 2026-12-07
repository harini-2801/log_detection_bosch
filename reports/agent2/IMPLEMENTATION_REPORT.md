# Agent 2 (Anomaly Detection): implementation and results

Date: 2026-12-07. Branch: `feat/agent1` Plan:
[STEP1_ALGORITHM_SELECTION.md](STEP1_ALGORITHM_SELECTION.md).

**Status: implemented and run on full OpenStack and BGL; awaiting review.** On BGL, no detector
beats the one-line severity rule.

## 1. What was built

| Part | Content |
|---|---|
| `src/logpulse/agent2/` | window tables, detectors, evidence, orchestration, `python -m logpulse.agent2` |
| `configs/agent2.json` | all settings and thresholds |
| `scripts/evaluate_anomalies.py` | the only code that reads labels |
| `tests/agent2/` | 6 tests on synthetic data |
| `dashboard/anomaly_views.py` | Command Center, Anomaly Timeline, Incidents, VM Timing, Detector Scorecard |

Agent 1's code was not changed for this work. New dependency: `scikit-learn` (Isolation Forest).

Outputs per dataset, in `data/processed/<dataset>/`: `metrics.parquet` (`WindowMetric`, 1 and
5 minute), `anomalies.parquet` (`AnomalySignal` plus `entity_id`, `metric`, `threshold`,
`evidence_refs`) and `incidents.parquet`.

| | OpenStack | BGL |
|---|---|---|
| Signals | 64 | 3,457 |
| of which FATAL rule / Z-score / rare template / timing / Isolation Forest | 2 / 18 / 2 / 25 / 17 | 1,635 / 867 / 358 / 0 / 597 |
| Incidents (seen by 2+ detectors) | 45 (10) | 1,493 (482) |
| Run time | 12.9 s | 25.4 s |

All five detectors raise signals. An incident groups one service's signals that start within 5
minutes of each other, and incidents seen by more detectors rank higher. The FATAL rule's signals
are always `medium`, because its score has no scale.

## 2. Results

Settings were written to `configs/agent2.json` before the first evaluation and not changed
afterwards.

### OpenStack: VM step timing

197 VMs in the abnormal file, 4 labelled. Threshold: 99th percentile of healthy calibration VMs.

| Flagged | Found | False alarms | Precision | Recall | F1 |
|---|---|---|---|---|---|
| 5 | 4 of 4 | 1 | 0.80 | 1.00 | 0.89 |

The same result holds at the 99.5th and 99.9th percentiles; at the 95th there are 7 false alarms.

**Read this with care.** The detector was designed after the labelled VMs were seen to be slow in
one step, and there are only 4 of them. It shows these faults are detectable, not how well the
detector will do on other faults.

### OpenStack: window detectors (no labels)

Alarming 5-minute windows per hour stayed below 0.7 on every file. Of the 10 windows containing
errors, Z-score flagged 9, EWMA 9, Isolation Forest 10 and rare template 2.

### BGL: independent test

Last 20% of records; 3,672 non-empty 5-minute windows, 240 (6.5%) with an alert.

| Detector | Precision | Recall | F1 | PR-AUC | Precision / recall at top 5% | Episodes found (of 178) |
|---|---|---|---|---|---|---|
| **Severity rule** | 0.66 | 1.00 | **0.80** | n/a | n/a | 100% |
| Isolation Forest (mean of 5 seeds) | 0.83 | 0.35 | 0.49 | 0.71 | 0.62 / 0.47 | 39% |
| Rare or new template | 0.83 | 0.28 | 0.42 | 0.71 | 0.70 / 0.53 | 37% |
| Rolling Z-score | 0.42 | 0.31 | 0.36 | 0.28 | 0.42 / 0.32 | 33% |
| EWMA | 0.44 | 0.28 | 0.34 | 0.32 | 0.42 / 0.32 | 35% |

Median detection delay was 2.6 to 3.2 minutes for all. At 1-minute windows the order is the same
and the delay under 1 minute. Peak memory of the whole evaluation process: 438 MB.

For Isolation Forest, episodes, delay and top-5% figures are from the first seed.

What this means:

- The severity rule wins because every BGL alert line is FATAL. That is a property of this
  dataset.
- Rare template and Isolation Forest are more precise than the rule when they fire, but miss
  most alert windows.
- Count spikes are a poor sign of BGL alerts. The calibration period is so bursty that the
  Z-score threshold came out at 113.
- Isolation Forest has the higher F1, but not better ranking than rare template (equal PR-AUC at
  5 minutes, lower at 1 minute, lower at the top 5%). It is emitted at the user's request.

### BGL: agreement between detectors

Added **after** the results above were seen, so treat it as exploratory.

| Windows flagged by | Precision | Recall | F1 |
|---|---|---|---|
| 1 or more detectors | 0.49 | 1.00 | 0.66 |
| 2 or more | 0.89 | 0.48 | 0.63 |
| 3 or more | 1.00 | 0.30 | 0.47 |

Agreement is a useful priority order: what several detectors see is very likely a real alert.

## 3. Limits

- Empty windows are not scored, so a service that stops logging is not detected.
- Z-score reports increases only.
- The restart, slow (over 1,000 ms) and timeout counts use provisional rules that the team has
  not agreed.
- Incident grouping chains neighbouring windows, so a long fault becomes one long incident.
- `severity` (low, medium, high) is the score relative to the threshold, not business impact.
- OpenStack's healthy reference is the two files named normal; they contain some real errors.
- Each run recomputes everything from the full file. There is no live or incremental mode.
- OpenStack timezone and latency unit remain unconfirmed assumptions from Agent 1.

## 4. Not done

- The Member 4 query tools still expect different field names (see Step 1, section 6).
- `timing` and the extra fields need the team's agreement as contract changes.
