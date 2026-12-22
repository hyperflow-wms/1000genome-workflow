"""
Tests for the route from a plan to the workflow that runs.

The plan's data preparation commands write each requested region or
chromosome as a VCF file and an annotation file. ``extract-data.sh`` runs
those commands with ``eval`` and lists the files in ``data.csv``, and
``g1kwf generate`` (or the MCP ``generate_workflow`` tool) builds the
workflow from ``data.csv``.

1. A region's name goes into its file names reduced to letters, digits,
   ``_`` and ``-``; the region table's regions keep their file names.
2. ``extract-data.sh`` pairs each VCF file with its own annotation file, for
   two regions on chromosome 17 and for chromosomes 1 and 10, whose names
   share a prefix. Stand-in ``tabix`` and ``curl`` on ``PATH`` write small
   synthetic files, so no network is used.
3. A workflow takes one ``data.csv`` row per chromosome: ``generate_workflow``,
   ``g1kwf generate`` and the MCP ``generate_workflow`` tool stop on two rows
   for chromosome 17, and build the workflow from one row per chromosome.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from collections import Counter
from pathlib import Path

import pytest
from click.testing import CliRunner

import workflow_composer
from workflow_composer.cli import cli
from workflow_composer.core import planner
from workflow_composer.core.data_resolver import KNOWN_REGIONS, create_data_preparation_plan
from workflow_composer.core.generator import BUNDLED_POPULATIONS_DIR, generate_workflow
from workflow_composer.core.models import DataPrepAction, GenomicRegion, ResearchIntent

EXTRACT_DATA = Path(workflow_composer.__file__).parent / "scripts" / "extract-data.sh"

# Stand-in for ``tabix -h URL CHROM:START-END``: one record at START, which
# carries the rs ID rs<START> when URL is an annotation file.
TABIX = """#!/bin/sh
start=${3#*:}; start=${start%-*}
id=.; case $2 in *annotation*) id=rs$start ;; esac
printf '#CHROM\\tPOS\\tID\\tREF\\tALT\\n%s\\t%s\\t%s\\tA\\tG\\n' "${3%%:*}" "$start" "$id"
"""

# Stand-in for ``curl -sL URL``: a gzipped record for the chromosome in URL's
# file name, which carries the rs ID rs<chromosome> when URL is an annotation
# file.
CURL = """#!/bin/sh
chrom=$(echo "$2" | sed 's/.*ALL\\.chr\\([0-9XY]*\\)\\..*/\\1/')
id=.; case $2 in *annotation*) id=rs$chrom ;; esac
printf '#CHROM\\tPOS\\tID\\tREF\\tALT\\n%s\\t100\\t%s\\tA\\tG\\n' "$chrom" "$id" | gzip -c
"""

TWO_ROWS_FOR_17 = [
    ("ALL.chr17.brca1.vcf", 3, "ALL.chr17.brca1.annotation.vcf"),
    ("ALL.chr17.tp53.vcf", 3, "ALL.chr17.tp53.annotation.vcf"),
]
ONE_ROW_PER_CHROMOSOME = [
    ("ALL.chr6.hla.vcf", 3, "ALL.chr6.hla.annotation.vcf"),
    ("ALL.chr17.brca1.vcf", 3, "ALL.chr17.brca1.annotation.vcf"),
]


def _intent(regions: list[GenomicRegion] | None = None,
            chromosomes: list[str] | None = None) -> ResearchIntent:
    return ResearchIntent(
        analysis_type="population_comparison",
        populations=["EUR", "AFR"],
        regions=regions,
        chromosomes=chromosomes,
    )


def _write_data_csv(path: Path, rows: list[tuple[str, int, str]]) -> Path:
    path.write_text("".join(f"{vcf},{count},{annotation}\n" for vcf, count, annotation in rows))
    return path


# ---------------------------------------------------------------------------
# 1. Region names in file names and commands
# ---------------------------------------------------------------------------

def _region_step(region: GenomicRegion):
    """The tabix step that the data preparation plan gives ``region``."""
    plan = create_data_preparation_plan(_intent(regions=[region]), "local")
    [step] = [s for s in plan.steps if s.action == DataPrepAction.EXTRACT_REGION]
    return step


@pytest.mark.parametrize("name, tag", [
    pytest.param("a.vcf; touch INJECTED; echo x", "a_vcf_touch_injected_echo_x", id="shell-command"),
    pytest.param("NOS2 promoter", "nos2_promoter", id="space"),
    pytest.param("_HLA-DRB1*15:01_", "hla-drb1_15_01", id="underscores-at-ends"),
    pytest.param("(*)", "region", id="nothing-left"),
])
def test_region_name_is_reduced_in_file_names_and_commands(name, tag):
    step = _region_step(GenomicRegion(name=name, chromosome="17", start=1000, end=2000))

    vcf, annotation = f"ALL.chr17.{tag}.vcf", f"ALL.chr17.{tag}.annotation.vcf"
    assert (step.output_file, step.output_annotation) == (vcf, annotation)
    assert step.commands == [
        f"tabix -h {step.source} 17:1000-2000 > {vcf}",
        f"tabix -h {step.annotation_source} 17:1000-2000 > {annotation}",
    ]


@pytest.mark.parametrize("name", sorted(KNOWN_REGIONS))
def test_table_regions_keep_their_file_names(name):
    region = KNOWN_REGIONS[name]

    step = _region_step(region)

    prefix = f"ALL.chr{region.chromosome}.{name.lower()}"
    assert (step.output_file, step.output_annotation) == (f"{prefix}.vcf", f"{prefix}.annotation.vcf")


# ---------------------------------------------------------------------------
# 2. extract-data.sh pairs each VCF file with its own annotation file
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("intent, rs_ids", [
    pytest.param(
        _intent(regions=[KNOWN_REGIONS["BRCA1"], KNOWN_REGIONS["TP53"]]),
        {"ALL.chr17.brca1.vcf": "rs41196312", "ALL.chr17.tp53.vcf": "rs7571720"},
        id="two-regions-on-17",
    ),
    pytest.param(
        _intent(chromosomes=["1", "10"]),
        {"ALL.chr1.vcf": "rs1", "ALL.chr10.vcf": "rs10"},
        id="chromosomes-1-10",
    ),
])
def test_extract_data_pairs_each_vcf_with_its_annotation(tmp_path, intent, rs_ids):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("tabix", TABIX), ("curl", CURL)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(planner.plan_workflow(intent, compute_environment="local").model_dump_json())
    work = tmp_path / "work"

    # In en_US.UTF-8, ALL.chr10.annotation.vcf sorts before ALL.chr1.annotation.vcf.
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "LC_ALL": "en_US.UTF-8"}
    result = subprocess.run(
        ["bash", str(EXTRACT_DATA), "--plan", str(plan_file), "--output-dir", str(work)],
        env=env, capture_output=True, text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    rows = sorted(line.split(",") for line in (work / "data.csv").read_text().splitlines())
    assert rows == sorted([vcf, "1", vcf.removesuffix(".vcf") + ".annotation.vcf"] for vcf in rs_ids)
    # Each VCF record took the rs ID from its own annotation file.
    for vcf, rs_id in rs_ids.items():
        record = (work / vcf).read_text().splitlines()[-1].split("\t")
        assert record[2] == rs_id, (vcf, record)


# ---------------------------------------------------------------------------
# 3. One data.csv row per chromosome
# ---------------------------------------------------------------------------

def _generate(tmp_path: Path, rows: list[tuple[str, int, str]]) -> dict:
    return generate_workflow(
        data_csv=_write_data_csv(tmp_path / "data.csv", rows),
        populations_dir=BUNDLED_POPULATIONS_DIR,
        ind_jobs=2,
        population_filter=["EUR", "AFR"],
    )


def test_generate_stops_on_two_rows_for_one_chromosome(tmp_path):
    with pytest.raises(ValueError, match=r"chromosome 17\b") as error:
        _generate(tmp_path, TWO_ROWS_FOR_17)

    for vcf, _, _ in TWO_ROWS_FOR_17:
        assert vcf in str(error.value)


def test_generate_takes_one_row_per_chromosome(tmp_path):
    workflow = _generate(tmp_path, ONE_ROW_PER_CHROMOSOME)

    chromosomes = {
        p["config"]["executor"]["args"][1]
        for p in workflow["processes"] if p["name"] == "individuals"
    }
    assert chromosomes == {"6", "17"}
    producers = Counter(out for p in workflow["processes"] for out in p["outs"])
    assert set(producers.values()) == {1}


def test_generate_command_stops_on_two_rows_for_one_chromosome(tmp_path):
    data_csv = _write_data_csv(tmp_path / "data.csv", TWO_ROWS_FOR_17)

    result = CliRunner().invoke(cli, ["generate", "--data-csv", str(data_csv), "--populations", "EUR,AFR"])

    assert result.exit_code == 1, result.output or result.exception
    assert "Error:" in result.stderr and "chromosome 17" in result.stderr, result.stderr


def _call_mcp_generate_workflow(rows: list[tuple[str, int, str]]) -> str:
    """The text the MCP ``generate_workflow`` tool returns for ``rows``."""
    pytest.importorskip("mcp")
    from workflow_composer import mcp_server

    content = asyncio.run(mcp_server.call_tool("generate_workflow", {
        "chromosome_data": [
            {"vcf_file": vcf, "row_count": count, "annotation_file": annotation}
            for vcf, count, annotation in rows
        ],
        "populations": ["EUR", "AFR"],
    }))
    return content[0].text


def test_mcp_generate_workflow_stops_on_two_rows_for_one_chromosome():
    text = _call_mcp_generate_workflow(TWO_ROWS_FOR_17)

    assert text.startswith("Error: ") and "chromosome 17" in text, text


def test_mcp_generate_workflow_takes_one_row_per_chromosome():
    text = _call_mcp_generate_workflow(ONE_ROW_PER_CHROMOSOME)

    assert text.startswith("## Generated Workflow"), text
