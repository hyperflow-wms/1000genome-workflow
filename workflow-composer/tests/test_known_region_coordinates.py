"""
Tests for planning from the region table's coordinates on the ``compose``
path, and for comparing regions in the integration harness.

``compose`` asks a model to copy each named gene's coordinates from the
region table. A model that answers from memory gives GRCh38 coordinates,
while the workflow reads GRCh37 data, so the composer and the harness replace
the coordinates of every region named in ``KNOWN_REGIONS``.

1. ``resolve_known_regions`` gives a region named in ``KNOWN_REGIONS`` the
   table's entry, matching the name case-insensitively, and returns any
   other region, and ``None``, unchanged.
2. ``compose --json-only`` plans from the table's coordinates, names on
   stderr each region whose coordinates it changed or could not check, and
   keeps stdout pure JSON.
3. ``validate_intent`` compares region names, chromosomes and, for regions
   named in the table, coordinates against the ``brca-breast-cancer`` case.
   An expected region may be a bare name, may give its chromosome as an
   int, or may give no chromosome, which is then not compared.
4. The harness's LLM path returns the table's coordinates; its mock path
   returns the mock intent as written.

No network and no LLM call: ``interpret_research_question`` is replaced by
a stub.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

REPO_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
sys.path.insert(0, str(REPO_ROOT / "tests" / "integration" / "lib"))

import test_framework  # noqa: E402  (path-inserted import)

from workflow_composer.cli import cli  # noqa: E402
from workflow_composer.core import data_resolver, planner  # noqa: E402
from workflow_composer.core.data_resolver import KNOWN_REGIONS  # noqa: E402
from workflow_composer.core.models import GenomicRegion, ResearchIntent  # noqa: E402
from workflow_composer.interpretation import llm_interpreter  # noqa: E402

CASES_YAML = REPO_ROOT / "tests" / "integration" / "cases.yaml"

# BRCA1 at its GRCh38 position, as a model answering from memory gives it.
GRCH38_BRCA1 = {
    "name": "BRCA1",
    "chromosome": "17",
    "start": 43044295,
    "end": 43125483,
    "context": "breast cancer",
}
# A gene the region table does not name.
LCT = {
    "name": "LCT",
    "chromosome": "2",
    "start": 136545415,
    "end": 136594750,
    "context": "lactase persistence",
}
TABLE_BRCA1 = KNOWN_REGIONS["BRCA1"].model_dump()
TABLE_BRCA2 = KNOWN_REGIONS["BRCA2"].model_dump()


def _stub_interpreter(monkeypatch, regions: list[dict]) -> None:
    """Make ``interpret_research_question`` return an intent with ``regions``."""
    def interpret(question, config=None):
        return ResearchIntent(
            analysis_type="population_comparison",
            populations=["EUR", "AFR"],
            regions=[GenomicRegion(**r) for r in regions],
        )

    monkeypatch.setattr(llm_interpreter, "interpret_research_question", interpret)


# ---------------------------------------------------------------------------
# 1. resolve_known_regions
# ---------------------------------------------------------------------------

def test_known_name_takes_table_coordinates():
    resolved = data_resolver.resolve_known_regions([GenomicRegion(**GRCH38_BRCA1)])
    assert resolved == [KNOWN_REGIONS["BRCA1"]]
    # A copy: changing it leaves the table as it is.
    assert resolved[0] is not KNOWN_REGIONS["BRCA1"]


def test_known_name_is_matched_case_insensitively():
    region = GenomicRegion(**{**GRCH38_BRCA1, "name": "brca1"})
    assert data_resolver.resolve_known_regions([region]) == [KNOWN_REGIONS["BRCA1"]]


def test_unknown_region_and_none_are_unchanged():
    lct = GenomicRegion(**LCT)
    assert data_resolver.resolve_known_regions([lct]) == [lct]
    assert data_resolver.resolve_known_regions([]) == []
    assert data_resolver.resolve_known_regions(None) is None


# ---------------------------------------------------------------------------
# 2. compose plans from the table's coordinates
# ---------------------------------------------------------------------------

def test_compose_plans_from_table_coordinates(monkeypatch, tmp_path):
    _stub_interpreter(monkeypatch, [GRCH38_BRCA1, TABLE_BRCA2, LCT])
    # Plan against a data.csv that lists the chromosomes of BRCA1, BRCA2 and LCT.
    data_csv = tmp_path / "data.csv"
    data_csv.write_text("".join(
        f"ALL.chr{c}.250000.vcf,250000,"
        f"ALL.chr{c}.phase3_shapeit2_mvncall_integrated_v5.20130502.sites.annotation.vcf\n"
        for c in ("2", "13", "17")
    ))
    monkeypatch.setattr(planner, "DEFAULT_DATA_CSV", data_csv)

    result = CliRunner().invoke(cli, [
        "compose", "Compare EUR and AFR in BRCA1, BRCA2 and LCT", "--json-only",
    ])
    assert result.exit_code == 0, result.output or result.exception

    plan = json.loads(result.stdout)  # stdout must be pure, parseable JSON
    regions = {r["name"]: r for r in plan["parameters_used"]["regions"]}
    assert regions == {"BRCA1": TABLE_BRCA1, "BRCA2": TABLE_BRCA2, "LCT": LCT}
    extracted = {step["region"] for step in plan["data_preparation"]["steps"]}
    assert "17:41196312-41277500" in extracted
    assert "17:43044295-43125483" not in extracted
    assert "2:136545415-136594750" in extracted

    lines = result.stderr.splitlines()
    brca1_lines = [line for line in lines if "BRCA1" in line]
    assert len(brca1_lines) == 1, result.stderr
    assert "17:41196312-41277500" in brca1_lines[0]
    assert "17:43044295-43125483" in brca1_lines[0]
    lct_lines = [line for line in lines if "LCT" in line]
    assert len(lct_lines) == 1, result.stderr
    assert "2:136545415-136594750" in lct_lines[0]
    # BRCA2 came with the table's coordinates: nothing to report.
    assert not [line for line in lines if "BRCA2" in line], result.stderr


# ---------------------------------------------------------------------------
# 3. validate_intent compares regions
# ---------------------------------------------------------------------------

BRCA_EXPECTED_INTENT = test_framework.load_test_cases(CASES_YAML)["brca-breast-cancer"].expected_intent


def _actual_intent(regions: list[dict] | None) -> dict:
    """An intent that matches the case's expected intent except in ``regions``."""
    return {
        "analysis_type": BRCA_EXPECTED_INTENT["analysis_type"],
        "populations": BRCA_EXPECTED_INTENT["populations"],
        "chromosomes": None,
        "regions": regions,
        "focus": BRCA_EXPECTED_INTENT["focus"],
    }


def test_validate_accepts_table_regions():
    actual = _actual_intent([TABLE_BRCA1, TABLE_BRCA2])
    assert test_framework.validate_intent(actual, BRCA_EXPECTED_INTENT) == (True, [])


@pytest.mark.parametrize("regions, named", [
    pytest.param([GRCH38_BRCA1, TABLE_BRCA2], ["BRCA1", "17:43044295-43125483"], id="grch38-brca1"),
    pytest.param([TABLE_BRCA1], ["BRCA2"], id="missing-brca2"),
    pytest.param([TABLE_BRCA1, TABLE_BRCA2, LCT], ["LCT"], id="extra-region"),
    pytest.param(
        [TABLE_BRCA1, {**TABLE_BRCA2, "chromosome": "14"}],
        ["BRCA2", "chromosome", "14"],
        id="brca2-wrong-chromosome",
    ),
])
def test_validate_rejects_region_difference(regions, named):
    is_valid, differences = test_framework.validate_intent(
        _actual_intent(regions), BRCA_EXPECTED_INTENT
    )
    assert not is_valid
    assert any(all(word in d for word in named) for d in differences), differences


@pytest.mark.parametrize("regions", [None, [], [GRCH38_BRCA1, LCT]])
def test_expected_intent_without_regions_accepts_any_regions(regions):
    expected = {k: v for k, v in BRCA_EXPECTED_INTENT.items() if k != "regions"}
    actual = _actual_intent(regions)
    assert test_framework.validate_intent(actual, expected) == (True, [])


# Bare region names, the form a mock intent may use for a region in the table.
BARE_NAMES_EXPECTED_INTENT = {**BRCA_EXPECTED_INTENT, "regions": ["BRCA1", "BRCA2"]}


def test_validate_accepts_table_regions_for_bare_names():
    actual = _actual_intent([TABLE_BRCA1, TABLE_BRCA2])
    assert test_framework.validate_intent(actual, BARE_NAMES_EXPECTED_INTENT) == (True, [])


def test_validate_names_region_missing_from_bare_names():
    is_valid, differences = test_framework.validate_intent(
        _actual_intent([TABLE_BRCA1]), BARE_NAMES_EXPECTED_INTENT
    )
    assert not is_valid
    assert any("BRCA2" in d for d in differences), differences


# An unquoted YAML ``chromosome: 17`` loads as an int.
INT_CHROMOSOME_EXPECTED_INTENT = {
    **BRCA_EXPECTED_INTENT, "regions": [{"name": "BRCA1", "chromosome": 17}],
}


def test_validate_accepts_table_region_for_int_chromosome():
    actual = _actual_intent([TABLE_BRCA1])
    assert test_framework.validate_intent(actual, INT_CHROMOSOME_EXPECTED_INTENT) == (True, [])


def test_validate_rejects_wrong_chromosome_for_int_chromosome():
    is_valid, differences = test_framework.validate_intent(
        _actual_intent([{**TABLE_BRCA1, "chromosome": "14"}]), INT_CHROMOSOME_EXPECTED_INTENT
    )
    assert not is_valid
    assert any(
        all(word in d for word in ["BRCA1", "chromosome", "14"]) for d in differences
    ), differences


def test_expected_region_without_chromosome_accepts_table_region():
    expected = {**BRCA_EXPECTED_INTENT, "regions": [{"name": "BRCA1"}]}
    actual = _actual_intent([TABLE_BRCA1])
    assert test_framework.validate_intent(actual, expected) == (True, [])


# ---------------------------------------------------------------------------
# 4. The harness's INTERPRET phase
# ---------------------------------------------------------------------------

def test_harness_llm_path_returns_table_coordinates(monkeypatch):
    _stub_interpreter(monkeypatch, [GRCH38_BRCA1, LCT])

    intent = test_framework.interpret_prompt(
        "Compare EUR and AFR in BRCA1 and LCT", use_mock=False, mock_intent=None
    )

    assert intent["regions"] == [TABLE_BRCA1, LCT]


def test_harness_mock_path_keeps_mock_coordinates():
    mock_intent = {
        "analysis_type": "population_comparison",
        "populations": ["EUR", "AFR"],
        "regions": [GRCH38_BRCA1],
    }

    intent = test_framework.interpret_prompt(None, use_mock=True, mock_intent=mock_intent)

    assert intent["regions"] == [GRCH38_BRCA1]
