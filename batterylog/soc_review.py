"""Offline observations of reported SOC steps, with exact declared units and clocks."""

import argparse
import csv
import io
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from decimal import Context, Decimal, InvalidOperation, localcontext
from fractions import Fraction
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO, TextIO

from .reporting.evidence import capture_file_backed_snapshot, sha256_file, verify_file_unchanged

_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
_TIME_FACTORS = {"s": Fraction(1), "ms": Fraction(1, 1000), "us": Fraction(1, 1_000_000)}
_PREVIEW_LIMIT = 50
_EXACT_CONTEXT = Context(prec=1200, Emin=-10_000, Emax=10_000)


@dataclass(frozen=True)
class SocReviewSettings:
    soc_column: str
    soc_unit: str
    max_step_pp: float | Decimal
    max_gap_s: float | Decimal
    time_unit: str
    time_column: str = "timestamp_s"

    def __post_init__(self) -> None:
        for name in ("soc_column", "time_column"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must name an explicit source column")
        if self.soc_column == self.time_column:
            raise ValueError("SOC and time must use distinct columns")
        if self.soc_unit not in ("percent", "fraction"):
            raise ValueError("soc_unit must be percent or fraction")
        if self.time_unit not in ("s", "ms", "us"):
            raise ValueError("time_unit must be s, ms or us")
        for name in ("max_step_pp", "max_gap_s"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
                raise TypeError(f"{name} must be a finite positive number")
            number = Decimal(str(value))
            if not number.is_finite() or number <= 0:
                raise ValueError(f"{name} must be a finite positive number")
            exponent = number.as_tuple().exponent
            if (
                not isinstance(exponent, int)
                or not -324 <= exponent <= 308
                or number.adjusted() > 308
                or len(number.as_tuple().digits) > 256
            ):
                raise ValueError(f"{name} exceeds supported decimal bounds")
            if name == "max_step_pp" and number > 100:
                raise ValueError("max_step_pp must not exceed 100 percentage points")


@dataclass(frozen=True)
class SocReviewBundle:
    output_directory: Path
    review_json: str

    def to_dict(self) -> dict:
        return json.loads(self.review_json)


def _json(value: object) -> str:
    return json.dumps(value, indent=2, sort_keys=True, allow_nan=False, ensure_ascii=True) + "\n"


def _number(text: str, *, row: int, column: str) -> Fraction:
    token = text.strip()
    if len(token) > 256 or not _NUMBER.fullmatch(token):
        raise ValueError(f"CSV record {row}: {column!r} must contain a finite decimal number")
    try:
        with localcontext(_EXACT_CONTEXT):
            value = Decimal(token)
    except InvalidOperation as exc:
        raise ValueError(f"CSV record {row}: invalid number in {column!r}") from exc
    # Bound exponents before creating a Fraction: no unbounded integer powers.
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int) or not -300 <= exponent <= 300 or value.adjusted() > 300:
        raise ValueError(
            f"CSV record {row}: decimal exponent outside supported bounds in {column!r}"
        )
    return Fraction(value)


def _exact(value: Fraction) -> str:
    # All inputs and unit factors are terminating decimal fractions. This local
    # context covers their bounded exact differences and leaves caller flags alone.
    with localcontext(_EXACT_CONTEXT):
        text = format(Decimal(value.numerator) / Decimal(value.denominator), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _observe(
    source: BinaryIO, events: TextIO, settings: SocReviewSettings
) -> tuple[dict, list[dict]]:
    wrapper = io.TextIOWrapper(source, encoding="utf-8-sig", newline="")
    preview: list[dict] = []
    rows = eligible = event_count = gaps = duplicates = 0
    previous: tuple[Fraction, Fraction, int] | None = None
    time_factor = _TIME_FACTORS[settings.time_unit]
    soc_factor = 100 if settings.soc_unit == "fraction" else 1
    threshold = Fraction(Decimal(str(settings.max_step_pp)))
    max_gap = Fraction(Decimal(str(settings.max_gap_s)))
    try:
        reader = csv.reader(wrapper, strict=True)
        header = next(reader, None)
        if (
            not header
            or any(not name.strip() for name in header)
            or len(set(header)) != len(header)
        ):
            raise ValueError("CSV requires a non-empty, unique column header")
        for name in (settings.time_column, settings.soc_column):
            if name not in header:
                raise ValueError(f"CSV does not contain declared column {name!r}")
        time_index, soc_index = (
            header.index(settings.time_column),
            header.index(settings.soc_column),
        )
        for record, row in enumerate(reader, start=2):
            if len(row) != len(header):
                raise ValueError(f"CSV record {record}: row width disagrees with the header")
            timestamp = (
                _number(row[time_index], row=record, column=settings.time_column) * time_factor
            )
            soc = _number(row[soc_index], row=record, column=settings.soc_column) * soc_factor
            if not 0 <= soc <= 100:
                raise ValueError(f"CSV record {record}: declared SOC is outside 0–100 percent")
            rows += 1
            if previous is not None:
                old_time, old_soc, old_record = previous
                elapsed = timestamp - old_time
                if elapsed < 0:
                    raise ValueError(f"CSV record {record}: source timestamp moved backwards")
                if elapsed == 0:
                    duplicates += 1
                elif elapsed > max_gap:
                    gaps += 1
                else:
                    eligible += 1
                    delta = soc - old_soc
                    if abs(delta) > threshold:
                        event = {
                            "code": "REPORTED_SOC_STEP",
                            "previous_record": old_record,
                            "record": record,
                            "start_timestamp_s": _exact(old_time),
                            "end_timestamp_s": _exact(timestamp),
                            "elapsed_s": _exact(elapsed),
                            "previous_soc_percent": _exact(old_soc),
                            "soc_percent": _exact(soc),
                            "delta_pp": _exact(delta),
                            "direction": "increase" if delta > 0 else "decrease",
                        }
                        events.write(json.dumps(event, sort_keys=True, allow_nan=False) + "\n")
                        event_count += 1
                        if len(preview) < _PREVIEW_LIMIT:
                            preview.append(event)
            # A gap or duplicate starts a new reference; never bridge it.
            previous = timestamp, soc, record
    except csv.Error as exc:
        raise ValueError(f"Invalid CSV structure: {exc}") from exc
    finally:
        # The snapshot owner controls the BinaryIO lifetime, including Windows handles.
        wrapper.detach()
    if rows == 0:
        raise ValueError("CSV contains no measurement records")
    coverage = "INCOMPLETE" if gaps or duplicates else ("COMPLETE" if eligible else "INSUFFICIENT")
    return {
        "source_records": rows,
        "eligible_pairs": eligible,
        "event_count": event_count,
        "gap_pairs": gaps,
        "duplicate_time_pairs": duplicates,
        "coverage": coverage,
    }, preview


def _render(review: dict, preview: list[dict]) -> str:
    rows = "".join(
        "<tr>"
        + "".join(
            f"<td>{escape(str(event[key]))}</td>"
            for key in (
                "previous_record",
                "record",
                "start_timestamp_s",
                "end_timestamp_s",
                "previous_soc_percent",
                "soc_percent",
                "delta_pp",
                "direction",
            )
        )
        + "</tr>"
        for event in preview
    )
    source = review["source"]
    counts = review["observations"]
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Reported SOC step review</title>"
        "<style>body{font:16px system-ui;max-width:1120px;margin:2rem auto;padding:0 1rem;"
        "color:#182a3a;background:#f6f8fa}section{background:white;padding:1rem;margin:1rem 0;"
        "border:1px solid #d0d7de;border-radius:8px}table{border-collapse:collapse;width:100%}"
        "th,td{border:1px solid #d0d7de;padding:.5rem;text-align:left}pre{white-space:pre-wrap;"
        "overflow-wrap:anywhere}a{color:#0759a0}.scroll{overflow-x:auto}"
        "@media print{body{background:white;margin:0}section{break-inside:avoid}}</style>"
        "<h1>Reported SOC step review</h1>"
        "<p>Observations of the recorded SOC signal. Physical diagnosis and SOC accuracy are "
        "<strong>NOT_EVALUATED</strong>. Corrections, synchronisation and faults can all produce "
        "steps; this report does not choose a cause or estimate true SOC.</p>"
        f"<section><h2>{escape(source['name'])}</h2><p>Coverage: <strong>{counts['coverage']}</strong>"
        f" · {counts['source_records']} records · {counts['eligible_pairs']} eligible pairs"
        f" · {counts['event_count']} observed steps</p>"
        f"<p>Excluded pair coverage: {counts['gap_pairs']} gaps and "
        f"{counts['duplicate_time_pairs']} duplicate timestamps. No interpolation or bridging.</p>"
        "<p>COMPLETE describes the declared sampled-pair coverage; it does not verify sample "
        "freshness, BMS accuracy, battery health or safety. Zero observed steps does not establish engineering acceptance.</p></section>"
        "<section><h2>Observed steps</h2>"
        f"<p>Showing {len(preview)} of {counts['event_count']}. "
        '<a href="events.jsonl">All events (JSONL)</a></p><div class="scroll"><table>'
        "<thead><tr><th>Previous record</th><th>Record</th><th>Start (s)</th><th>End (s)</th>"
        "<th>Previous SOC (%)</th><th>SOC (%)</th><th>Step (pp)</th><th>Direction</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div></section>"
        "<section><h2>Declared settings</h2>"
        f"<pre>{escape(_json(review['settings']))}</pre>"
        "<p>Thresholds are caller-selected observation criteria, not calibrated safety limits. "
        "Equality with the step threshold is not an exceedance.</p></section>"
        '<section><h2>Evidence</h2><p><a href="review.json">Review JSON</a> · '
        '<a href="manifest.json">Artifact manifest</a></p>'
        f"<pre>Source SHA-256: {source['sha256']}\nBytes: {source['size_bytes']}</pre></section></html>"
    )


def review_soc(
    csv_path: str | Path,
    output_directory: str | Path,
    *,
    settings: SocReviewSettings,
) -> SocReviewBundle:
    if type(settings) is not SocReviewSettings:
        raise TypeError("settings must be SocReviewSettings")
    source = Path(csv_path).resolve(strict=True)
    if not source.is_file() or source.suffix.lower() != ".csv":
        raise ValueError("SOC review requires one CSV file")
    requested = Path(output_directory).absolute()
    if requested.exists() or requested.is_symlink():
        raise ValueError("SOC review output already exists; choose a new directory")
    target = requested.resolve()
    with capture_file_backed_snapshot(source) as snapshot:
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=target.parent, prefix=".batterylog-soc-") as temporary:
            completed = Path(temporary) / "completed"
            completed.mkdir()
            with (completed / "events.jsonl").open("w", encoding="utf-8", newline="\n") as events:
                observations, preview = _observe(snapshot.handle, events, settings)
            review = {
                "soc_review_schema_version": 1,
                "scope": "reported_soc_step_observations",
                "review_status": "OBSERVATIONS_RECORDED",
                "physical_interpretation_status": "NOT_EVALUATED",
                "soc_accuracy_verified": False,
                "diagnostic_claim": False,
                "source": {
                    "name": snapshot.evidence.name,
                    "sha256": snapshot.evidence.sha256,
                    "size_bytes": snapshot.evidence.size_bytes,
                },
                "settings": {
                    **asdict(settings),
                    "max_step_pp": _exact(Fraction(Decimal(str(settings.max_step_pp)))),
                    "max_gap_s": _exact(Fraction(Decimal(str(settings.max_gap_s)))),
                },
                "comparison": "exact_decimal_absolute_step_strictly_greater",
                "observations": observations,
                "events_path": "events.jsonl",
            }
            text = _json(review)
            (completed / "review.json").write_text(text, encoding="utf-8", newline="\n")
            (completed / "report.html").write_text(
                _render(review, preview), encoding="utf-8", newline="\n"
            )
            manifest = {
                "soc_manifest_schema_version": 1,
                "workflow": "reported_soc_step_observations",
                "source": review["source"],
                "artifacts": {
                    name: {
                        "sha256": sha256_file(completed / name),
                        "size_bytes": (completed / name).stat().st_size,
                    }
                    for name in ("review.json", "events.jsonl", "report.html")
                },
            }
            (completed / "manifest.json").write_text(
                _json(manifest), encoding="utf-8", newline="\n"
            )
            verify_file_unchanged(source, snapshot.evidence)
            if target.exists() or target.is_symlink():
                raise ValueError("SOC review output appeared during processing")
            completed.rename(target)
    return SocReviewBundle(target, text)


def _argument_decimal(text: str) -> Decimal:
    if len(text) > 256 or not _NUMBER.fullmatch(text):
        raise argparse.ArgumentTypeError("Use a finite decimal observation bound")
    try:
        with localcontext(_EXACT_CONTEXT):
            return Decimal(text)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("Invalid decimal observation bound") from exc


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="batterylog experimental soc-review",
        description="Observe reported SOC steps in an offline CSV; no SOC accuracy or fault diagnosis.",
    )
    parser.add_argument("--csv", required=True, type=Path)
    parser.add_argument("--soc-column", required=True)
    parser.add_argument("--soc-unit", required=True, choices=["percent", "fraction"])
    parser.add_argument("--time-column", default="timestamp_s")
    parser.add_argument("--time-unit", required=True, choices=["s", "ms", "us"])
    parser.add_argument("--max-step-pp", required=True, type=_argument_decimal)
    parser.add_argument("--max-gap-s", required=True, type=_argument_decimal)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(list(argv))
    try:
        bundle = review_soc(
            args.csv,
            args.output_dir,
            settings=SocReviewSettings(
                soc_column=args.soc_column,
                soc_unit=args.soc_unit,
                max_step_pp=args.max_step_pp,
                max_gap_s=args.max_gap_s,
                time_unit=args.time_unit,
                time_column=args.time_column,
            ),
        )
    except (OSError, UnicodeError, TypeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4
    sys.stdout.write(bundle.review_json)
    return 0
