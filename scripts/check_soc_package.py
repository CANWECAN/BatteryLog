"""Verify installed SOC review and the desktop interpretation worker outside checkout."""

import hashlib
import json
import subprocess
import sys
import sysconfig
import time
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import batterylog.desktop_job as desktop_module
import batterylog.soc_review as soc_module
from batterylog.desktop_job import DesktopJob
from batterylog.soc_review import SocReviewSettings, review_soc


def verify(work: Path) -> dict:
    source = work / "measurement.csv"
    source.write_text(
        "timestamp_s,bms_soc,cell_1_v,cell_2_v,temp_c\n"
        "0,40,3.8,3.6,25\n1,40,3.8,3.6,25\n2,80,3.8,3.6,25\n"
        "3,50,3.8,3.6,25\n10,100,3.8,3.6,25\n11,100,3.8,3.6,25\n",
        encoding="utf-8",
        newline="\n",
    )
    settings = SocReviewSettings(
        soc_column="bms_soc", soc_unit="percent", time_unit="s", max_step_pp=5, max_gap_s=2
    )
    api = review_soc(source, work / "api", settings=settings)
    console = Path(sysconfig.get_path("scripts")) / (
        "batterylog.exe" if sys.platform == "win32" else "batterylog"
    )
    completed = subprocess.run(
        [
            str(console),
            "experimental",
            "soc-review",
            "--csv",
            str(source),
            "--soc-column",
            "bms_soc",
            "--soc-unit",
            "percent",
            "--time-unit",
            "s",
            "--max-step-pp",
            "5",
            "--max-gap-s",
            "2",
            "--output-dir",
            str(work / "cli"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == api.review_json
    result = api.to_dict()
    assert result["observations"] == {
        "source_records": 6,
        "eligible_pairs": 4,
        "event_count": 2,
        "gap_pairs": 1,
        "duplicate_time_pairs": 0,
        "coverage": "INCOMPLETE",
    }
    assert result["physical_interpretation_status"] == "NOT_EVALUATED"
    assert result["soc_accuracy_verified"] is False
    assert result["settings"]["max_step_pp"] == "5"
    for name in ("api", "cli"):
        directory = work / name
        manifest = json.loads((directory / "manifest.json").read_bytes())
        for filename, identity in manifest["artifacts"].items():
            data = (directory / filename).read_bytes()
            assert identity == {"sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
        events = [
            json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()
        ]
        assert [event["delta_pp"] for event in events] == ["40", "-30"]
        html = (directory / "report.html").read_text(encoding="utf-8")
        assert "INCOMPLETE" in html and "Showing 2 of 2" in html
        assert all(
            filename in html for filename in ("events.jsonl", "review.json", "manifest.json")
        )

    desktop_statuses = []
    context = work / "context.json"
    context.write_text(
        '{"measurement_context_schema_version":1,"chemistry":"LFP"}', encoding="utf-8"
    )
    for index, (limit, expected) in enumerate(
        [(None, "NOT_EVALUATED"), (0.5, "PASS"), (0.05, "FAIL")]
    ):
        config = None
        if limit is not None:
            config = work / f"config-{index}.yaml"
            config.write_text(
                f"limits:\n  cell_voltage:\n    max_delta_v: {limit}\n", encoding="utf-8"
            )
        job = DesktopJob(source, work, config, interpret=True, context=context if index else None)
        deadline = time.monotonic() + 60
        outcome = None
        try:
            while time.monotonic() < deadline:
                outcome = job.poll()
                if outcome is not None:
                    break
                time.sleep(0.01)
            assert outcome is not None, "Installed desktop worker did not complete"
        finally:
            if outcome is None:
                job.cancel()
                cleanup_deadline = time.monotonic() + 5
                while job.poll() is None and time.monotonic() < cleanup_deadline:
                    time.sleep(0.01)
        assert outcome.status == expected, outcome.message
        assert "Physical interpretation: NOT_EVALUATED" in outcome.message
        assert outcome.report.name == "interpretation.html"
        review = json.loads(outcome.report.with_name("interpretation.json").read_bytes())
        result = json.loads(outcome.report.with_name("result.json").read_bytes())
        assert result["validation_status"] == review["engineering_status"] == expected
        assert review["physical_interpretation_status"] == "NOT_EVALUATED"
        assert (
            review["binding"]["source"]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
        )
        assert not (job.directory / ".pending").exists()
        desktop_statuses.append(expected)
    return {"soc_review": "API/console/events/hashes verified", "desktop_review": desktop_statuses}


def main() -> None:
    assert version("batterylog") == sys.argv[1]
    for module in (soc_module, desktop_module):
        assert Path(module.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), (
            module.__file__
        )
    with TemporaryDirectory(prefix="batterylog-installed-soc-") as temporary:
        print(json.dumps(verify(Path(temporary)), sort_keys=True))


if __name__ == "__main__":
    main()
