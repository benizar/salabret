"""Operator-facing Make help stays aligned, discoverable and safe to inspect."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
PANTENA = Path(os.environ.get("ACQUISITION_DIR", ROOT.parent / "pantena"))


@pytest.fixture(params=[ROOT, PANTENA], ids=["salabret", "pantena"])
def checkout(request: pytest.FixtureRequest) -> Path:
    """Exercise both independent Makefiles when the Pantena checkout is present."""
    directory = request.param
    if not (directory / "Makefile").exists():
        pytest.skip("The independent Pantena checkout is not installed")
    return directory


def run_make(directory: Path, *arguments: str, **overrides: str) -> subprocess.CompletedProcess[str]:
    """Capture Make output without inherited terminal, color or selection state."""
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(("ACQ_", "HELP_", "MAKE"))
                   and key not in {"NO_COLOR", "FORCE_COLOR", "COLUMNS"}}
    environment.update(TERM="xterm", COLUMNS="120")
    environment.update(overrides)
    return subprocess.run(["make", "--no-print-directory", *arguments], cwd=directory,
                          env=environment, capture_output=True, text=True, check=False)


def test_help_and_default_target_are_english_read_only_and_list_map_sources(checkout: Path, tmp_path: Path) -> None:
    """The exact command the user runs exposes the catalog without starting services."""
    arguments = ("COLOR=never", "DOCKER=false", "COMPOSE=false", "PYTHON=false", f"DATA_ROOT={tmp_path / 'untouched'}")
    explicit = run_make(checkout, "help", *arguments)
    default = run_make(checkout, *arguments)
    assert explicit.returncode == default.returncode == 0, explicit.stderr
    assert explicit.stdout == default.stdout
    assert "TARGET" in explicit.stdout and "PARAMETERS" in explicit.stdout and "DESCRIPTION" in explicit.stdout
    assert "make map-sources" in explicit.stdout
    assert "Usage:" in explicit.stdout and "Help does not execute tasks." in explicit.stdout
    assert not any(word in explicit.stdout for word in ("Construir", "Arrancar", "Mostrar tareas", "Comando desconocido"))
    assert not (tmp_path / "untouched").exists()


def test_help_columns_are_aligned_and_wrap_at_terminal_width(checkout: Path) -> None:
    """Command and parameter length must not shift the description column."""
    result = run_make(checkout, "help", "COLOR=never")
    assert result.returncode == 0, result.stderr
    header = next(line for line in result.stdout.splitlines() if "PARAMETERS" in line and "DESCRIPTION" in line)
    column = header.index("DESCRIPTION")
    rows = [line for line in result.stdout.splitlines() if line.startswith("  make ")]
    assert len(rows) >= 10
    for row in rows:
        assert len(row) > column and row[column] != " ", row
    narrow = run_make(checkout, "help", "COLOR=never", COLUMNS="80")
    assert narrow.returncode == 0, narrow.stderr
    assert "PARAMETERS" not in next(line for line in narrow.stdout.splitlines() if "TARGET" in line)
    assert max(map(len, narrow.stdout.splitlines())) <= 80


def test_color_policy_is_explicit_and_does_not_change_layout(checkout: Path) -> None:
    """Redirection stays plain; forced color highlights commands and parameters."""
    plain = run_make(checkout, "help", "COLOR=auto")
    assert "\x1b[" not in plain.stdout
    colored = run_make(checkout, "help", "COLOR=always")
    assert colored.returncode == 0, colored.stderr
    assert "\x1b[36m" in colored.stdout and "\x1b[33m" in colored.stdout
    assert re.sub(r"\x1b\[[0-9;]*m", "", colored.stdout) == plain.stdout
    disabled = run_make(checkout, "help", "COLOR=auto", FORCE_COLOR="1", NO_COLOR="1")
    assert "\x1b[" not in disabled.stdout
    assert run_make(checkout, "help", "COLOR=invalid").returncode != 0


def test_section_and_command_drilldown_expose_details_and_advanced_tasks(checkout: Path) -> None:
    """Filtered help navigates to usage and advanced tasks without running them."""
    section = "data" if checkout == ROOT else "catalog"
    selected = run_make(checkout, "help", f"SECTION={section}", "COLOR=never")
    assert selected.returncode == 0, selected.stderr
    assert "make map-sources" in selected.stdout and "make mission-init " not in selected.stdout
    detail = run_make(checkout, "help", "COMMAND=map-sources", "COLOR=never", "PYTHON=false", "DOCKER=false")
    assert detail.returncode == 0, detail.stderr
    for parameter in ("PROVIDER", "PRODUCT", "ACCESS", "YEAR", "FORMAT"):
        assert parameter in detail.stdout
    assert "Usage:" in detail.stdout and "Defined: Makefile:" in detail.stdout
    ordinary = run_make(checkout, "help", "COLOR=never")
    complete = run_make(checkout, "help-all", "COLOR=never")
    assert "make cli " not in ordinary.stdout and "make cli " in complete.stdout
    for argument in ("SECTION=missing", "COMMAND=missing"):
        assert run_make(checkout, "help", argument).returncode != 0


def test_user_input_to_help_is_data_and_cannot_execute_shell_commands(checkout: Path, tmp_path: Path) -> None:
    """A malformed command name must never become a shell recipe."""
    marker = tmp_path / "should-not-exist"
    result = run_make(checkout, "help", f"COMMAND=missing; touch {marker}")
    assert result.returncode != 0
    assert not marker.exists()


def test_root_proxy_forwards_catalog_filters_to_an_independent_checkout(tmp_path: Path) -> None:
    """Salabret delegates to an explicit checkout, including paths with spaces."""
    acquisition = tmp_path / "independent checkout"
    acquisition.mkdir()
    (acquisition / "Makefile").write_text(
        '.PHONY: map-sources help\n'
        'map-sources:\n\t@printf "provider=%s product=%s access=%s\\n" "$(PROVIDER)" "$(PRODUCT)" "$(ACCESS)"\n'
        'help:\n\t@printf "Acquisition help: %s\\n" "$(COMMAND)"\n'
    )
    result = run_make(ROOT, "map-sources", f"ACQUISITION_DIR={acquisition}",
                      "PROVIDER=ign", "PRODUCT=pnoa-anual", "ACCESS=wms", "DOCKER=false")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "provider=ign product=pnoa-anual access=wms\n"
    help_result = run_make(ROOT, "acquisition-help", f"ACQUISITION_DIR={acquisition}", "COMMAND=download")
    assert help_result.returncode == 0, help_result.stderr
    assert help_result.stdout == "Acquisition help: download\n"


def test_missing_acquisition_checkout_provides_a_concrete_recovery_message(tmp_path: Path) -> None:
    """A fresh Salabret clone explains the optional checkout rather than failing silently."""
    path = tmp_path / "not-installed"
    result = run_make(ROOT, "map-sources", f"ACQUISITION_DIR={path}")
    assert result.returncode != 0
    assert "Acquisition checkout not found" in result.stderr
    assert "ACQUISITION_DIR=/path/to/checkout" in result.stderr
    assert not path.exists()


def test_standalone_checkouts_ship_the_same_renderer() -> None:
    """The independent Pantena repository must not depend on Salabret's script path."""
    if not PANTENA.exists():
        pytest.skip("Independent Pantena checkout not installed")
    assert (ROOT / "scripts/make_help.awk").read_bytes() == (PANTENA / "scripts/make_help.awk").read_bytes()
