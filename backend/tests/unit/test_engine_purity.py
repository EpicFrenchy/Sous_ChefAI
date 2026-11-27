"""Belt-and-braces check alongside import-linter: the engine package does no I/O.

Scans every module in app/engine for forbidden imports and for calls that do I/O or read time.
"""

import ast
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parents[2] / "app" / "engine"

FORBIDDEN_MODULES = {
    "time",
    "asyncio",
    "socket",
    "os",
    "io",
    "pathlib",
    "subprocess",
    "http",
    "urllib",
    "random",
    "threading",
    "logging",
    "fastapi",
    "uvicorn",
    "yaml",
    "requests",
    "datetime",
}
FORBIDDEN_APP_PREFIXES = (
    "app.events",
    "app.sensors",
    "app.vision",
    "app.voice",
    "app.storage",
    "app.api",
    "app.scenarios",
    "app.console",
    "app.recipes",
)
FORBIDDEN_CALLS = {"open", "print", "input", "exec", "eval"}


def _engine_files() -> list[Path]:
    return sorted(ENGINE_DIR.rglob("*.py"))


def test_engine_has_modules() -> None:
    assert _engine_files(), "engine package should exist"


def test_engine_imports_are_pure() -> None:
    problems: list[str] = []
    for path in _engine_files():
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                if name.split(".")[0] in FORBIDDEN_MODULES or name.startswith(
                    FORBIDDEN_APP_PREFIXES
                ):
                    problems.append(f"{path.name}: import {name}")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in FORBIDDEN_CALLS
            ):
                problems.append(f"{path.name}:{node.lineno}: call {node.func.id}()")
    assert not problems, "\n".join(problems)
