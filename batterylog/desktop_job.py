"""Single CLI subprocess owned by the desktop launcher; no GUI dependency."""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import Future
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from threading import Event, Thread
from typing import BinaryIO, cast
from uuid import uuid4

from jsonschema import Draft202012Validator, ValidationError

from .batch import BatchStatus, BatchSummary
from .inspection import InspectionResult
from .models import AnalysisResult
from .result_validation import validate_result_semantics


@dataclass(frozen=True)
class DesktopOutcome:
    status: str
    message: str
    report: Path | None = None


@dataclass(frozen=True)
class DesktopInspectionOutcome:
    status: str
    message: str
    inspection: InspectionResult | None = None


_STATUS_BY_EXIT = {0: "PASS", 1: "FAIL", 3: "NOT_EVALUATED"}


@lru_cache(maxsize=2)
def _result_validator(version: int) -> Draft202012Validator:
    if version not in (8, 9):
        raise ValueError(f"Unsupported result schema version: {version!r}")
    schema = json.loads(
        files("batterylog").joinpath(f"schema/result-v{version}.json").read_text(encoding="utf-8")
    )
    return Draft202012Validator(schema)


def _reject_non_json_number(token: str) -> None:
    raise ValueError(f"Non-JSON number: {token}")


def _validate_published_result(path: Path, exit_code: int) -> str:
    try:
        payload = json.loads(
            path.read_text(encoding="utf-8"), parse_constant=_reject_non_json_number
        )
    except (OSError, UnicodeError, ValueError) as exc:
        raise OSError(f"Analysis produced invalid result JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise OSError("Analysis result JSON must be an object.")
    try:
        _result_validator(payload.get("schema_version")).validate(payload)
        result = cast(AnalysisResult, payload)
        validate_result_semantics(result)
        status = result["validation_status"]
    except (KeyError, TypeError, ValueError, ValidationError) as exc:
        raise OSError(f"Analysis produced an invalid result payload: {exc}") from exc
    expected = _STATUS_BY_EXIT[exit_code]
    if status != expected:
        raise OSError(
            f"Analysis process exit code {exit_code} disagrees with result status {status!r}."
        )
    return status


class DesktopJob:
    """Poll without blocking the UI; publish the report pair only after CLI completion."""

    def __init__(
        self,
        measurement: Path,
        output_parent: Path,
        config: Path | None = None,
        *,
        interpret: bool = False,
        context: Path | None = None,
    ):
        measurement = measurement.expanduser().resolve(strict=True)
        output_parent = output_parent.expanduser().resolve(strict=True)
        if not measurement.is_file() or measurement.suffix.lower() not in {".csv", ".mdf", ".mf4"}:
            raise ValueError("Select a CSV, MDF or MF4 measurement file.")
        if not output_parent.is_dir():
            raise ValueError("Select an existing output folder.")
        if config is not None:
            config = config.expanduser().resolve(strict=True)
            if not config.is_file():
                raise ValueError("Select a YAML configuration file, or leave it empty.")
        if context is not None:
            if not interpret:
                raise ValueError("Measurement context requires interpretation review.")
            context = context.expanduser().resolve(strict=True)
            if not context.is_file():
                raise ValueError("Select a measurement context JSON file, or leave it empty.")
        self._interpret = interpret
        self._measurement = measurement
        self._context = context
        self._report_name = "interpretation.html" if interpret else "report.html"
        self.directory = Path(tempfile.mkdtemp(prefix="batterylog-", dir=output_parent))
        self._staging = self.directory / ".pending"
        self._stderr: BinaryIO | None = None
        self._cancel_at: float | None = None
        self._outcome: DesktopOutcome | None = None
        self._diagnostics: tuple[int, str] | None = None
        self._verification: Future[str] | None = None
        self._verification_stop = Event()
        try:
            # The interpretation CLI publishes a complete bundle into a *new*
            # target. Ordinary analysis writes a report pair into our staging.
            if not interpret:
                self._staging.mkdir()
            self._stderr = (self.directory / "stderr.log").open("w+b")
            command = [
                sys.executable,
                "-m",
                "batterylog",
                str(measurement),
            ]
            if interpret:
                command.extend(["--interpret", "--output-dir", str(self._staging)])
                if context is not None:
                    command.extend(["--measurement-context", str(context)])
            else:
                command.extend(
                    [
                        "--report",
                        str(self._staging / "report.html"),
                        "--json-out",
                        str(self._staging / "result.json"),
                    ]
                )
            if config is not None:
                command.extend(["--config", str(config)])
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=self._stderr,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if sys.platform == "win32"
                else 0,
            )
        except BaseException:
            if self._stderr is not None:
                self._stderr.close()
            shutil.rmtree(self.directory)
            raise

    def cancel(self) -> None:
        if self._outcome is None and self._cancel_at is None:
            self._cancel_at = time.monotonic()
            self._verification_stop.set()
            self._process.terminate()

    def _validate_outputs(self, code: int) -> str:
        for name in (self._report_name, "result.json"):
            path = self._staging / name
            if path.is_symlink() or not path.is_file() or not path.stat().st_size:
                raise OSError(f"Analysis did not produce a complete {name}.")
        status = _validate_published_result(self._staging / "result.json", code)
        if self._interpret:
            _validate_interpretation_output(
                self._staging,
                status,
                self._measurement,
                self._context,
                cancelled=self._verification_stop,
            )
        return status

    def _verify_review(self, code: int, future: Future[str]) -> None:
        # File hashing and semantic verification must never run on Tk's thread.
        try:
            status = self._validate_outputs(code)
        except Exception as exc:  # noqa: BLE001 - finish the Future on every worker failure
            future.set_exception(OSError(str(exc)))
        else:
            future.set_result(status)

    def poll(self) -> DesktopOutcome | None:
        if self._outcome is not None:
            return self._outcome
        code = self._process.poll()
        if code is None:
            if self._cancel_at is not None and time.monotonic() - self._cancel_at >= 2:
                self._process.kill()
            return None
        if self._diagnostics is None:
            assert self._stderr is not None
            try:
                with self._stderr:
                    self._stderr.seek(0)
                    error = self._stderr.read(8192).decode("utf-8", errors="replace").strip()
            except OSError as exc:
                code = 4
                error = f"Cannot read process diagnostics: {exc}"
            self._diagnostics = code, error
        code, error = self._diagnostics
        # Cancellation waits until our verification reader has released its files.
        if self._verification is not None and not self._verification.done():
            return None
        if self._cancel_at is not None:
            outcome = DesktopOutcome("CANCELLED", "Analysis cancelled. No report was published.")
        elif code not in {0, 1, 3}:
            outcome = DesktopOutcome("ERROR", error or f"Analysis process exited with code {code}.")
        else:
            try:
                if self._interpret:
                    if self._verification is None:
                        future: Future[str] = Future()
                        self._verification = future
                        Thread(
                            target=self._verify_review,
                            args=(code, future),
                            name="batterylog-review-verification",
                            daemon=True,
                        ).start()
                        return None
                    status = self._verification.result()
                else:
                    status = self._validate_outputs(code)
                (self.directory / "stderr.log").unlink()
                # This destination belongs to our exclusively created run directory.
                self._staging.rename(self.directory / "results")
                message = {
                    "PASS": "The configured validation rules passed.",
                    "FAIL": "Configured validation rules failed. Open the report for details.",
                    "NOT_EVALUATED": (
                        "No validation conclusion was reached. Open the report for details."
                    ),
                }[status]
                if self._interpret:
                    message += (
                        "\nPhysical interpretation: NOT_EVALUATED. "
                        "Declared context does not establish a physical diagnosis."
                    )
                outcome = DesktopOutcome(
                    status, message, self.directory / "results" / self._report_name
                )
            except OSError as exc:
                outcome = DesktopOutcome("ERROR", str(exc))
        if outcome.report is None:
            try:
                shutil.rmtree(self.directory)
            except OSError as exc:
                outcome = DesktopOutcome(
                    "ERROR", f"{outcome.message}\nCleanup failed for {self.directory}: {exc}"
                )
        self._outcome = outcome
        return outcome


def _validate_interpretation_output(
    directory: Path,
    status: str,
    measurement: Path,
    context: Path | None,
    *,
    cancelled: Event,
) -> None:
    """Check the CLI bundle before the desktop's final publication boundary.

    Only fixed local artifact names are opened. The CLI remains responsible for
    interpreting context and producing the observations, never the desktop.
    """
    try:
        review = json.loads(
            (directory / "interpretation.json").read_text(encoding="utf-8"),
            parse_constant=_reject_non_json_number,
        )
        if (
            review["interpretation_review_schema_version"] != 1
            or review["scope"] != "source_bound_interpretation_limits"
            or review["engineering_status"] != status
            or review["physical_interpretation_status"] != "NOT_EVALUATED"
            or review["diagnostic_claim"] is not False
            or review["measurement_properties_verified"] is not False
        ):
            raise ValueError("Interpretation status or scope disagrees with the workflow.")
        binding = review["binding"]
        if (
            binding["kind"] != "same_snapshot_analysis_and_exact_artifact_hashes"
            or binding["source_channel_mapping_verified"] is not False
        ):
            raise ValueError("Interpretation evidence binding is invalid.")
        expected_context = "DECLARED" if context is not None else "NOT_SUPPLIED"
        if review["context_evidence_level"] != expected_context:
            raise ValueError("Interpretation context disagrees with the selected input.")
        identities = [(measurement, binding["source"])]
        for key, name in (("result", "result.json"), ("effective_config", "effective-config.json")):
            if binding[key]["path"] != name:
                raise ValueError(f"Unexpected interpretation artifact path: {key}")
            identities.append((directory / name, binding[key]))
        if context is None:
            if binding["context"] is not None or (directory / "context.json").exists():
                raise ValueError("Interpretation contains an unselected measurement context.")
        else:
            if binding["context"]["path"] != "context.json":
                raise ValueError("Unexpected interpretation context path.")
            identities.extend(
                [(context, binding["context"]), (directory / "context.json", binding["context"])]
            )
        for path, identity in identities:
            if (
                path.is_symlink()
                or not path.is_file()
                or path.stat().st_size != identity["size_bytes"]
                or _review_digest(path, cancelled) != identity["sha256"]
            ):
                raise ValueError(f"Interpretation evidence changed before publication: {path.name}")
    except (KeyError, TypeError, UnicodeError, ValueError) as exc:
        raise OSError(f"Analysis produced an invalid interpretation bundle: {exc}") from exc


def _review_digest(path: Path, cancelled: Event) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            if cancelled.is_set():
                raise OSError("Review verification cancelled.")
            chunk = handle.read(1024 * 1024)
            if not chunk:
                return digest.hexdigest()
            digest.update(chunk)


def _validate_inspection_payload(payload: object, exit_code: int) -> InspectionResult:
    if not isinstance(payload, dict):
        raise OSError("Inspection JSON must be an object.")
    required = {
        "inspection_schema_version": 1,
        "scope": "channel_metadata_only",
        "analysis_performed": False,
    }
    for key, expected in required.items():
        if payload.get(key) != expected:
            raise OSError(f"Inspection payload has invalid {key!r}.")
    if payload.get("source_format") not in ("csv", "mf4"):
        raise OSError("Inspection payload has invalid source_format.")
    if payload.get("time_basis") not in ("csv_column", "mdf_master"):
        raise OSError("Inspection payload has invalid time_basis.")
    status = payload.get("metadata_status")
    if status not in ("OK", "ISSUES"):
        raise OSError("Inspection payload has invalid metadata_status.")
    for key in ("channels", "bindings", "issues"):
        if not isinstance(payload.get(key), list):
            raise OSError(f"Inspection payload field {key!r} must be a list.")
    expected_exit = 0 if status == "OK" else 4
    if exit_code != expected_exit:
        raise OSError(
            f"Inspection process exit code {exit_code} disagrees with metadata status {status!r}."
        )
    return cast(InspectionResult, payload)


class DesktopInspectionJob:
    """Inspect source metadata in the CLI subprocess without blocking Tk."""

    def __init__(self, measurement: Path, config: Path | None = None):
        measurement = measurement.expanduser().resolve(strict=True)
        if not measurement.is_file() or measurement.suffix.lower() not in {".csv", ".mdf", ".mf4"}:
            raise ValueError("Select a CSV, MDF or MF4 measurement file.")
        if config is not None:
            config = config.expanduser().resolve(strict=True)
            if not config.is_file():
                raise ValueError("Select a YAML configuration file, or leave it empty.")
        self._directory = Path(tempfile.mkdtemp(prefix="batterylog-inspect-"))
        self._stdout: BinaryIO | None = None
        self._stderr: BinaryIO | None = None
        self._cancel_at: float | None = None
        self._outcome: DesktopInspectionOutcome | None = None
        command = [sys.executable, "-m", "batterylog", str(measurement), "--inspect"]
        if config is not None:
            command.extend(["--config", str(config)])
        try:
            self._stdout = (self._directory / "stdout.json").open("w+b")
            self._stderr = (self._directory / "stderr.log").open("w+b")
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=self._stdout,
                stderr=self._stderr,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if sys.platform == "win32"
                else 0,
            )
        except BaseException:
            if self._stdout is not None:
                self._stdout.close()
            if self._stderr is not None:
                self._stderr.close()
            shutil.rmtree(self._directory)
            raise

    def cancel(self) -> None:
        if self._outcome is None and self._cancel_at is None:
            self._cancel_at = time.monotonic()
            self._process.terminate()

    def poll(self) -> DesktopInspectionOutcome | None:
        if self._outcome is not None:
            return self._outcome
        code = self._process.poll()
        if code is None:
            if self._cancel_at is not None and time.monotonic() - self._cancel_at >= 2:
                self._process.kill()
            return None

        assert self._stdout is not None and self._stderr is not None
        try:
            with self._stdout, self._stderr:
                self._stdout.seek(0)
                self._stderr.seek(0)
                raw_output = self._stdout.read()
                error = self._stderr.read(8192).decode("utf-8", errors="replace").strip()
        except OSError as exc:
            outcome = DesktopInspectionOutcome("ERROR", f"Cannot read inspection output: {exc}")
        else:
            if self._cancel_at is not None:
                outcome = DesktopInspectionOutcome("CANCELLED", "Inspection cancelled.")
            elif code not in {0, 4}:
                outcome = DesktopInspectionOutcome(
                    "ERROR", error or f"Inspection process exited with code {code}."
                )
            elif not raw_output:
                outcome = DesktopInspectionOutcome(
                    "ERROR", error or "Inspection did not produce metadata JSON."
                )
            else:
                try:
                    payload = json.loads(
                        raw_output.decode("utf-8"), parse_constant=_reject_non_json_number
                    )
                    inspection = _validate_inspection_payload(payload, code)
                except (UnicodeError, ValueError, OSError) as exc:
                    outcome = DesktopInspectionOutcome(
                        "ERROR", error or f"Inspection produced invalid metadata JSON: {exc}"
                    )
                else:
                    outcome = DesktopInspectionOutcome(
                        inspection["metadata_status"],
                        "Channel metadata inspection completed.",
                        inspection,
                    )
        try:
            shutil.rmtree(self._directory)
        except OSError as exc:
            outcome = DesktopInspectionOutcome(
                "ERROR", f"{outcome.message}\nInspection cleanup failed: {exc}"
            )
        self._outcome = outcome
        return outcome


@dataclass(frozen=True)
class DesktopBatchOutcome:
    status: str
    message: str
    output_directory: Path
    summary: BatchSummary | None = None
    summary_csv: Path | None = None


def _validate_batch_payload(payload: object, exit_code: int) -> BatchSummary:
    if not isinstance(payload, dict):
        raise OSError("Batch summary JSON must be an object.")
    if payload.get("batch_schema_version") != 1:
        raise OSError("Batch summary has an unsupported schema version.")
    if payload.get("summary_csv") != "summary.csv":
        raise OSError("Batch summary has an invalid summary_csv path.")
    files_value = payload.get("files")
    if not isinstance(files_value, list) or not files_value:
        raise OSError("Batch summary must contain at least one file.")
    statuses: list[str] = []
    for item in files_value:
        if not isinstance(item, dict):
            raise OSError("Batch summary file entries must be objects.")
        status = item.get("status")
        if not isinstance(status, str) or status not in {
            "PASS",
            "FAIL",
            "NOT_EVALUATED",
            "ERROR",
            "NOT_PROCESSED",
        }:
            raise OSError(f"Batch summary has invalid file status: {status!r}.")
        if not isinstance(item.get("source"), str):
            raise OSError("Batch summary file source must be a string.")
        statuses.append(status)
    expected_exit = (
        4
        if any(status in {"ERROR", "NOT_PROCESSED"} for status in statuses)
        else 1
        if "FAIL" in statuses
        else 3
        if "NOT_EVALUATED" in statuses
        else 0
    )
    if exit_code != expected_exit:
        raise OSError(
            f"Batch process exit code {exit_code} disagrees with file statuses {statuses!r}."
        )
    return cast(BatchSummary, payload)


class DesktopBatchJob:
    """Run the existing sequential batch CLI without blocking the desktop UI."""

    def __init__(
        self,
        input_directory: Path,
        output_parent: Path,
        config: Path | None = None,
        *,
        recursive: bool = False,
    ):
        input_directory = input_directory.expanduser().resolve(strict=True)
        output_parent = output_parent.expanduser().resolve(strict=True)
        if not input_directory.is_dir():
            raise ValueError("Select an existing batch input folder.")
        if not output_parent.is_dir():
            raise ValueError("Select an existing output folder.")
        if output_parent == input_directory or output_parent.is_relative_to(input_directory):
            raise ValueError("Batch output location must be outside the input folder.")
        if config is not None:
            config = config.expanduser().resolve(strict=True)
            if not config.is_file():
                raise ValueError("Select a YAML configuration file, or leave it empty.")

        self.directory = output_parent / f"batterylog-batch-{uuid4().hex[:12]}"
        self._directory = Path(tempfile.mkdtemp(prefix="batterylog-batch-worker-"))
        self._stdout: BinaryIO | None = None
        self._stderr: BinaryIO | None = None
        self._cancel_at: float | None = None
        self._outcome: DesktopBatchOutcome | None = None
        command = [
            sys.executable,
            "-m",
            "batterylog._desktop_batch_worker",
            str(input_directory),
            "--batch",
            "--output-dir",
            str(self.directory),
        ]
        if config is not None:
            command.extend(["--config", str(config)])
        if recursive:
            command.append("--recursive")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        try:
            self._stdout = (self._directory / "stdout.json").open("w+b")
            self._stderr = (self._directory / "stderr.log").open("w+b")
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=self._stdout,
                stderr=self._stderr,
                bufsize=0,
                creationflags=creationflags,
            )
        except BaseException:
            if self._stdout is not None:
                self._stdout.close()
            if self._stderr is not None:
                self._stderr.close()
            shutil.rmtree(self._directory)
            raise

    def cancel(self) -> None:
        if self._outcome is not None or self._cancel_at is not None:
            return
        self._cancel_at = time.monotonic()
        try:
            assert self._process.stdin is not None
            self._process.stdin.write(b"\x03")
        except OSError:
            # The worker may have exited between the last poll and this request.
            # A live worker still has the bounded kill fallback in poll().
            pass

    def poll(self) -> DesktopBatchOutcome | None:
        if self._outcome is not None:
            return self._outcome
        code = self._process.poll()
        if code is None:
            if self._cancel_at is not None and time.monotonic() - self._cancel_at >= 2:
                self._process.kill()
            return None

        assert self._stdout is not None and self._stderr is not None
        if self._process.stdin is not None:
            self._process.stdin.close()
        try:
            with self._stdout, self._stderr:
                self._stdout.seek(0)
                self._stderr.seek(0)
                raw_output = self._stdout.read()
                error = self._stderr.read(8192).decode("utf-8", errors="replace").strip()
        except OSError as exc:
            outcome = DesktopBatchOutcome(
                "ERROR",
                f"Cannot read batch process output: {exc}",
                self.directory,
            )
        else:
            summary_csv = self.directory / "summary.csv"
            if self._cancel_at is not None:
                outcome = DesktopBatchOutcome(
                    "CANCELLED",
                    "Batch cancelled. Completed reports were preserved.",
                    self.directory,
                    summary_csv=summary_csv if summary_csv.is_file() else None,
                )
            elif not raw_output:
                outcome = DesktopBatchOutcome(
                    "ERROR",
                    error or f"Batch process exited with code {code} without a summary.",
                    self.directory,
                    summary_csv=summary_csv if summary_csv.is_file() else None,
                )
            else:
                try:
                    payload = json.loads(
                        raw_output.decode("utf-8"), parse_constant=_reject_non_json_number
                    )
                    summary = _validate_batch_payload(payload, code)
                except (UnicodeError, ValueError, OSError) as exc:
                    outcome = DesktopBatchOutcome(
                        "ERROR",
                        error or f"Batch produced invalid summary JSON: {exc}",
                        self.directory,
                        summary_csv=summary_csv if summary_csv.is_file() else None,
                    )
                else:
                    statuses = [item["status"] for item in summary["files"]]
                    status_names: tuple[BatchStatus, ...] = (
                        "PASS",
                        "FAIL",
                        "NOT_EVALUATED",
                        "ERROR",
                        "NOT_PROCESSED",
                    )
                    counts = {name: statuses.count(name) for name in status_names}
                    status = _STATUS_BY_EXIT.get(code, "ERROR")
                    message = (
                        f"Batch completed: {len(statuses)} files; "
                        f"{counts['PASS']} PASS, {counts['FAIL']} FAIL, "
                        f"{counts['NOT_EVALUATED']} NOT_EVALUATED, "
                        f"{counts['ERROR']} ERROR, {counts['NOT_PROCESSED']} NOT_PROCESSED."
                    )
                    outcome = DesktopBatchOutcome(
                        status,
                        message,
                        self.directory,
                        summary,
                        summary_csv if summary_csv.is_file() else None,
                    )
        try:
            shutil.rmtree(self._directory)
        except OSError as exc:
            outcome = DesktopBatchOutcome(
                "ERROR",
                f"{outcome.message}\nBatch worker cleanup failed: {exc}",
                self.directory,
                outcome.summary,
                outcome.summary_csv,
            )
        self._outcome = outcome
        return outcome
