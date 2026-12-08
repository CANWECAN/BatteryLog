"""Desktop review boundaries exercised through the real CLI and controlled publication."""

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

import batterylog.desktop_job as module
from batterylog.desktop_job import DesktopJob


@pytest.fixture
def inputs(tmp_path):
    source = tmp_path / "ölçüm & $pack.CSV"
    source.write_bytes(b"timestamp_s,cell_1_v,cell_2_v,temp_c\n0,3.8,3.6,25\n1,3.8,3.6,25\n")
    context = tmp_path / "bağlam.json"
    context.write_bytes(b'\xef\xbb\xbf{"measurement_context_schema_version":1,"chemistry":"LFP"}\n')
    return source, context


def finish(job):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        outcome = job.poll()
        if outcome is not None:
            return outcome
        time.sleep(0.02)
    job.cancel()
    pytest.fail("Desktop interpretation did not finish")


@pytest.mark.parametrize("limit,status", [(None, "NOT_EVALUATED"), (0.5, "PASS"), (0.05, "FAIL")])
@pytest.mark.parametrize("with_context", [False, True])
def test_real_review_keeps_cli_result_and_exact_evidence(
    inputs, tmp_path, limit, status, with_context
):
    source, context = inputs
    config = tmp_path / "limits.yaml"
    config.write_text(
        "limits:\n  cell_voltage:\n    max_delta_v: " + str(limit) + "\n"
        if limit is not None
        else "{}\n",
        encoding="utf-8",
    )
    command = [sys.executable, "-m", "batterylog", str(source), "--config", str(config)]
    # Text mode decodes the Windows console's CRLF; saved result bytes remain canonical LF.
    original = subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8", check=False, timeout=30
    )
    job = DesktopJob(
        source, tmp_path, config, interpret=True, context=context if with_context else None
    )
    assert not (job.directory / "results").exists()
    outcome = finish(job)
    assert outcome.status == status
    assert "Physical interpretation: NOT_EVALUATED" in outcome.message
    assert outcome.report.name == "interpretation.html"
    directory = outcome.report.parent
    assert (directory / "result.json").read_bytes() == original.stdout.encode("utf-8")
    review = json.loads((directory / "interpretation.json").read_bytes())
    assert review["engineering_status"] == status
    assert all(claim["status"] == "NOT_EVALUATED" for claim in review["claims"])
    assert review["binding"]["source"]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    for key in ("result", "context", "effective_config"):
        identity = review["binding"][key]
        if identity is not None:
            data = (directory / identity["path"]).read_bytes()
            assert len(data) == identity["size_bytes"]
            assert hashlib.sha256(data).hexdigest() == identity["sha256"]
            assert identity["path"] in outcome.report.read_text(encoding="utf-8")
    if with_context:
        assert (directory / "context.json").read_bytes() == context.read_bytes()
    else:
        assert review["context_evidence_level"] == "NOT_SUPPLIED"
        assert not (directory / "context.json").exists()
    assert list(job.directory.iterdir()) == [directory]
    assert job.poll() is outcome
    job.cancel()
    assert job.poll() is outcome


@pytest.mark.parametrize(
    "data", [b"not-json", b"[]", b'{"measurement_context_schema_version":999}']
)
def test_invalid_context_is_an_error_without_partial_output(inputs, tmp_path, data):
    source, context = inputs
    context.write_bytes(data)
    job = DesktopJob(source, tmp_path, interpret=True, context=context)
    outcome = finish(job)
    assert outcome.status == "ERROR" and outcome.report is None
    assert not job.directory.exists()
    assert context.read_bytes() == data


@pytest.mark.parametrize("kind", ["missing", "directory", "ordinary"])
def test_invalid_context_selection_has_no_owned_output(inputs, tmp_path, kind):
    source, context = inputs
    if kind == "missing":
        context.unlink()
    elif kind == "directory":
        context = tmp_path
    before = set(tmp_path.iterdir())
    with pytest.raises((OSError, ValueError)):
        DesktopJob(source, tmp_path, interpret=kind != "ordinary", context=context)
    assert set(tmp_path.iterdir()) == before


def completed_worker(monkeypatch, transform):
    """Run the actual CLI, then mutate at the desktop's second publish boundary."""
    original = module.subprocess.Popen

    class Completed:
        def __init__(self, code):
            self.code = code

        def poll(self):
            return self.code

        def terminate(self):
            pass

    def popen(command, **kwargs):
        process = original(command, **kwargs)
        code = process.wait(timeout=30)
        directory = Path(command[command.index("--output-dir") + 1])
        transform(directory)
        return Completed(code)

    monkeypatch.setattr(module.subprocess, "Popen", popen)


@pytest.mark.parametrize("artifact", ["result.json", "effective-config.json", "context.json"])
def test_changed_artifact_is_rejected_before_desktop_publication(
    inputs, tmp_path, monkeypatch, artifact
):
    source, context = inputs

    def tamper(directory):
        path = directory / artifact
        path.write_bytes(path.read_bytes() + b" ")

    completed_worker(monkeypatch, tamper)
    job = DesktopJob(source, tmp_path, interpret=True, context=context)
    outcome = finish(job)
    assert outcome.status == "ERROR" and "evidence changed" in outcome.message
    assert not job.directory.exists()


@pytest.mark.parametrize("changed", ["source", "context"])
def test_input_change_between_cli_and_desktop_publication_is_rejected(
    inputs, tmp_path, monkeypatch, changed
):
    source, context = inputs
    path = source if changed == "source" else context
    completed_worker(monkeypatch, lambda directory: path.write_bytes(path.read_bytes() + b" "))
    job = DesktopJob(source, tmp_path, interpret=True, context=context)
    outcome = finish(job)
    assert outcome.status == "ERROR" and "evidence changed" in outcome.message
    assert not job.directory.exists()


@pytest.mark.parametrize(
    "kind", ["physical-pass", "bad-result-path", "missing-review", "incomplete-report"]
)
def test_malformed_bundle_does_not_enable_report(inputs, tmp_path, monkeypatch, kind):
    source, context = inputs

    def tamper(directory):
        if kind == "missing-review":
            (directory / "interpretation.json").unlink()
        elif kind == "incomplete-report":
            (directory / "interpretation.html").write_bytes(b"")
        else:
            path = directory / "interpretation.json"
            review = json.loads(path.read_bytes())
            if kind == "physical-pass":
                review["physical_interpretation_status"] = "PASS"
            else:
                review["binding"]["result"]["path"] = "../result.json"
            path.write_text(json.dumps(review), encoding="utf-8")

    completed_worker(monkeypatch, tamper)
    job = DesktopJob(source, tmp_path, interpret=True, context=context)
    outcome = finish(job)
    assert outcome.status == "ERROR" and outcome.report is None
    assert not job.directory.exists()


def test_cancel_before_observing_complete_bundle_preserves_previous_run(
    inputs, tmp_path, monkeypatch
):
    source, context = inputs
    first = finish(DesktopJob(source, tmp_path, interpret=True, context=context))
    original = first.report.read_bytes()
    completed_worker(monkeypatch, lambda directory: None)
    job = DesktopJob(source, tmp_path, interpret=True, context=context)
    job.cancel()
    outcome = finish(job)
    assert outcome.status == "CANCELLED" and outcome.report is None
    assert not job.directory.exists()
    assert first.report.read_bytes() == original


def test_verification_is_nonblocking_and_cancel_waits_for_readers(inputs, tmp_path, monkeypatch):
    from threading import Event

    source, context = inputs
    entered, release = Event(), Event()
    original = module._validate_interpretation_output

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    completed_worker(monkeypatch, lambda directory: None)
    monkeypatch.setattr(module, "_validate_interpretation_output", delayed)
    job = DesktopJob(source, tmp_path, interpret=True, context=context)
    try:
        assert job.poll() is None
        assert entered.wait(2)
        assert job._verification is not None and not job._verification.done()
        assert job.poll() is None
        job.cancel()
        assert job.poll() is None
        assert job.directory.exists()  # No deletion while the verification reader owns files.
    finally:
        release.set()
    outcome = finish(job)
    assert outcome.status == "CANCELLED" and outcome.report is None
    assert not job.directory.exists()


def test_unexpected_verification_error_finishes_as_error(inputs, tmp_path, monkeypatch):
    source, context = inputs

    def fail(*args, **kwargs):
        raise RuntimeError("verification reader failed")

    completed_worker(monkeypatch, lambda directory: None)
    monkeypatch.setattr(module, "_validate_interpretation_output", fail)
    job = DesktopJob(source, tmp_path, interpret=True, context=context)
    outcome = finish(job)
    assert outcome.status == "ERROR"
    assert "verification reader failed" in outcome.message
    assert not job.directory.exists()
