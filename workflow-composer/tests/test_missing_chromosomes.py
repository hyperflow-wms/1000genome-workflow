"""
Tests for planning when ``data.csv`` lacks a requested chromosome.

``generate_workflow`` builds the workflow from the chromosomes in
``data.csv``. ``plan_workflow``, and through it ``compose`` and ``plan``,
asks for the chromosomes of the intent's regions or its ``chromosomes``.
The default ``data.csv`` (``workflow-generator/data.csv``) lists chromosomes
1 to 10.

1. ``generate_workflow`` raises ``ValueError`` when the chromosome filter
   names a chromosome that ``data.csv`` lacks. The message names each
   missing chromosome once, in the same order for any filter order, names
   the ``data.csv`` path and lists the chromosomes the file has. A filter
   that ``data.csv`` covers gives a workflow for those chromosomes.
2. ``plan_workflow`` with the HLA (6) and BRCA1 (17) regions raises it.
3. ``compose`` and ``plan`` print ``Error: <message>`` to stderr, exit 1
   and write no plan.

No network and no LLM call: ``interpret_research_question`` is replaced by
a stub.
"""
from __future__ import annotations

import pytest
from click.testing import CliRunner

from workflow_composer.cli import cli
from workflow_composer.core import planner
from workflow_composer.core.data_resolver import KNOWN_REGIONS
from workflow_composer.core.generator import generate_workflow
from workflow_composer.core.models import ResearchIntent
from workflow_composer.interpretation import llm_interpreter

DATA_CSV = planner.DEFAULT_DATA_CSV
AVAILABLE = [str(c) for c in range(1, 11)]


def _missing_message(missing: list[str]) -> str:
    """The error for the default ``data.csv`` lacking ``missing``."""
    return f"Chromosomes not in {DATA_CSV}: {missing}. Available: {AVAILABLE}"


def _stub_interpreter(monkeypatch, regions: list[str]) -> None:
    """Make ``interpret_research_question`` return an intent with the table's ``regions``."""
    def interpret(question, config=None):
        return ResearchIntent(
            analysis_type="population_comparison",
            populations=["EUR", "AFR"],
            regions=[KNOWN_REGIONS[name].model_copy() for name in regions],
        )

    monkeypatch.setattr(llm_interpreter, "interpret_research_question", interpret)


# ---------------------------------------------------------------------------
# 1. generate_workflow
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("chromosome_filter, missing", [
    pytest.param(["6", "17"], ["17"], id="one-of-two"),
    pytest.param(["17", "22"], ["17", "22"], id="both"),
    pytest.param(["22", "17"], ["17", "22"], id="both-reversed"),
    pytest.param(["17", "6", "17"], ["17"], id="repeated"),
])
def test_generate_names_missing_chromosomes(chromosome_filter, missing):
    with pytest.raises(ValueError) as error:
        generate_workflow(
            data_csv=DATA_CSV,
            populations_dir=planner.DEFAULT_POPULATIONS_DIR,
            ind_jobs=2,
            chromosome_filter=chromosome_filter,
        )

    assert str(error.value) == _missing_message(missing)


def test_generate_covered_filter_gives_its_chromosomes():
    workflow = generate_workflow(
        data_csv=DATA_CSV,
        populations_dir=planner.DEFAULT_POPULATIONS_DIR,
        ind_jobs=2,
        chromosome_filter=["6"],
    )

    chromosomes = {
        p["config"]["executor"]["args"][1]
        for p in workflow["processes"] if p["name"] == "individuals"
    }
    assert chromosomes == {"6"}


# ---------------------------------------------------------------------------
# 2. plan_workflow
# ---------------------------------------------------------------------------

def test_plan_workflow_stops_on_brca1():
    intent = ResearchIntent(
        analysis_type="population_comparison",
        populations=["EUR", "AFR"],
        regions=[KNOWN_REGIONS["HLA"], KNOWN_REGIONS["BRCA1"]],
    )

    with pytest.raises(ValueError) as error:
        planner.plan_workflow(intent, compute_environment="local")

    assert str(error.value) == _missing_message(["17"])


# ---------------------------------------------------------------------------
# 3. compose and plan
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("to_file", [False, True], ids=["stdout", "output-file"])
def test_compose_stops_on_brca1(monkeypatch, tmp_path, to_file):
    _stub_interpreter(monkeypatch, ["HLA", "BRCA1"])
    plan_file = tmp_path / "plan.json"
    args = ["compose", "Compare EUR and AFR in HLA and BRCA1", "--json-only"]
    if to_file:
        args += ["--output", str(plan_file)]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 1, result.output or result.exception
    assert result.stderr.splitlines()[-1] == f"Error: {_missing_message(['17'])}"
    assert result.stdout == ""
    assert not plan_file.exists()


def test_plan_stops_on_chromosome_22():
    intent = ResearchIntent(
        analysis_type="population_comparison",
        populations=["EUR", "AFR"],
        chromosomes=["6", "22"],
    )

    result = CliRunner().invoke(cli, ["plan", intent.model_dump_json(), "--env", "local"])

    assert result.exit_code == 1, result.output or result.exception
    assert result.stderr.splitlines()[-1] == f"Error: {_missing_message(['22'])}"
    assert result.stdout == ""
