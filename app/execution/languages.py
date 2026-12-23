"""Extensible language runtime registry for isolated execution."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..guardrails.path_validator import BLOCKED_DIRECTORIES, is_link_or_junction, is_sensitive_path

CONTAINER_WORKSPACE = "/workspace"
CONTAINER_BUILD = "/build"


@dataclass
class RuntimeCommand:
    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)


class LanguageRuntime:
    """Base class for a language runtime supported by the executor."""

    name = "base"
    suffixes: tuple[str, ...] = ()

    def compile_command(
        self,
        entry_relative: str,
        workspace: Path,
        build_dir: Path,
    ) -> RuntimeCommand | None:
        return None

    def run_command(
        self,
        entry_relative: str,
        workspace: Path,
        build_dir: Path,
    ) -> RuntimeCommand:
        raise NotImplementedError


_RUNTIMES: list[LanguageRuntime] = []
_SUFFIX_MAP: dict[str, LanguageRuntime] = {}


def register_runtime(runtime: LanguageRuntime, *, replace: bool = False) -> None:
    """Register a language runtime without modifying the executor."""

    if not runtime.suffixes:
        raise ValueError("A language runtime must declare at least one suffix.")

    normalized = [suffix.lower() for suffix in runtime.suffixes]
    conflicts = [s for s in normalized if s in _SUFFIX_MAP and not replace]
    if conflicts:
        raise ValueError(
            f"Suffix already registered: {', '.join(sorted(conflicts))}"
        )

    if replace:
        for suffix in normalized:
            existing = _SUFFIX_MAP.get(suffix)
            if existing is not None and existing in _RUNTIMES:
                _RUNTIMES.remove(existing)

    for suffix in normalized:
        _SUFFIX_MAP[suffix] = runtime
    if runtime not in _RUNTIMES:
        _RUNTIMES.append(runtime)


def get_runtime_for_suffix(suffix: str) -> LanguageRuntime:
    runtime = _SUFFIX_MAP.get(suffix.lower())
    if runtime is None:
        raise ValueError(
            "Unsupported file type. Supported: .py, .java, .js, .mjs, .cjs, "
            ".ts, .c, .cpp, .cc, .cxx"
        )
    return runtime


def registered_runtimes() -> list[str]:
    return sorted(_SUFFIX_MAP)


def _container_path(relative: str) -> str:
    relative = relative.replace("\\", "/").lstrip("/")
    return f"{CONTAINER_WORKSPACE}/{relative}" if relative else CONTAINER_WORKSPACE


def _build_path(relative: str) -> str:
    relative = relative.replace("\\", "/").lstrip("/")
    return f"{CONTAINER_BUILD}/{relative}" if relative else CONTAINER_BUILD


def _find_upwards(start_file: Path, workspace: Path, filename: str) -> Path | None:
    current = start_file.parent
    workspace = workspace.resolve()
    while True:
        candidate = current / filename
        if candidate.is_file():
            return candidate
        if current == workspace:
            break
        if current.parent == current:
            break
        current = current.parent
    return None


def _snapshot_source_files(workspace: Path, suffixes: set[str]) -> list[str]:
    blocked = {name.casefold() for name in BLOCKED_DIRECTORIES}
    found: list[str] = []
    for current, dirs, files in os.walk(workspace, followlinks=False):
        current_path = Path(current)
        dirs[:] = [
            d
            for d in dirs
            if d.casefold() not in blocked
            and not is_link_or_junction(current_path / d)
        ]
        for filename in files:
            path = current_path / filename
            if path.suffix.lower() not in suffixes:
                continue
            try:
                relative = path.relative_to(workspace)
            except ValueError:
                continue
            if is_link_or_junction(path) or is_sensitive_path(relative):
                continue
            if path.is_file():
                found.append(relative.as_posix())
    found.sort()
    return found


class PythonRuntime(LanguageRuntime):
    name = "python"
    suffixes = (".py",)

    def compile_command(self, entry_relative, workspace, build_dir):
        return RuntimeCommand(
            argv=[
                "python3",
                "-m",
                "py_compile",
                _container_path(entry_relative),
            ],
            env={"PYTHONPYCACHEPREFIX": "/build/pycache"},
        )

    def run_command(self, entry_relative, workspace, build_dir):
        return RuntimeCommand(
            argv=["python3", _container_path(entry_relative)],
            env={"PYTHONPYCACHEPREFIX": "/build/pycache"},
        )


class JavaScriptRuntime(LanguageRuntime):
    name = "javascript"
    suffixes = (".js", ".mjs", ".cjs")

    def compile_command(self, entry_relative, workspace, build_dir):
        return RuntimeCommand(
            argv=["node", "--check", _container_path(entry_relative)]
        )

    def run_command(self, entry_relative, workspace, build_dir):
        return RuntimeCommand(
            argv=["node", _container_path(entry_relative)]
        )


class TypeScriptRuntime(LanguageRuntime):
    name = "typescript"
    suffixes = (".ts",)

    def compile_command(self, entry_relative, workspace, build_dir):
        entry_path = workspace / entry_relative
        tsconfig = _find_upwards(entry_path, workspace, "tsconfig.json")

        if tsconfig is not None:
            tsconfig_relative = tsconfig.relative_to(workspace).as_posix()
            return RuntimeCommand(
                argv=[
                    "tsc",
                    "-p",
                    _container_path(tsconfig_relative),
                    "--outDir",
                    CONTAINER_BUILD,
                    "--noEmit",
                    "false",
                    "--incremental",
                    "false",
                    "--tsBuildInfoFile",
                    "/build/.tsbuildinfo",
                ]
            )

        package_json = _find_upwards(entry_path, workspace, "package.json")
        module_type = ""
        if package_json is not None:
            try:
                import json

                data = json.loads(package_json.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    module_type = str(data.get("type", ""))
            except (OSError, ValueError):
                module_type = ""

        argv = [
            "tsc",
            "--noEmit",
            "false",
            "--outDir",
            CONTAINER_BUILD,
            "--rootDir",
            CONTAINER_WORKSPACE,
            "--target",
            "ES2022",
            "--esModuleInterop",
            "--skipLibCheck",
            _container_path(entry_relative),
        ]
        if module_type == "module":
            argv[1:1] = [
                "--module",
                "NodeNext",
                "--moduleResolution",
                "NodeNext",
            ]
        else:
            argv[1:1] = [
                "--module",
                "commonjs",
                "--moduleResolution",
                "node",
            ]
        return RuntimeCommand(argv=argv)

    def run_command(self, entry_relative, workspace, build_dir):
        expected = build_dir / (Path(entry_relative).with_suffix(".js"))
        candidates = sorted(build_dir.rglob("*.js"))
        chosen: Path | None = None

        if expected.is_file():
            chosen = expected
        elif len(candidates) == 1:
            chosen = candidates[0]
        else:
            stem_matches = [
                candidate for candidate in candidates if candidate.stem == Path(entry_relative).stem
            ]
            if len(stem_matches) == 1:
                chosen = stem_matches[0]
            elif candidates:
                chosen = candidates[0]

        if chosen is None:
            raise RuntimeError(
                "TypeScript compilation produced no JavaScript output."
            )

        relative = chosen.relative_to(build_dir).as_posix()
        return RuntimeCommand(argv=["node", _build_path(relative)])


def detect_java_entry(path: Path) -> str:
    """Return the Java fully qualified class name for a source file."""

    try:
        with path.open("r", encoding="utf-8") as source_file:
            source = source_file.read()
    except (OSError, UnicodeDecodeError):
        return path.stem

    match = re.search(r"(?m)^\s*package\s+([\w.]+)\s*;", source)
    if match:
        return f"{match.group(1)}.{path.stem}"
    return path.stem


class JavaRuntime(LanguageRuntime):
    name = "java"
    suffixes = (".java",)

    def compile_command(self, entry_relative, workspace, build_dir):
        sources = _snapshot_source_files(workspace, {".java"})
        if len(sources) > 500:
            raise RuntimeError(
                "Java project contains too many source files to compile safely."
            )
        if not sources:
            raise RuntimeError("No Java source files were found in the workspace.")
        return RuntimeCommand(
            argv=[
                "javac",
                "-encoding",
                "UTF-8",
                "-d",
                CONTAINER_BUILD,
                *[_container_path(source) for source in sources],
            ]
        )

    def run_command(self, entry_relative, workspace, build_dir):
        entry_class = detect_java_entry(workspace / entry_relative)
        return RuntimeCommand(
            argv=["java", "-cp", CONTAINER_BUILD, entry_class]
        )


class CRuntime(LanguageRuntime):
    name = "c"
    suffixes = (".c",)

    def compile_command(self, entry_relative, workspace, build_dir):
        sources = _snapshot_source_files(workspace, {".c"})
        return RuntimeCommand(
            argv=[
                "gcc",
                "-O0",
                *[_container_path(source) for source in sources],
                "-o",
                _build_path("program"),
            ]
        )

    def run_command(self, entry_relative, workspace, build_dir):
        return RuntimeCommand(argv=[_build_path("program")])


class CppRuntime(LanguageRuntime):
    name = "cpp"
    suffixes = (".cpp", ".cc", ".cxx")

    def compile_command(self, entry_relative, workspace, build_dir):
        sources = _snapshot_source_files(workspace, {".cpp", ".cc", ".cxx"})
        return RuntimeCommand(
            argv=[
                "g++",
                "-O0",
                *[_container_path(source) for source in sources],
                "-o",
                _build_path("program"),
            ]
        )

    def run_command(self, entry_relative, workspace, build_dir):
        return RuntimeCommand(argv=[_build_path("program")])


def register_builtin_runtimes() -> None:
    for runtime in (
        PythonRuntime(),
        JavaScriptRuntime(),
        TypeScriptRuntime(),
        JavaRuntime(),
        CRuntime(),
        CppRuntime(),
    ):
        register_runtime(runtime, replace=True)


register_builtin_runtimes()
