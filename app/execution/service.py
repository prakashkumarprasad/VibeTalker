"""High-level isolated compilation and execution service."""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from ..cancellation import CancellationToken, current_token
from ..config import ExecutionSettings, load_execution_settings
from .backend import (
    ExecutionBackend,
    ExecutionUnavailable,
    StepOutcome,
    StepSpec,
    get_execution_backend,
)
from .languages import (
    CONTAINER_BUILD,
    CONTAINER_WORKSPACE,
    LanguageRuntime,
    RuntimeCommand,
    get_runtime_for_suffix,
)
from .outputs import format_execution_output, format_pytest_output
from .snapshot import SnapshotError, create_workspace_snapshot

logger = logging.getLogger(__name__)


@dataclass
class ExecutionOutcome:
    label: str
    language: str
    compile_status: str
    run_status: str
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    compiler_output: str = ""
    timed_out: bool = False
    backend_error: bool = False
    duration_ms: int = 0

    def render(self) -> str:
        return format_execution_output(
            label=self.label,
            compile_status=self.compile_status,
            run_status=self.run_status,
            exit_code=self.exit_code,
            stdout=self.stdout,
            stderr=self.stderr,
            compiler_output=self.compiler_output,
            timed_out=self.timed_out,
            backend_error=self.backend_error,
            duration_ms=self.duration_ms,
        )


def _blocked_outcome(
    label: str,
    language: str,
    message: str,
    *,
    duration_ms: int = 0,
) -> ExecutionOutcome:
    return ExecutionOutcome(
        label=label,
        language=language,
        compile_status="FAILED",
        run_status="NOT_RUN",
        exit_code=1,
        stderr=message,
        backend_error=True,
        duration_ms=duration_ms,
    )


def _combine_output(stdout: str, stderr: str) -> str:
    parts = []
    if stdout.strip():
        parts.append(stdout.rstrip())
    if stderr.strip():
        parts.append(stderr.rstrip())
    return "\n".join(parts)


class ExecutionService:
    def __init__(
        self,
        backend: ExecutionBackend | None = None,
        settings: ExecutionSettings | None = None,
    ) -> None:
        self.settings = settings or load_execution_settings()
        self._backend = backend

    @property
    def backend(self) -> ExecutionBackend:
        if self._backend is None:
            self._backend = get_execution_backend()
        return self._backend

    def _prepare_dirs(self) -> tuple[Path, Path, Path]:
        root = Path(tempfile.mkdtemp(prefix="vibetalker_exec_"))
        workspace = root / "workspace"
        build = root / "build"
        build.mkdir(mode=0o700)
        try:
            os.chmod(build, 0o777)
        except OSError:
            pass
        return root, workspace, build

    def execute_source(
        self,
        workspace_root: Path,
        entry_relative: str,
        timeout_seconds: int,
        input_text: str = "",
        *,
        run_only: bool = False,
        token: CancellationToken | None = None,
    ) -> ExecutionOutcome:
        label = entry_relative.replace("\\", "/")
        language = Path(entry_relative).suffix.lower() or "unknown"
        started = time.monotonic()
        temp_root: Path | None = None

        try:
            runtime: LanguageRuntime = get_runtime_for_suffix(language)
            self.backend.ensure_available()
        except ValueError as exc:
            return _blocked_outcome(
                label,
                language,
                f"Execution blocked: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except ExecutionUnavailable as exc:
            return _blocked_outcome(
                label,
                language,
                f"Execution blocked: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except Exception as exc:
            return _blocked_outcome(
                label,
                language,
                f"Execution failed: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        try:
            temp_root, snapshot_dir, build_dir = self._prepare_dirs()
            create_workspace_snapshot(
                workspace_root,
                snapshot_dir,
                max_bytes=self.settings.snapshot_max_bytes,
                max_files=self.settings.snapshot_max_files,
            )

            token = token or current_token()
            compile_status = "SKIPPED"
            compiler_output = ""

            if not run_only:
                compile_cmd = runtime.compile_command(
                    entry_relative, snapshot_dir, build_dir
                )
                if compile_cmd is not None:
                    compile_outcome = self.backend.run_step(
                        StepSpec(
                            argv=compile_cmd.argv,
                            workspace_dir=snapshot_dir,
                            build_dir=build_dir,
                            timeout_seconds=self.settings.compile_timeout_seconds,
                            env=compile_cmd.env,
                        ),
                        token=token,
                    )

                    if compile_outcome.cancelled:
                        return _blocked_outcome(
                            label,
                            runtime.name,
                            "Execution blocked: Execution cancelled.",
                            duration_ms=int((time.monotonic() - started) * 1000),
                        )

                    if compile_outcome.engine_error:
                        return ExecutionOutcome(
                            label=label,
                            language=runtime.name,
                            compile_status="FAILED",
                            run_status="NOT_RUN",
                            exit_code=compile_outcome.exit_code,
                            compiler_output=_combine_output(
                                compile_outcome.stdout, compile_outcome.stderr
                            ),
                            stderr="Execution failed: isolated compilation backend error.",
                            backend_error=True,
                            duration_ms=int((time.monotonic() - started) * 1000),
                        )

                    if compile_outcome.timed_out:
                        return ExecutionOutcome(
                            label=label,
                            language=runtime.name,
                            compile_status="FAILED",
                            run_status="NOT_RUN",
                            exit_code=compile_outcome.exit_code,
                            compiler_output=_combine_output(
                                compile_outcome.stdout, compile_outcome.stderr
                            ),
                            stderr="Compilation timed out.",
                            timed_out=True,
                            duration_ms=int((time.monotonic() - started) * 1000),
                        )

                    lowered = (
                        compile_outcome.stdout + "\n" + compile_outcome.stderr
                    ).lower()
                    if compile_outcome.exit_code in {126, 127} and (
                        "not found" in lowered
                        or "executable file not found" in lowered
                        or "permission denied" in lowered
                    ):
                        return _blocked_outcome(
                            label,
                            runtime.name,
                            "Execution failed: required compiler or runtime is "
                            "not available in the executor image.",
                            duration_ms=int((time.monotonic() - started) * 1000),
                        )

                    compiler_output = _combine_output(
                        compile_outcome.stdout, compile_outcome.stderr
                    )
                    if compile_outcome.exit_code != 0:
                        return ExecutionOutcome(
                            label=label,
                            language=runtime.name,
                            compile_status="FAILED",
                            run_status="NOT_RUN",
                            exit_code=compile_outcome.exit_code,
                            compiler_output=compiler_output,
                            duration_ms=int((time.monotonic() - started) * 1000),
                        )

                    compile_status = "PASSED"

            try:
                run_cmd: RuntimeCommand = runtime.run_command(
                    entry_relative, snapshot_dir, build_dir
                )
            except Exception as exc:
                return ExecutionOutcome(
                    label=label,
                    language=runtime.name,
                    compile_status=compile_status,
                    run_status="FAILED",
                    exit_code=1,
                    compiler_output=compiler_output,
                    stderr=f"Execution failed: {exc}",
                    backend_error=True,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )

            run_outcome: StepOutcome = self.backend.run_step(
                StepSpec(
                    argv=run_cmd.argv,
                    workspace_dir=snapshot_dir,
                    build_dir=build_dir,
                    timeout_seconds=timeout_seconds,
                    stdin=input_text,
                    env=run_cmd.env,
                ),
                token=token,
            )

            if run_outcome.cancelled:
                return _blocked_outcome(
                    label,
                    runtime.name,
                    "Execution blocked: Execution cancelled.",
                    duration_ms=int((time.monotonic() - started) * 1000),
                )

            stderr = run_outcome.stderr
            backend_error = False
            timed_out = run_outcome.timed_out

            if run_outcome.engine_error:
                backend_error = True
                stderr = (
                    "Execution failed: isolated execution backend error.\n" + stderr
                )
            elif run_outcome.timed_out:
                stderr = "Program execution timed out.\n" + stderr

            run_status = (
                "PASSED"
                if (not timed_out and not backend_error and run_outcome.exit_code == 0)
                else "FAILED"
            )

            return ExecutionOutcome(
                label=label,
                language=runtime.name,
                compile_status=compile_status,
                run_status=run_status,
                exit_code=run_outcome.exit_code,
                stdout=run_outcome.stdout,
                stderr=stderr,
                compiler_output=compiler_output,
                timed_out=timed_out,
                backend_error=backend_error,
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        except SnapshotError as exc:
            return _blocked_outcome(
                label,
                language,
                f"Execution blocked: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except Exception as exc:
            logger.exception("Unexpected execution service error")
            return _blocked_outcome(
                label,
                language,
                f"Execution failed: {type(exc).__name__}: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        finally:
            if temp_root is not None:
                shutil.rmtree(temp_root, ignore_errors=True)

    def run_pytest(
        self,
        workspace_root: Path,
        target_relative: str,
        timeout_seconds: int,
        token: CancellationToken | None = None,
    ) -> str:
        started = time.monotonic()

        def render(status: str, exit_code: int, output: str) -> str:
            return format_pytest_output(
                status=status,
                exit_code=exit_code,
                output=output,
            )

        try:
            self.backend.ensure_available()
        except ExecutionUnavailable as exc:
            return render("BLOCKED", 1, f"Execution blocked: {exc}")
        except Exception as exc:
            return render("BLOCKED", 1, f"Execution failed: {exc}")

        temp_root: Path | None = None
        try:
            temp_root, snapshot_dir, build_dir = self._prepare_dirs()
            create_workspace_snapshot(
                workspace_root,
                snapshot_dir,
                max_bytes=self.settings.snapshot_max_bytes,
                max_files=self.settings.snapshot_max_files,
            )

            normalized = target_relative.replace("\\", "/").lstrip("/")
            if normalized in {"", "."}:
                container_target = CONTAINER_WORKSPACE
                host_target = snapshot_dir
            else:
                container_target = f"{CONTAINER_WORKSPACE}/{normalized}"
                host_target = snapshot_dir / normalized

            if not host_target.exists():
                return render(
                    "BLOCKED",
                    1,
                    f"Execution blocked: test target not present in snapshot: {target_relative}",
                )

            token = token or current_token()
            outcome = self.backend.run_step(
                StepSpec(
                    argv=[
                        "python3",
                        "-m",
                        "pytest",
                        "-v",
                        "-p",
                        "no:cacheprovider",
                        "--",
                        container_target,
                    ],
                    workspace_dir=snapshot_dir,
                    build_dir=build_dir,
                    timeout_seconds=timeout_seconds,
                    env={
                        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                    },
                ),
                token=token,
            )

            output = _combine_output(outcome.stdout, outcome.stderr)

            if outcome.cancelled:
                return render("BLOCKED", 1, "Execution blocked: Execution cancelled.")
            if outcome.engine_error:
                return render(
                    "BLOCKED",
                    1,
                    "Execution failed: isolated execution backend error.\n" + output,
                )
            if outcome.timed_out:
                return render(
                    "FAILED",
                    outcome.exit_code,
                    "Tests timed out.\n" + output,
                )

            status = "PASSED" if outcome.exit_code == 0 else "FAILED"
            return render(status, outcome.exit_code, output[-12000:])

        except SnapshotError as exc:
            return render("BLOCKED", 1, f"Execution blocked: {exc}")
        except Exception as exc:
            logger.exception("Unexpected pytest execution error")
            return render(
                "FAILED",
                1,
                f"Execution failed: {type(exc).__name__}: {exc}",
            )
        finally:
            if temp_root is not None:
                shutil.rmtree(temp_root, ignore_errors=True)
            logger.info(
                "pytest isolated execution finished in %sms",
                int((time.monotonic() - started) * 1000),
            )


def get_execution_service() -> ExecutionService:
    return ExecutionService()
