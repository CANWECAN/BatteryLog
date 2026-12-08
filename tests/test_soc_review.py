"""Independent pair arithmetic, evidence, and publication tests for SOC observation."""

import hashlib
import json
import subprocess
import sys
from dataclasses import FrozenInstanceError, replace
from decimal import Inexact, localcontext
from html.parser import HTMLParser
from itertools import pairwise
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import settings as property_settings
from hypothesis import strategies as st

import batterylog.soc_review as module
from batterylog.__main__ import run
from batterylog.soc_review import SocReviewSettings, review_soc

SETTINGS = SocReviewSettings(
    soc_column="soc", soc_unit="percent", max_step_pp=5, max_gap_s=2, time_unit="s"
)


def capture(tmp_path, data, *, settings=SETTINGS, name="source.csv", target="review"):
    source = tmp_path / name
    source.write_text(data, encoding="utf-8", newline="\n")
    bundle = review_soc(source, tmp_path / target, settings=settings)
    events = [
        json.loads(line)
        for line in (bundle.output_directory / "events.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    return bundle, events


def test_observed_increases_decreases_and_equality_have_exact_independent_evidence(tmp_path):
    data = "timestamp_s,soc\n0,40\n1,45\n2,80\n3,20\n"
    bundle, events = capture(tmp_path, data)
    result = bundle.to_dict()
    assert result["observations"] == {
        "source_records": 4,
        "eligible_pairs": 3,
        "event_count": 2,
        "gap_pairs": 0,
        "duplicate_time_pairs": 0,
        "coverage": "COMPLETE",
    }
    assert [(item["record"], item["delta_pp"], item["direction"]) for item in events] == [
        (4, "35", "increase"),
        (5, "-60", "decrease"),
    ]
    assert events[0]["start_timestamp_s"] == "1" and events[0]["end_timestamp_s"] == "2"
    assert events[0]["previous_soc_percent"] == "45" and events[0]["soc_percent"] == "80"
    assert result["scope"] == "reported_soc_step_observations"
    assert result["review_status"] == "OBSERVATIONS_RECORDED"
    assert result["physical_interpretation_status"] == "NOT_EVALUATED"
    assert result["soc_accuracy_verified"] is False and result["diagnostic_claim"] is False
    assert result["source"]["sha256"] == hashlib.sha256(data.encode()).hexdigest()
    assert bundle.review_json.encode() == (bundle.output_directory / "review.json").read_bytes()
    exported = bundle.to_dict()
    exported["observations"]["coverage"] = "wrong"
    assert bundle.to_dict() == result
    with pytest.raises(FrozenInstanceError):
        bundle.review_json = "{}"


@pytest.mark.parametrize("time_unit,factor", [("s", 1), ("ms", 1000), ("us", 1_000_000)])
def test_declared_fraction_percent_and_time_units_match(tmp_path, time_unit, factor):
    first, events = capture(tmp_path, "timestamp_s,soc\n0,40\n1,50\n2,35\n")
    second, converted = capture(
        tmp_path,
        f"clock,fraction\n0,0.4\n{factor},0.5\n{2 * factor},0.35\n",
        settings=replace(
            SETTINGS,
            soc_column="fraction",
            soc_unit="fraction",
            time_column="clock",
            time_unit=time_unit,
        ),
        name="fraction.csv",
        target="fraction-review",
    )
    assert events == converted
    assert first.to_dict()["observations"] == second.to_dict()["observations"]


def test_gaps_and_duplicate_times_break_pairs_and_keep_prior_events(tmp_path):
    bundle, events = capture(tmp_path, "timestamp_s,soc\n0,20\n1,40\n10,90\n10,10\n11,30\n")
    counts = bundle.to_dict()["observations"]
    assert counts["coverage"] == "INCOMPLETE"
    assert counts["gap_pairs"] == counts["duplicate_time_pairs"] == 1
    assert counts["eligible_pairs"] == counts["event_count"] == 2
    assert [event["delta_pp"] for event in events] == ["20", "20"]
    assert events[-1]["previous_soc_percent"] == "10"


@pytest.mark.parametrize(
    "rows,coverage,eligible", [("0,50\n", "INSUFFICIENT", 0), ("0,50\n1,50\n", "COMPLETE", 1)]
)
def test_constant_or_single_observation_never_claims_soc_accuracy(
    tmp_path, rows, coverage, eligible
):
    bundle, events = capture(tmp_path, "timestamp_s,soc\n" + rows)
    payload = bundle.to_dict()
    assert payload["observations"]["coverage"] == coverage
    assert payload["observations"]["eligible_pairs"] == eligible
    assert not events and payload["soc_accuracy_verified"] is False
    html = (bundle.output_directory / "report.html").read_text(encoding="utf-8")
    assert "Zero observed steps does not establish engineering acceptance" in html


def test_decimal_clock_retains_tiny_intervals_at_large_absolute_origin(tmp_path):
    data = "timestamp_s,soc\n1700000000000000000.000000001,40\n1700000000000000000.000000002,60\n"
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        context.flags[Inexact] = True
        bundle, events = capture(tmp_path, data, settings=replace(SETTINGS, max_gap_s=1e-8))
        assert context.flags[Inexact] is True
    assert bundle.to_dict()["observations"]["eligible_pairs"] == 1
    assert events[0]["elapsed_s"] == "0.000000001"
    assert events[0]["start_timestamp_s"] == "1700000000000000000.000000001"


@pytest.mark.parametrize(
    "token", ["NaN", "Infinity", "-Infinity", "", "true", "1_0", "1e999999", "1e-301", "9" * 257]
)
@pytest.mark.parametrize("column", ["time", "soc"])
def test_invalid_numbers_do_not_publish_or_leave_staging(tmp_path, token, column):
    source = tmp_path / "source.csv"
    source.write_text(
        f"timestamp_s,soc\n{token if column == 'time' else '0'},{token if column == 'soc' else '50'}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="record 2"):
        review_soc(source, tmp_path / "review", settings=SETTINGS)
    assert not (tmp_path / "review").exists()
    assert not list(tmp_path.glob(".batterylog-soc-*"))


@pytest.mark.parametrize(
    "data",
    [
        "",
        "timestamp_s,soc\n",
        "timestamp_s,soc,soc\n0,1,2\n",
        "timestamp_s,\n0,1\n",
        "timestamp_s,other\n0,50\n",
        "timestamp_s,soc\n0,50,extra\n",
        "timestamp_s,soc\n0\n",
        "timestamp_s,soc\n0,101\n",
        "timestamp_s,soc\n0,-1\n",
        "timestamp_s,soc\n1,50\n0.99999999999999999999,60\n",
        'timestamp_s,soc\n0,"broken',
    ],
)
def test_invalid_csv_is_rejected_without_success_artifacts(tmp_path, data):
    source = tmp_path / "source.csv"
    source.write_text(data, encoding="utf-8")
    with pytest.raises(ValueError):
        review_soc(source, tmp_path / "review", settings=SETTINGS)
    assert not (tmp_path / "review").exists()
    assert not list(tmp_path.glob(".batterylog-soc-*"))


@pytest.mark.parametrize(
    "field,value",
    [
        ("soc_column", ""),
        ("soc_column", 1),
        ("time_column", "soc"),
        ("soc_unit", "%"),
        ("time_unit", "minutes"),
        ("max_step_pp", 0),
        ("max_step_pp", 101),
        ("max_step_pp", True),
        ("max_step_pp", "5"),
        ("max_step_pp", float("nan")),
        ("max_gap_s", -1),
        ("max_gap_s", float("inf")),
        ("max_gap_s", 10**1000),
    ],
)
def test_settings_require_explicit_valid_units_columns_and_bounds(field, value):
    with pytest.raises((TypeError, ValueError)):
        replace(SETTINGS, **{field: value})


def test_source_change_after_snapshot_prevents_publication(tmp_path, monkeypatch):
    source = tmp_path / "source.csv"
    source.write_text("timestamp_s,soc\n0,40\n1,60\n", encoding="utf-8")
    original = module._render

    def changed(*args):
        source.write_text("timestamp_s,soc\n0,10\n1,10\n", encoding="utf-8")
        return original(*args)

    monkeypatch.setattr(module, "_render", changed)
    with pytest.raises(ValueError, match="changed during"):
        review_soc(source, tmp_path / "review", settings=SETTINGS)
    assert not (tmp_path / "review").exists()
    assert not list(tmp_path.glob(".batterylog-soc-*"))


@pytest.mark.parametrize("failure", [OSError, KeyboardInterrupt])
def test_write_error_and_cancellation_leave_no_completed_bundle(tmp_path, monkeypatch, failure):
    source = tmp_path / "source.csv"
    source.write_text("timestamp_s,soc\n0,40\n1,60\n", encoding="utf-8")
    original = Path.write_text

    def fail(path, *args, **kwargs):
        if path.name == "review.json":
            raise failure("stop")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail)
    with pytest.raises(failure):
        review_soc(source, tmp_path / "review", settings=SETTINGS)
    assert not (tmp_path / "review").exists()
    assert not list(tmp_path.glob(".batterylog-soc-*"))


@pytest.mark.parametrize("early", [False, True])
def test_existing_and_appearing_destination_is_preserved(tmp_path, monkeypatch, early):
    source = tmp_path / "source.csv"
    source.write_text("timestamp_s,soc\n0,40\n1,60\n", encoding="utf-8")
    target = tmp_path / "review"

    def reserve():
        target.mkdir()
        (target / "keep.txt").write_text("original", encoding="utf-8")

    if early:
        reserve()
    else:
        original = module._render

        def appears(*args):
            reserve()
            return original(*args)

        monkeypatch.setattr(module, "_render", appears)
    with pytest.raises(ValueError, match="output (already exists|appeared)"):
        review_soc(source, target, settings=SETTINGS)
    assert (target / "keep.txt").read_text() == "original"
    assert list(target.iterdir()) == [target / "keep.txt"]


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.extend(value for key, value in attrs if key == "href")


def test_all_events_are_retained_preview_is_bounded_and_hashes_links_are_real(tmp_path):
    data = "timestamp_s,soc\n" + "".join(
        f"{index},{10 if index % 2 else 90}\n" for index in range(125)
    )
    bundle, events = capture(tmp_path, data, name="pack & 'quoted'.csv")
    assert len(events) == bundle.to_dict()["observations"]["event_count"] == 124
    directory = bundle.output_directory
    html = (directory / "report.html").read_text(encoding="utf-8")
    assert "Showing 50 of 124" in html
    assert "pack &amp; &#x27;quoted&#x27;.csv" in html
    manifest = json.loads((directory / "manifest.json").read_bytes())
    for name, entry in manifest["artifacts"].items():
        data = (directory / name).read_bytes()
        assert entry == {"sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
    parser = Links()
    parser.feed(html)
    assert set(parser.links) == {"events.jsonl", "review.json", "manifest.json"}
    assert all((directory / link).is_file() for link in parser.links)


@given(
    st.lists(st.integers(min_value=0, max_value=100), min_size=1, max_size=30),
    st.integers(min_value=1, max_value=50),
)
@property_settings(max_examples=40, deadline=None)
def test_observed_steps_match_independent_adjacent_pair_oracle(soc_values, threshold):
    import io

    text = "timestamp_s,soc\n" + "".join(f"{index},{soc}\n" for index, soc in enumerate(soc_values))
    events = io.StringIO()
    counts, preview = module._observe(
        io.BytesIO(text.encode()), events, replace(SETTINGS, max_step_pp=threshold)
    )
    expected = [
        (index + 3, current - previous)
        for index, (previous, current) in enumerate(pairwise(soc_values))
        if abs(current - previous) > threshold
    ]
    actual = [json.loads(line) for line in events.getvalue().splitlines()]
    assert [(event["record"], int(event["delta_pp"])) for event in actual] == expected
    assert counts["event_count"] == len(expected)
    assert counts["eligible_pairs"] == len(soc_values) - 1
    assert len(preview) == min(50, len(expected))


def test_real_cli_uses_recorded_observation_exit_and_explicit_units(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("timestamp_s,soc\n0,40\n1,80\n", encoding="utf-8")
    output = tmp_path / "review"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "batterylog",
            "experimental",
            "soc-review",
            "--csv",
            str(source),
            "--soc-column",
            "soc",
            "--soc-unit",
            "percent",
            "--time-unit",
            "s",
            "--max-step-pp",
            "5",
            "--max-gap-s",
            "2",
            "--output-dir",
            str(output),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["observations"]["event_count"] == 1
    assert payload["physical_interpretation_status"] == "NOT_EVALUATED"
    assert (output / "review.json").read_text(encoding="utf-8") == completed.stdout


def test_root_soc_help_and_usage_and_runtime_errors(tmp_path, capsys):
    assert run(["experimental", "soc-review", "--help"]) == 0
    assert "no SOC accuracy or fault diagnosis" in " ".join(capsys.readouterr().out.split())
    assert run(["experimental", "soc-review"]) == 2
    capsys.readouterr()
    assert (
        run(
            [
                "experimental",
                "soc-review",
                "--csv",
                str(tmp_path / "missing.csv"),
                "--soc-column",
                "soc",
                "--soc-unit",
                "percent",
                "--time-unit",
                "s",
                "--max-step-pp",
                "5",
                "--max-gap-s",
                "2",
                "--output-dir",
                str(tmp_path / "out"),
            ]
        )
        == 4
    )
    assert capsys.readouterr().out == ""
    assert not (tmp_path / "out").exists()


def test_invalid_encoding_and_wrong_api_type_do_not_publish(tmp_path):
    source = tmp_path / "source.csv"
    source.write_bytes(b"timestamp_s,soc\n0,\xff\n")
    with pytest.raises(UnicodeError):
        review_soc(source, tmp_path / "out", settings=SETTINGS)
    assert not (tmp_path / "out").exists()
    with pytest.raises(TypeError):
        review_soc(source, tmp_path / "out", settings={})


def test_exact_decimal_step_threshold_and_gap_boundary_are_not_rounded(tmp_path):
    bundle, events = capture(
        tmp_path,
        "timestamp_s,soc\n0,0.1\n2,0.2\n4,0.30000000000000000001\n6.00000000000000000001,50\n",
        settings=replace(SETTINGS, max_step_pp=0.1),
    )
    assert len(events) == 1
    assert events[0]["delta_pp"] == "0.10000000000000000001"
    assert bundle.to_dict()["observations"]["gap_pairs"] == 1
    assert bundle.to_dict()["observations"]["eligible_pairs"] == 2


def test_declared_fraction_range_and_non_csv_source_are_rejected(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("timestamp_s,soc\n0,1.01\n", encoding="utf-8")
    with pytest.raises(ValueError, match="outside"):
        review_soc(source, tmp_path / "out", settings=replace(SETTINGS, soc_unit="fraction"))
    text = source.with_suffix(".txt")
    text.write_bytes(source.read_bytes())
    with pytest.raises(ValueError, match="one CSV"):
        review_soc(text, tmp_path / "out", settings=SETTINGS)
    assert not (tmp_path / "out").exists()


def test_html_escapes_declared_column_text(tmp_path):
    column = "<soc onload='bad'>"
    bundle, _ = capture(
        tmp_path,
        f"timestamp_s,{column}\n0,20\n1,60\n",
        settings=replace(SETTINGS, soc_column=column),
    )
    html = (bundle.output_directory / "report.html").read_text(encoding="utf-8")
    assert column not in html
    assert "&lt;soc onload=&#x27;bad&#x27;&gt;" in html


def test_decimal_api_bounds_preserve_equality_and_effective_settings(tmp_path):
    from decimal import Decimal

    threshold = Decimal("0.10000000000000000001")
    bundle, events = capture(
        tmp_path,
        "timestamp_s,soc\n0,0.1\n1,0.20000000000000000001\n2,0.30000000000000000003\n",
        settings=replace(SETTINGS, max_step_pp=threshold),
    )
    assert len(events) == 1 and events[0]["record"] == 4
    assert events[0]["delta_pp"] == "0.10000000000000000002"
    assert bundle.to_dict()["settings"]["max_step_pp"] == str(threshold)


def test_cli_decimal_bounds_do_not_round_before_comparison(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text(
        "timestamp_s,soc\n0,0.1\n2.00000000000000000001,0.20000000000000000001\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "batterylog",
            "experimental",
            "soc-review",
            "--csv",
            str(source),
            "--soc-column",
            "soc",
            "--soc-unit",
            "percent",
            "--time-unit",
            "s",
            "--max-step-pp",
            "0.10000000000000000001",
            "--max-gap-s",
            "2.00000000000000000001",
            "--output-dir",
            str(tmp_path / "out"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["observations"]["eligible_pairs"] == 1
    assert result["observations"]["event_count"] == 0
    assert result["observations"]["coverage"] == "COMPLETE"
    assert result["settings"]["max_gap_s"] == "2.00000000000000000001"


@pytest.mark.parametrize("token", ["NaN", "no-number", "1e" + "9" * 230])
def test_invalid_cli_decimal_does_not_change_caller_context(token):
    import argparse

    with localcontext() as context:
        before = dict(context.flags)
        with pytest.raises(argparse.ArgumentTypeError):
            module._argument_decimal(token)
        assert dict(context.flags) == before


@pytest.mark.parametrize("value", ["1e-325", "1e309", "1." + "1" * 256])
def test_decimal_settings_are_bounded_before_fraction_allocation(value):
    from decimal import Decimal

    with pytest.raises(ValueError, match="supported decimal"):
        replace(SETTINGS, max_gap_s=Decimal(value))
