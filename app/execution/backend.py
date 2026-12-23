"""Docker-based isolated execution backend.

No host execution fallback exists. If Docker or the executor image is not
available, execution fails with an actionable error instead of running
untrusted code directly on the host.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from ..cancellation import CancellationToken, current_token
from ..config import ExecutionSettings, load_execution_settings

logger = logging.getLogger(__name__)


class ExecutionUnavailable(RuntimeError):
    """Raised when the isolated execution backend cannot be used."""


@dataclass
class StepSpec:
    argv: list[str]
    workspace_dir: Path
    build_dir: Path
    timeout_seconds: int
    stdin: str = ""
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class StepOutcome:
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    cancelled: bool = False
    engine_error: bool = False
    duration_ms: int = 0


class ExecutionBackend:
    def run_step(
        self,
        spec: StepSpec,
        token: CancellationToken | None = None,
    ) -> StepOutcome:  # pragma: no cover - interface
        raise NotImplementedError


def _docker_executable() -> str:
    candidates = ("docker.exe", "docker") if os.name == "nt" else ("docker",)
    executable = None
    for candidate in candidates:
        executable = shutil.which(candidate)
        if executable:
            break
    if not executable:
        raise ExecutionUnavailable(
            "Docker is not installed or not on PATH. Install Docker Desktop "
            "or Docker Engine and build the executor image: "
            "docker build -t vibetalker-executor:latest docker/executor"
        )
    # On Windows, ``shutil.which("docker")`` can resolve an extensionless
    # wrapper script that CreateProcess cannot launch. Prefer the real .exe.
    if os.name == "nt" and not executable.lower().endswith(".exe"):
        exe_candidate = f"{executable}.exe"
        if os.path.isfile(exe_candidate):
            executable = exe_candidate
    return executable


def build_container_command(
    *,
    docker: str,
    settings: ExecutionSettings,
    spec: StepSpec,
    container_name: str,
) -> list[str]:
    """Construct the hardened Docker invocation for a single step."""

    workspace = spec.workspace_dir.resolve()
    build_dir = spec.build_dir.resolve()

    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "NODE_ENV": "production",
    }
    env.update(spec.env)

    command = [
        docker,
        "run",
        "--rm",
        "--name",
        container_name,
        "--interactive",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--user",
        "10001:10001",
        "--pids-limit",
        str(settings.pids_limit),
        "--memory",
        f"{settings.memory_mb}m",
        "--memory-swap",
        f"{settings.memory_mb}m",
        "--cpus",
        str(settings.cpus),
        "--ulimit",
        "nofile=256:256",
        "--ipc",
        "private",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
        "--workdir",
        "/workspace",
    ]

    for key, value in sorted(env.items()):
        command.extend(["--env", f"{key}={value}"])

    command.extend(
        [
            "--mount",
            f"type=bind,source={workspace},target=/workspace,readonly",
            "--mount",
            f"type=bind,source={build_dir},target=/build",
            settings.image,
            *spec.argv,
        ]
    )
    return command


class DockerBackend(ExecutionBackend):
    def __init__(self, settings: ExecutionSettings | None = None) -> None:
        self.settings = settings or load_execution_settings()
        self._checked = False
        self._check_lock = threading.Lock()

    def ensure_available(self) -> None:
        if self._checked:
            return

        with self._check_lock:
            if self._checked:
                return

            docker = _docker_executable()
            try:
                info = subprocess.run(
                    [docker, "info", "--format", "{{.ServerVersion}}"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    shell=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise ExecutionUnavailable(
                    "Docker daemon did not respond. Is Docker running?"
                ) from exc
            except OSError as exc:
                raise ExecutionUnavailable(f"Could not run Docker: {exc}") from exc

            if info.returncode != 0:
                raise ExecutionUnavailable(
                    "Docker daemon is unavailable. Start Docker and retry."
                )

            inspect = subprocess.run(
                [docker, "image", "inspect", self.settings.image],
                capture_output=True,
                text=True,
                timeout=15,
                shell=False,
            )
            if inspect.returncode != 0:
                raise ExecutionUnavailable(
                    f"Executor image '{self.settings.image}' was not found. "
                    "Build it with: docker build -t "
                    f"{self.settings.image} docker/executor"
                )

            self._checked = True
            logger.info(
                "Isolated execution backend ready (image=%s)",
                self.settings.image,
            )

    def _read_bounded(
        self,
        pipe,
        limit: int,
        result: dict,
        key: str,
    ) -> None:
        chunks: list[bytes] = []
        total = 0
        truncated = False
        try:
            while True:
                chunk = pipe.read(4096)
                if not chunk:
                    break
                if total < limit:
                    take = chunk[: limit - total]
                    chunks.append(take)
                    total += len(take)
                    if len(take) < len(chunk):
                        truncated = True
                else:
                    truncated = True
        except (OSError, ValueError):
            pass
        finally:
            try:
                pipe.close()
            except OSError:
                pass

        text = b"".join(chunks).decode("utf-8", errors="replace")
        if truncated:
            text += "\n[output truncated]"
        result[key] = text

    def _cleanup_container(self, docker: str, name: str) -> None:
        try:
            subprocess.run(
                [docker, "rm", "--force", name],
                capture_output=True,
                text=True,
                timeout=10,
                shell=False,
            )
        except Exception:
            logger.debug("Container cleanup command failed for %s", name)

    def run_step(
        self,
        spec: StepSpec,
        token: CancellationToken | None = None,
    ) -> StepOutcome:
        self.ensure_available()

        token = token or current_token()
        if token is not None and token.is_cancelled():
            return StepOutcome(exit_code=1, cancelled=True)

        if not spec.argv:
            return StepOutcome(
                exit_code=1,
                engine_error=True,
                stderr="No command was provided for execution.",
            )

        docker = _docker_executable()
        container_name = f"vibetalker-{uuid.uuid4().hex[:16]}"
        command = build_container_command(
            docker=docker,
            settings=self.settings,
            spec=spec,
            container_name=container_name,
        )

        started = time.monotonic()
        result = {"stdout": "", "stderr": ""}
        proc: subprocess.Popen | None = None
        timed_out = False
        cancelled = False

        try:
            logger.info(
                "Starting isolated execution container=%s timeout=%ss",
                container_name,
                spec.timeout_seconds,
            )
            proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                start_new_session=True,
            )

            stdout_thread = threading.Thread(
                target=self._read_bounded,
                args=(
                    proc.stdout,
                    self.settings.max_output_bytes,
                    result,
                    "stdout",
                ),
                daemon=True,
            )
            stderr_thread = threading.Thread(
                target=self._read_bounded,
                args=(
                    proc.stderr,
                    self.settings.max_output_bytes,
                    result,
                    "stderr",
                ),
                daemon=True,
            )
            stdout_thread.start()
            stderr_thread.start()

            stdin_bytes = spec.stdin.encode("utf-8")
            stdin_error: list[BaseException] = []

            def write_stdin() -> None:
                try:
                    if proc and proc.stdin:
                        if stdin_bytes:
                            proc.stdin.write(stdin_bytes)
                        proc.stdin.close()
                except (BrokenPipeError, OSError, ValueError) as exc:
                    stdin_error.append(exc)

            stdin_thread = threading.Thread(target=write_stdin, daemon=True)
            stdin_thread.start()

            deadline = started + spec.timeout_seconds
            while True:
                if proc.poll() is not None:
                    break
                if token is not None and token.is_cancelled():
                    cancelled = True
                    self._cleanup_container(docker, container_name)
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    self._cleanup_container(docker, container_name)
                    break
                time.sleep(0.05)

            if proc.poll() is None:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    proc.wait(timeout=5)

            stdout_thread.join(timeout=5)
            stderr_thread.join(timeout=5)
            stdin_thread.join(timeout=1)

            exit_code = proc.returncode if proc.returncode is not None else 1
            stderr_text = result.get("stderr", "")
            if timed_out:
                stderr_text = "Execution timed out.\n" + stderr_text
            elif cancelled:
                stderr_text = "Execution cancelled.\n" + stderr_text

            engine_error = (
                exit_code == 125
                and any(
                    marker in stderr_text.lower()
                    for marker in (
                        "error response from daemon",
                        "docker:",
                        "cannot connect to the docker",
                    )
                )
            )

            if engine_error:
                stderr_text = (
                    "Execution backend error. Check Docker and the executor image.\n"
                    + stderr_text
                )

            return StepOutcome(
                exit_code=exit_code,
                stdout=result.get("stdout", ""),
                stderr=stderr_text,
                timed_out=timed_out,
                cancelled=cancelled,
                engine_error=engine_error,
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        except ExecutionUnavailable:
            raise
        except OSError as exc:
            return StepOutcome(
                exit_code=1,
                engine_error=True,
                stderr=f"Execution backend error: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        finally:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            self._cleanup_container(docker, container_name)
            logger.info(
                "Finished isolated execution container=%s duration=%sms",
                container_name,
                int((time.monotonic() - started) * 1000),
            )


def get_execution_backend() -> ExecutionBackend:
    backend_name = os.getenv(
        "VIBETALKER_EXECUTION_BACKEND", "docker"
    ).strip().lower()
    if backend_name != "docker":
        raise ExecutionUnavailable(
            "Only the 'docker' execution backend is supported. "
            "Direct host execution is disabled."
        )
    return DockerBackend()
