"""Each Lambda zip's entrypoint loads only the packages that zip carries."""

from __future__ import annotations

import subprocess
import sys

import pytest


def modules_loaded_by(entrypoint: str) -> set[str]:
    """Import an entrypoint in a fresh interpreter and list what it loaded.

    Args:
        entrypoint: The dotted module to import.

    Returns:
        Every module name the interpreter holds after the import.
    """
    script = f"import sys, {entrypoint}; print('\\n'.join(sys.modules))"
    result = subprocess.run([sys.executable, "-c", script], check=True, capture_output=True, text=True)  # noqa: S603
    return set(result.stdout.splitlines())


def test_the_api_never_loads_duckdb() -> None:
    """The API zip carries no DuckDB, so building the whole app must not import it."""
    assert "duckdb" not in modules_loaded_by("app.main")


@pytest.mark.parametrize("package", ["anthropic", "fastapi", "starlette", "uvicorn"])
def test_compaction_never_loads_the_web_stack(package: str) -> None:
    """The compaction zip carries only its own dependency group."""
    loaded = modules_loaded_by("app.compaction_lambda")

    assert "duckdb" in loaded
    assert package not in loaded
