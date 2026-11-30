"""
Tests for the gene coordinates in ``KNOWN_REGIONS`` and the copies of them
kept elsewhere in the repository.

The workflow reads 1000 Genomes release 20130502, which is aligned to
GRCh37, so a region the composer resolves must carry GRCh37 coordinates.

1. The BRCA1, BRCA2, APOE, HBB, CFTR and TP53 entries equal NCBI Gene's
   GRCh37 annotation.
2. Every copy agrees with ``KNOWN_REGIONS``: the region table of the
   ``genomic-regions.md`` skill, the region list in the prompt of
   ``evaluation/scripts/generate_queries.sh``, the ground-truth regions of
   the intent-extraction dataset (the five tier files and ``queries.yaml``),
   and the ``mock_intent`` regions of the integration test cases. A missing
   file, or a file in which no region is found, fails the test.

No network access: the reference values are kept in this file.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from workflow_composer.core.data_resolver import KNOWN_REGIONS

COMPOSER_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = COMPOSER_ROOT.parent
SKILL_TABLE = COMPOSER_ROOT / "src" / "workflow_composer" / "skills" / "genomic-regions.md"
DATASET_DIR = REPO_ROOT / "evaluation" / "datasets" / "intent-extraction"
DATASET_FILES = [
    "tier_t1.yaml",
    "tier_t2.yaml",
    "tier_t3.yaml",
    "tier_t4.yaml",
    "tier_t5.yaml",
    "queries.yaml",
]
CASES_YAML = REPO_ROOT / "tests" / "integration" / "cases.yaml"
GENERATE_QUERIES_SH = REPO_ROOT / "evaluation" / "scripts" / "generate_queries.sh"

# NCBI Gene, annotation release 105 on GRCh37.p13 (assembly
# GCF_000001405.25), from the ``locationhist`` field of
# https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=gene&id=672,675,348,3043,1080,7157&retmode=json
# fetched 2026-11-30. esummary positions are 0-based; the values below add 1,
# so they are 1-based and inclusive, lowest to highest, like KNOWN_REGIONS.
GRCH37_REFERENCE = {
    # gene: (NCBI Gene ID, chromosome, start, end)
    "BRCA1": (672, "17", 41196312, 41277500),
    "BRCA2": (675, "13", 32889617, 32973809),
    "APOE": (348, "19", 45409039, 45412650),
    "HBB": (3043, "11", 5246696, 5248301),
    "CFTR": (1080, "7", 117120017, 117308719),
    "TP53": (7157, "17", 7571720, 7590868),
}


def _known_coordinates() -> dict[str, tuple[str, int, int]]:
    return {
        name: (region.chromosome, region.start, region.end)
        for name, region in KNOWN_REGIONS.items()
    }


def _mismatched_regions(regions: list[dict]) -> list[dict]:
    """Regions whose chromosome, start or end differ from ``KNOWN_REGIONS``.

    Fails when ``regions`` holds no region named in ``KNOWN_REGIONS``.
    """
    known = _known_coordinates()
    checked = [r for r in regions if r["name"] in known]
    assert checked, "no region named in KNOWN_REGIONS was found"
    return [
        r for r in checked
        if (r["chromosome"], r["start"], r["end"]) != known[r["name"]]
    ]


# ---------------------------------------------------------------------------
# 1. GRCh37 reference
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("gene", list(GRCH37_REFERENCE))
def test_known_region_has_grch37_coordinates(gene):
    _gene_id, chromosome, start, end = GRCH37_REFERENCE[gene]
    region = KNOWN_REGIONS[gene]
    assert (region.chromosome, region.start, region.end) == (chromosome, start, end)


# ---------------------------------------------------------------------------
# 2. Copies agree with KNOWN_REGIONS
# ---------------------------------------------------------------------------

def test_skill_table_matches_known_regions():
    rows = {}
    for line in SKILL_TABLE.read_text().splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        # | Name | Chromosome | Start | End | Size | Context |
        if len(cells) == 6 and cells[2].isdigit() and cells[3].isdigit():
            rows[cells[0]] = (cells[1], int(cells[2]), int(cells[3]))
    assert rows, f"no region rows found in {SKILL_TABLE}"

    known = _known_coordinates()
    assert {name: rows.get(name) for name in known} == known


def test_generator_region_list_matches_known_regions():
    entries = {}
    in_list = False
    for line in GENERATE_QUERIES_SH.read_text().splitlines():
        if line.startswith("### "):
            in_list = line.startswith("### Named Genomic Regions")
            continue
        # - NAME: chrC:START-END (context)
        match = re.match(r"- (\w+): chr(\w+):(\d+)-(\d+) \(", line)
        if in_list and match:
            name, chromosome, start, end = match.groups()
            entries[name] = (chromosome, int(start), int(end))
    assert entries, f"no named regions found in {GENERATE_QUERIES_SH}"

    assert entries == _known_coordinates()


@pytest.mark.parametrize("filename", DATASET_FILES)
def test_dataset_regions_match_known_regions(filename):
    data = yaml.safe_load((DATASET_DIR / filename).read_text())
    # Tier files are a list of queries; queries.yaml wraps the list.
    queries = data["queries"] if isinstance(data, dict) else data
    regions = [
        region
        for query in queries
        for region in query["ground_truth"].get("regions") or []
    ]
    assert _mismatched_regions(regions) == []


def test_case_mock_intent_regions_match_known_regions():
    data = yaml.safe_load(CASES_YAML.read_text())
    regions = [
        region
        for case in data["test_cases"]
        for region in (case.get("mock_intent") or {}).get("regions") or []
    ]
    assert _mismatched_regions(regions) == []
