"""
Tests for planning when ``data.csv`` lacks a requested chromosome, and when
a request names a chromosome other than 1 to 22.

``compose`` and ``plan`` build the plan's workflow from ``data.csv``
(``planner.DEFAULT_DATA_CSV``), a preview that reads that file's sample
files, while the plan's data preparation covers every requested chromosome.
The tests write a ``data.csv`` with chromosomes 1 to 8, so that 9 and 10
are missing and chromosome order differs from string order.

1. ``planner.missing_chromosomes`` returns the requested chromosomes that
   ``data.csv`` lacks, each once, in chromosome order: 1 to 22 by number,
   then any others as text.
2. ``generate_workflow`` keeps the filter's chromosomes that ``data.csv``
   has and leaves out the others; with none present the workflow has no
   processes.
3. ``plan_workflow`` for BRCA1 alone, with a ``data.csv`` that lacks 17,
   returns a plan whose workflow has no processes and whose data
   preparation holds BRCA1's tabix step, with its two tabix commands.
4. ``compose`` and 5. ``plan`` exit 0 and write the plan. When a requested
   chromosome is missing they print a warning on stderr that names each
   missing chromosome, the ``data.csv`` path, ``extract-data.sh`` and
   ``g1kwf generate``, says that the plan's counts and run time describe
   only the preview, and that extract-data.sh needs a JSON plan made with
   ``--env local``; for a covered request they print none.
6. With ``--format wfcommons`` both commands write the plan for an empty and
   a partial preview, with the task and file counts of the HyperFlow preview.
7. ``plan_workflow`` raises ``UnsupportedChromosomeError`` for a request that
   names a chromosome other than "1" to "22" (``chr6``, ``99``, X, Y, or a
   region on ``chr7``), naming exactly those chromosomes, also next to a
   supported one. ``plan`` and ``compose`` then stop with one ``Error:`` line
   on stderr, a non-zero exit and no traceback, and write no plan.

No network and no LLM call: ``interpret_research_question`` is replaced by
a stub.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from workflow_composer.cli import cli
from workflow_composer.core import planner
from workflow_composer.core.data_resolver import (
    KNOWN_REGIONS, get_annotation_filename, get_vcf_filename,
)
from workflow_composer.core.generator import generate_workflow
from workflow_composer.core.models import GenomicRegion, ResearchIntent
from workflow_composer.interpretation import llm_interpreter

# Chromosomes in the tests' data.csv.
DATA_CHROMOSOMES = [str(c) for c in range(1, 9)]
HLA_TABIX_REGION = "6:28477797-33448354"
BRCA1_TABIX_REGION = "17:41196312-41277500"


def _write_data_csv(path: Path, chromosomes: list[str]) -> Path:
    """Write a ``data.csv`` that lists a sample file for each of ``chromosomes``."""
    path.write_text("".join(
        f"ALL.chr{c}.250000.vcf,250000,"
        f"ALL.chr{c}.phase3_shapeit2_mvncall_integrated_v5.20130502.sites.annotation.vcf\n"
        for c in chromosomes
    ))
    return path


@pytest.fixture
def data_csv(monkeypatch, tmp_path) -> Path:
    """A ``data.csv`` with chromosomes 1 to 8, set as the planner's default."""
    path = _write_data_csv(tmp_path / "data.csv", DATA_CHROMOSOMES)
    monkeypatch.setattr(planner, "DEFAULT_DATA_CSV", path)
    return path


def _intent(regions: list[str] | None = None, chromosomes: list[str] | None = None) -> ResearchIntent:
    """An EUR and AFR comparison over the table's ``regions`` or over ``chromosomes``."""
    return ResearchIntent(
        analysis_type="population_comparison",
        populations=["EUR", "AFR"],
        regions=[KNOWN_REGIONS[name].model_copy() for name in regions] if regions else None,
        chromosomes=chromosomes,
    )


def _stub_interpreter(monkeypatch, regions: list[str]) -> None:
    """Make ``interpret_research_question`` return an intent with the table's ``regions``."""
    def interpret(question, config=None):
        return _intent(regions=regions)

    monkeypatch.setattr(llm_interpreter, "interpret_research_question", interpret)


def _warned_chromosomes(stderr: str) -> list[str]:
    """The chromosomes the one warning in ``stderr`` names, in its order."""
    warnings = [line for line in stderr.splitlines() if line.startswith("Warning:")]
    assert len(warnings) == 1, stderr
    named = re.search(r"chromosomes? (.+?), which ", warnings[0])
    assert named, warnings[0]
    return named.group(1).split(", ")


def _assert_warning(stderr: str, missing: list[str], data_csv: Path) -> None:
    """``stderr`` holds the warning for ``missing``, naming the preview and how to build the run."""
    assert _warned_chromosomes(stderr) == missing
    for text in (str(data_csv), "preview", "extract-data.sh", "g1kwf generate"):
        assert text in stderr, stderr
    # What the plan's counts describe, and the plan extract-data.sh needs.
    for text in (
        "task and file counts and its estimated run time describe only this preview",
        "extract-data.sh needs a JSON plan made with --env local (compose --json-only, or plan)",
    ):
        assert text in " ".join(stderr.split()), stderr


def _tabix_regions(plan: dict) -> list[str]:
    """The regions of the plan's tabix steps, sorted."""
    return sorted(
        step["region"] for step in plan["data_preparation"]["steps"]
        if step["action"] == "extract_region"
    )


# ---------------------------------------------------------------------------
# 1. missing_chromosomes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("request_, missing", [
    pytest.param({"regions": ["HLA", "BRCA1"]}, ["17"], id="hla-brca1"),
    pytest.param({"regions": ["BRCA1", "TP53"]}, ["17"], id="two-regions-on-17"),
    pytest.param({"chromosomes": ["6", "22"]}, ["22"], id="chromosomes-6-22"),
    pytest.param({"chromosomes": ["Y", "X", "22", "9"]}, ["9", "22", "X", "Y"], id="others-after-numbers"),
    pytest.param({}, [str(c) for c in range(9, 23)], id="whole-genome"),
    pytest.param({"regions": ["HLA"]}, [], id="covered-region"),
    pytest.param({"chromosomes": ["8", "1"]}, [], id="covered-chromosomes"),
])
def test_missing_chromosomes(data_csv, request_, missing):
    assert planner.missing_chromosomes(_intent(**request_)) == missing


# ---------------------------------------------------------------------------
# 2. generate_workflow
# ---------------------------------------------------------------------------

def _generate(data_csv: Path, chromosome_filter: list[str]) -> dict:
    return generate_workflow(
        data_csv=data_csv,
        populations_dir=planner.DEFAULT_POPULATIONS_DIR,
        ind_jobs=2,
        chromosome_filter=chromosome_filter,
    )


def test_generate_leaves_out_missing_chromosome(tmp_path):
    data_csv = _write_data_csv(tmp_path / "data.csv", DATA_CHROMOSOMES)

    workflow = _generate(data_csv, ["6", "17"])

    assert workflow == _generate(data_csv, ["6"])
    chromosomes = {
        p["config"]["executor"]["args"][1]
        for p in workflow["processes"] if p["name"] == "individuals"
    }
    assert chromosomes == {"6"}


def test_generate_without_present_chromosome_has_no_processes(tmp_path):
    data_csv = _write_data_csv(tmp_path / "data.csv", DATA_CHROMOSOMES)

    workflow = _generate(data_csv, ["17", "22"])

    assert workflow["processes"] == []


# ---------------------------------------------------------------------------
# 3. plan_workflow
# ---------------------------------------------------------------------------

def test_plan_workflow_for_brca1_alone(data_csv):
    plan = planner.plan_workflow(_intent(regions=["BRCA1"]), compute_environment="local")

    assert plan.workflow["processes"] == []
    assert plan.task_count == 0
    assert _tabix_regions(json.loads(plan.model_dump_json())) == [BRCA1_TABIX_REGION]
    tabix_step = next(s for s in plan.data_preparation.steps if s.region == BRCA1_TABIX_REGION)
    assert all(cmd.startswith("tabix -h ") for cmd in tabix_step.commands), tabix_step.commands
    assert tabix_step.source.endswith(get_vcf_filename("17"))
    assert tabix_step.annotation_source.endswith(get_annotation_filename("17"))
    assert (tabix_step.output_file, tabix_step.output_annotation) == (
        "ALL.chr17.brca1.vcf", "ALL.chr17.brca1.annotation.vcf",
    )
    assert tabix_step.commands == [
        f"tabix -h {tabix_step.source} {BRCA1_TABIX_REGION} > ALL.chr17.brca1.vcf",
        f"tabix -h {tabix_step.annotation_source} {BRCA1_TABIX_REGION} > ALL.chr17.brca1.annotation.vcf",
    ]


# ---------------------------------------------------------------------------
# 4. compose
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("to_file", [False, True], ids=["stdout", "output-file"])
def test_compose_warns_about_brca1(monkeypatch, tmp_path, data_csv, to_file):
    _stub_interpreter(monkeypatch, ["HLA", "BRCA1"])
    plan_file = tmp_path / "plan.json"
    args = ["compose", "Compare EUR and AFR in HLA and BRCA1", "--json-only"]
    if to_file:
        args += ["--output", str(plan_file)]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 0, result.output or result.exception
    if to_file:
        assert result.stdout == ""
        plan = json.loads(plan_file.read_text())
    else:
        plan = json.loads(result.stdout)  # stdout must be pure, parseable JSON
    assert _tabix_regions(plan) == sorted([HLA_TABIX_REGION, BRCA1_TABIX_REGION])
    _assert_warning(result.stderr, ["17"], data_csv)


def test_compose_writes_plan_for_brca1_alone(monkeypatch, data_csv):
    _stub_interpreter(monkeypatch, ["BRCA1"])

    result = CliRunner().invoke(cli, ["compose", "Compare EUR and AFR in BRCA1", "--json-only"])

    assert result.exit_code == 0, result.output or result.exception
    plan = json.loads(result.stdout)
    assert plan["workflow"]["processes"] == []
    assert _tabix_regions(plan) == [BRCA1_TABIX_REGION]
    _assert_warning(result.stderr, ["17"], data_csv)


def test_compose_covered_request_has_no_warning(monkeypatch, data_csv):
    _stub_interpreter(monkeypatch, ["HLA"])

    result = CliRunner().invoke(cli, ["compose", "Compare EUR and AFR in HLA", "--json-only"])

    assert result.exit_code == 0, result.output or result.exception
    assert _tabix_regions(json.loads(result.stdout)) == [HLA_TABIX_REGION]
    assert "Warning" not in result.stderr, result.stderr


# ---------------------------------------------------------------------------
# 5. plan
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("chromosomes, missing", [
    pytest.param(["6", "22"], ["22"], id="chromosomes-6-22"),
    pytest.param(None, [str(c) for c in range(9, 23)], id="whole-genome"),
])
def test_plan_warns_about_missing_chromosomes(data_csv, chromosomes, missing):
    intent = _intent(chromosomes=chromosomes)

    result = CliRunner().invoke(cli, ["plan", intent.model_dump_json(), "--env", "local"])

    assert result.exit_code == 0, result.output or result.exception
    plan = json.loads(result.stdout)  # stdout must be pure, parseable JSON
    assert plan["parameters_used"]["chromosomes"] == chromosomes
    _assert_warning(result.stderr, missing, data_csv)


# ---------------------------------------------------------------------------
# 6. --format wfcommons
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["plan", "compose"])
@pytest.mark.parametrize("regions", [
    pytest.param(["BRCA1"], id="empty-preview"),
    pytest.param(["HLA", "BRCA1"], id="partial-preview"),
])
def test_wfcommons_plan_counts_the_hyperflow_preview(monkeypatch, data_csv, command, regions):
    intent = _intent(regions=regions)
    if command == "plan":
        args = ["plan", intent.model_dump_json()]
    else:
        _stub_interpreter(monkeypatch, regions)
        args = ["compose", f"Compare EUR and AFR in {' and '.join(regions)}", "--json-only"]

    result = CliRunner().invoke(cli, args + ["--format", "wfcommons", "--env", "local"])

    assert result.exit_code == 0, result.output or result.exception
    plan = json.loads(result.stdout)  # stdout must be pure, parseable JSON
    preview = planner.plan_workflow(intent, compute_environment="local")
    assert (plan["task_count"], plan["file_count"]) == (preview.task_count, preview.file_count)
    assert plan["output_format"] == "wfcommons"
    assert len(plan["workflow"]["workflow"]["tasks"]) == preview.task_count
    _assert_warning(result.stderr, ["17"], data_csv)


# ---------------------------------------------------------------------------
# 7. Chromosomes other than 1 to 22
# ---------------------------------------------------------------------------

def _egfr_on_chr7_intent() -> ResearchIntent:
    """An EUR and AFR comparison over EGFR, a region the table lacks, on chromosome "chr7"."""
    return ResearchIntent(
        analysis_type="population_comparison",
        populations=["EUR", "AFR"],
        regions=[GenomicRegion(name="EGFR", chromosome="chr7", start=55086714, end=55324313)],
    )


def _rejected_chromosomes(message: str) -> list[str]:
    """The chromosomes the error ``message`` names, in its order."""
    assert "only chromosomes 1 to 22 can be planned" in message, message
    return re.findall(r"'([^']*)'", message)


def _assert_error(result, unsupported: list[str]) -> None:
    """The command stopped with one ``Error:`` line naming ``unsupported``, without a traceback or a plan on stdout."""
    assert result.exit_code != 0, result.output
    assert isinstance(result.exception, SystemExit), result.exception  # stopped, not an uncaught exception
    assert result.stdout == ""
    errors = [line for line in result.stderr.splitlines() if line.startswith("Error: ")]
    assert len(errors) == 1, result.stderr
    assert _rejected_chromosomes(errors[0]) == unsupported
    for text in ("Traceback", "Warning:"):
        assert text not in result.stderr, result.stderr


@pytest.mark.parametrize("intent, unsupported", [
    pytest.param(_intent(chromosomes=["chr6"]), ["chr6"], id="chr6"),
    pytest.param(_intent(chromosomes=["99"]), ["99"], id="99"),
    pytest.param(_intent(chromosomes=["X"]), ["X"], id="X"),
    pytest.param(_intent(chromosomes=["Y"]), ["Y"], id="Y"),
    pytest.param(_intent(chromosomes=["6", "X"]), ["X"], id="6-and-X"),
    pytest.param(_egfr_on_chr7_intent(), ["chr7"], id="region-on-chr7"),
])
def test_plan_workflow_rejects_chromosomes_outside_1_to_22(data_csv, intent, unsupported):
    with pytest.raises(planner.UnsupportedChromosomeError) as error:
        planner.plan_workflow(intent, compute_environment="local")

    assert _rejected_chromosomes(str(error.value)) == unsupported


def test_plan_stops_on_chromosomes_outside_1_to_22(data_csv):
    intent = _intent(chromosomes=["6", "X", "chr6"])

    result = CliRunner().invoke(cli, ["plan", intent.model_dump_json(), "--env", "local"])

    _assert_error(result, ["X", "chr6"])


@pytest.mark.parametrize("to_file", [False, True], ids=["stdout", "output-file"])
def test_compose_stops_on_region_on_chr7(monkeypatch, tmp_path, data_csv, to_file):
    def interpret(question, config=None):
        return _egfr_on_chr7_intent()

    monkeypatch.setattr(llm_interpreter, "interpret_research_question", interpret)
    plan_file = tmp_path / "plan.json"
    args = ["compose", "Compare EUR and AFR in EGFR", "--json-only"]
    if to_file:
        args += ["--output", str(plan_file)]

    result = CliRunner().invoke(cli, args)

    _assert_error(result, ["chr7"])
    assert not plan_file.exists()
