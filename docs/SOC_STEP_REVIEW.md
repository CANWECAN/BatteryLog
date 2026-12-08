# Reported SOC step review

This experimental offline workflow records large adjacent changes in a declared
BMS SOC channel. It does not estimate true SOC, qualify the BMS SOC algorithm,
measure capacity, diagnose a weak cell, or change engineering PASS/FAIL results.

## Why this observation exists

BMS support material describes sudden SOC increases/decreases and apparent full
charge followed by low-battery shutdown. These reports do not identify one cause.

| Primary source | What it establishes | Design consequence |
| --- | --- | --- |
| [Orion BMS troubleshooting](https://www.orionbms.com/troubleshooting/state-charge-suddenly-jumps/) | SOC correction algorithms, current measurement problems and pack conditions can produce reported SOC steps. | Record the step and its source evidence; do not label its cause or infer current polarity. |
| [123electric SOC-jump FAQ](https://123electric.eu/support/123smartbms-faq/why-does-the-soc-jump/) | An intentional rest-state correction can change the reported SOC value. | A step is an observation, not automatically a BMS fault. |
| [Victron Lynx Smart BMS settings](https://www.victronenergy.com/media/pg/Lynx_Smart_BMS/en/configuration-and-settings.html) | SOC synchronisation depends on declared voltage, tail-current and detection-time criteria; capacity settings matter. | No universal step threshold or automatic calibration is supplied. |
| [Victron community report](https://community.victronenergy.com/t/battery-soc-jumps-to-100-in-morning/32900) | A first-hand complaint describes SOC reaching 100% after little morning charging. The thread was discovered in search; full text was not retrievable during this review. | User-reported motivation only; no root cause or frequency claim is derived from it. |

Sources checked 9 December 2026. These examples are a small qualitative
requirements sample, not a survey or a fault-accuracy validation dataset.

## Run the synthetic example

```sh
batterylog experimental soc-review --csv examples/soc_step_demo.csv \
  --soc-column bms_soc --soc-unit percent --time-unit s \
  --max-step-pp 5 --max-gap-s 2 --output-dir results/soc-review-001
```

The example records two steps: 40% to 80% at 1–2 s, then 80% to 50% at
2–3 s. The 3–10 s pair exceeds the declared gap, so it contributes no SOC
step and coverage is INCOMPLETE. These 5 pp / 2 s bounds are illustrative.

The output directory must be new. Open `report.html`; the report links to
`review.json`, every observed event in `events.jsonl`, and `manifest.json`.

Exit code 0 means observations were recorded, including zero events or incomplete
coverage. It does **not** mean engineering PASS. Invalid arguments return 2;
input, settings or output errors return 4 with no completed bundle. The ordinary
BatteryLog analysis remains a separate command with its existing exit contract.
No YAML validation configuration is accepted by this independent workflow.

## Input and comparison contract

- CSV only, UTF-8 with optional BOM. This command does not decode MDF or CAN.
- SOC column is required explicitly. `percent` accepts 0–100; `fraction`
  accepts 0–1 and converts exactly to percent. Units are never guessed.
- Time defaults to `timestamp_s`; select `--time-column` for another name.
  `--time-unit s|ms|us` is mandatory even when the name contains a unit.
- `--max-step-pp` must be positive and at most 100 percentage points;
  `--max-gap-s` must be positive. Neither has a default engineering value.
- Each adjacent pair with `0 < dt <= max_gap_s` is eligible. Emit one
  `REPORTED_SOC_STEP` when `abs(SOC_now - SOC_previous) > max_step_pp`.
  Equality is not an exceedance; no percentage-relative comparison is used.
  CLI bounds preserve their decimal spelling before comparison. The API also
  accepts Decimal bounds; floating-point API bounds use their decimal string value.
- A gap or duplicate timestamp breaks pair coverage. The next record becomes
  the new reference. No pair is bridged or interpolated.
- A backwards clock, missing/ambiguous columns, malformed CSV, invalid number
  or out-of-range SOC rejects the entire review instead of silently skipping data.
- Numbers use an explicit ASCII decimal/scientific grammar, at most 256 characters,
  with stored decimal exponent between -300 and 300 and adjusted exponent at most
  300. Settings allow at most 256 significant digits, stored exponent -324 to
  308 and adjusted exponent at most 308. Exact rational arithmetic preserves source-clock differences
  before comparison. The caller's ambient Decimal context is not changed.
- Record numbers include the header as record 1. They identify CSV records;
  quoted multiline fields can make physical file line numbers different.

`coverage` is COMPLETE if all adjacent pairs are eligible, INCOMPLETE if gaps
or duplicate times occur, and INSUFFICIENT for a single record. An empty recording
is an input error. COMPLETE does not verify sample freshness, measurement timing,
SOC accuracy, physical test completeness, battery health or safety. A constant
reported SOC can be legitimate or stale; this workflow cannot distinguish them.

## Evidence format

Review schema 1 uses scope `reported_soc_step_observations` and status
`OBSERVATIONS_RECORDED`. It records the effective settings, exact source hash
and byte count, record/pair/event counts, gaps and duplicates. Effective step/gap
bounds are decimal strings, preserving their full supported precision. Physical
interpretation remains NOT_EVALUATED, `soc_accuracy_verified` and
`diagnostic_claim` remain false. No frozen analysis schema is changed.

Each JSONL event records both source-record indices, exact timestamps in seconds,
elapsed seconds, both normalized SOC values, signed change in percentage points,
and direction. Timestamp/SOC/delta fields are **decimal strings** to preserve
exact arithmetic; machine consumers should parse them as Decimal. Events remain
in source order and are not merged into fault episodes.

The full event stream is written incrementally. Only the first 50 events are
retained for HTML preview; there is no source-row accumulation or event-count
truncation. Memory is bounded by the CSV record and that preview; disk usage
includes a captured input snapshot and the event stream.

The manifest hashes the review, complete event stream and HTML. Input bytes are
captured once and the original input is rehashed before publication. Completed
output is renamed from a private sibling staging directory. Existing targets
are preserved. Errors and cancellation before that commit point remove staging;
a complete bundle can remain if interruption occurs after publication. Hashes
are integrity references, not signatures or authentication.

## Python API

```python
from batterylog.soc_review import SocReviewSettings, review_soc

bundle = review_soc(
    "capture.csv",
    "results/soc-review-001",
    settings=SocReviewSettings(
        soc_column="bms_soc",
        soc_unit="percent",
        time_unit="s",
        max_step_pp=5,
        max_gap_s=2,
    ),
)
print(bundle.to_dict()["observations"])
```

No current integration, charge efficiency correction, OCV lookup, SOC reset
classification, firmware configuration change or live bus operation is performed.
Synthetic arithmetic and software tests do not establish physical diagnostic
accuracy. A trustworthy labelled field capture remains a separate qualification task.


The installed-package gate also runs `scripts/check_soc_package.py` against
both wheel and sdist from outside checkout. It requires package-local imports,
API/console parity, full event/hash checks, and installed desktop review outcomes
for engineering PASS, FAIL and NOT_EVALUATED. Native Tk widget qualification
remains in the platform test suite.
