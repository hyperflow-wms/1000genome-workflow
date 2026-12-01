#!/usr/bin/env python3
"""
E2E Test Framework Library

Provides Python functions for test phases, called from run-research-tests.sh.
This keeps complex logic in Python while shell handles orchestration.

See RFC-002 for architecture details.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

# Add workflow-composer to path
REPO_ROOT = Path(__file__).parent.parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "workflow-composer" / "src"))

try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False


class StopPoint(Enum):
    """Where to stop test execution."""
    AFTER_INTERPRET = "interpret"
    AFTER_PLAN = "plan"
    AFTER_EXTRACT = "extract"
    AFTER_GENERATE = "generate"
    NEVER = "never"


@dataclass
class TestCase:
    """Parsed test case from YAML."""
    id: str
    name: str
    description: str | None = None
    prompt: str | None = None
    expected_intent: dict | None = None
    mock_intent: dict | None = None
    skip_interpret: bool = False
    skip_extract: bool = False
    data_csv: str | None = None
    expected_outputs: list[str] = field(default_factory=list)
    parallelism: str = "small"

    @classmethod
    def from_dict(cls, data: dict, defaults: dict) -> "TestCase":
        """Create TestCase from YAML dict with defaults applied."""
        return cls(
            id=data["id"],
            name=data["name"],
            description=data.get("description"),
            prompt=data.get("prompt"),
            expected_intent=data.get("expected_intent"),
            mock_intent=data.get("mock_intent"),
            skip_interpret=data.get("skip_interpret", False),
            skip_extract=data.get("skip_extract", False),
            data_csv=data.get("data_csv"),
            expected_outputs=data.get("expected_outputs", []),
            parallelism=data.get("parallelism", defaults.get("parallelism", "small"))
        )


def expand_env_vars(value: Any, env: dict[str, str]) -> Any:
    """Recursively expand environment variables in strings."""
    if isinstance(value, str):
        for var, val in env.items():
            value = value.replace(f"${{{var}}}", val)
        return value
    elif isinstance(value, dict):
        return {k: expand_env_vars(v, env) for k, v in value.items()}
    elif isinstance(value, list):
        return [expand_env_vars(v, env) for v in value]
    return value


def load_test_cases(yaml_path: Path) -> dict[str, TestCase]:
    """Load test cases from YAML file."""
    if not HAS_YAML:
        raise ImportError("PyYAML not installed. Run: pip install pyyaml")

    with open(yaml_path) as f:
        data = yaml.safe_load(f)

    defaults = data.get("defaults", {})

    env = {
        "REPO_ROOT": str(REPO_ROOT),
        "SCRIPT_DIR": str(yaml_path.parent),
    }

    cases = {}
    for tc_data in data.get("test_cases", []):
        tc_data = expand_env_vars(tc_data, env)
        tc = TestCase.from_dict(tc_data, defaults)
        cases[tc.id] = tc

    return cases


def load_thresholds(yaml_path: Path) -> tuple[float, float]:
    """Load volume thresholds from YAML."""
    if not HAS_YAML:
        raise ImportError("PyYAML not installed. Run: pip install pyyaml")

    with open(yaml_path) as f:
        data = yaml.safe_load(f)

    thresholds = data.get("volume_thresholds", {})
    return (
        thresholds.get("stop_before_extract_mb", 500),
        thresholds.get("stop_before_execute_mb", 50)
    )


def recommend_harness_parallelism(
    intent_dict: dict,
    vcpus: int | None = None,
    parallelism: str | None = None,
    compute_environment: str = "aws",
):
    """Resolve both parallelism dials for an intent dict via the same
    ``recommend_parallelism`` tool the composer uses.

    The harness sizes parallelism through the shared recommendation rather
    than its own vCPU-only formula, which had no
    memory term and disagreed with ``planner.resolve_parallelism`` for the
    same intent.

    V comes from ``planner._estimate_max_variants_per_chromosome`` -- the
    *max* per-chromosome estimate, not this module's own
    ``estimate_total_variants`` (which sums across every region/chromosome
    the intent touches, for the unrelated ``estimated_variants`` display
    field in the ``adaptive-parallelism`` CLI output). Summing would be
    unsafe here: ``recommend_parallelism``'s ``ind_jobs`` is applied
    identically to every chromosome the intent touches, so feeding it a sum
    across chromosomes inflates ``ind_jobs`` past what any single chromosome
    supports -- see
    ``_estimate_max_variants_per_chromosome``'s docstring for a worked
    counterexample. I comes from the same population-file line-count logic
    the planner uses (``planner._estimate_individuals``); the environment
    resolution (named profile plus ``vcpus``/``parallelism`` overrides)
    reuses ``planner._resolve_environment`` directly. That means a call here
    and a call to ``planner.resolve_parallelism`` with the same intent,
    ``vcpus``, ``parallelism``, and ``compute_environment`` compute the
    identical (V, I, ``ComputeEnvironment``) triple -- the composer and this
    harness can no longer compute parallelism differently, including for
    multi-chromosome/multi-region intents (e.g. ``cases.yaml``'s
    ``brca-breast-cancer`` and ``genome-wide-null`` fixtures).

    Args:
        intent_dict: a ``ResearchIntent.model_dump()``-shaped dict.
        vcpus: explicit vCPU override, forwarded to
            ``ComputeEnvironment.resolve``.
        parallelism: memory-budget preset name ("small", "medium", "large"),
            mapped to ``mem_budget_mb`` via
            ``environment.MEMORY_BUDGET_PRESETS`` -- never a task-count
            table.
        compute_environment: named ``ComputeEnvironment`` profile ("local",
            "aws", "gcp").

    Returns:
        A ``core.parallelism.Parallelism`` with both dials, the peak-memory
        estimate, the binding constraint, and the reason string.
    """
    from workflow_composer.core.models import ResearchIntent, GenomicRegion
    from workflow_composer.core.environment import recommend_for_environment
    from workflow_composer.core.planner import (
        _resolve_environment,
        _estimate_individuals,
        _estimate_max_variants_per_chromosome,
        _num_chromosomes,
    )

    regions = None
    if intent_dict.get("regions"):
        regions = [GenomicRegion(**r) for r in intent_dict["regions"]]

    intent = ResearchIntent(
        analysis_type=intent_dict["analysis_type"],
        populations=intent_dict["populations"],
        chromosomes=intent_dict.get("chromosomes"),
        regions=regions,
        focus=intent_dict.get("focus", "all_variants")
    )

    env = _resolve_environment(compute_environment, parallelism, vcpus)
    variants = _estimate_max_variants_per_chromosome(intent)
    individuals_count = _estimate_individuals(intent.populations)
    chromosomes = _num_chromosomes(intent)

    return recommend_for_environment(
        variants=variants,
        individuals=individuals_count,
        env=env,
        chromosomes=chromosomes,
    )


def interpret_prompt(
    prompt: str | None,
    use_mock: bool,
    mock_intent: dict | None,
    model: str | None = None
) -> dict:
    """
    Phase 1: Interpret natural language prompt.

    Args:
        prompt: Natural language research question
        use_mock: If True, use mock_intent instead of calling LLM
        mock_intent: Pre-defined intent for mocking
        model: LLM model to use (if not mocking)

    Returns:
        ResearchIntent as dict. On the LLM path, as in ``compose``, a region
        named in KNOWN_REGIONS is replaced by a copy of the table's entry; a
        mock intent's regions are returned as written, with a bare region
        name looked up in KNOWN_REGIONS.
    """
    from workflow_composer.core.models import ResearchIntent, GenomicRegion
    from workflow_composer.core.data_resolver import KNOWN_REGIONS, resolve_known_regions

    if use_mock or prompt is None:
        if not mock_intent:
            raise ValueError("Mock mode requested but no mock_intent provided")

        regions = None
        if mock_intent.get("regions"):
            regions = []
            for r in mock_intent["regions"]:
                if isinstance(r, dict):
                    regions.append(GenomicRegion(**r))
                elif isinstance(r, str):
                    regions.append(KNOWN_REGIONS[r.upper()])
                else:
                    regions.append(r)

        intent = ResearchIntent(
            analysis_type=mock_intent["analysis_type"],
            populations=mock_intent["populations"],
            chromosomes=mock_intent.get("chromosomes"),
            regions=regions,
            focus=mock_intent.get("focus", "all_variants")
        )
        return intent.model_dump()

    try:
        from workflow_composer.interpretation.llm_interpreter import (
            interpret_research_question,
            LLMConfig
        )
    except ImportError as e:
        raise ImportError(
            f"LLM dependencies not installed: {e}\n"
            "Install with: pip install workflow-composer[llm]\n"
            "Or use --mock-llm to bypass LLM interpretation."
        )

    config = LLMConfig()
    if model:
        config.model = model

    intent = interpret_research_question(prompt, config)
    intent.regions = resolve_known_regions(intent.regions)
    return intent.model_dump()


def create_plan(intent_dict: dict, compute_env: str = "local") -> dict:
    """
    Phase 2: Create advisory workflow plan.

    Returns plan as dict for JSON serialization.
    """
    from workflow_composer.core.models import ResearchIntent, GenomicRegion, OutputFormat
    from workflow_composer.core.planner import create_advisory_plan

    regions = None
    if intent_dict.get("regions"):
        regions = [GenomicRegion(**r) for r in intent_dict["regions"]]

    intent = ResearchIntent(
        analysis_type=intent_dict["analysis_type"],
        populations=intent_dict["populations"],
        chromosomes=intent_dict.get("chromosomes"),
        regions=regions,
        focus=intent_dict.get("focus", "all_variants")
    )

    plan = create_advisory_plan(
        intent=intent,
        output_format=OutputFormat.HYPERFLOW,
        compute_environment=compute_env
    )
    return plan.model_dump()


def estimate_total_variants(intent_dict: dict) -> int:
    """Estimate the total variant count across every region/chromosome an
    intent touches, summed.

    This is a display figure only -- the ``estimated_variants`` field in the
    ``adaptive-parallelism`` CLI output and the analogous "estimate" command
    -- and must never be fed to ``recommend_parallelism`` as V.
    ``recommend_harness_parallelism`` uses
    ``planner._estimate_max_variants_per_chromosome`` (the *max* per
    chromosome) for that; see its docstring for why summing across
    chromosomes is unsafe there.
    """
    from workflow_composer.core.models import GenomicRegion
    from workflow_composer.core.data_resolver import estimate_variant_count, CHROMOSOME_VARIANT_COUNT

    total = 0

    if intent_dict.get("regions"):
        for r in intent_dict["regions"]:
            region = GenomicRegion(**r)
            total += estimate_variant_count(region=region)
    elif intent_dict.get("chromosomes"):
        for chrom in intent_dict["chromosomes"]:
            total += estimate_variant_count(chromosome=chrom)
    else:
        # All autosomes
        for chrom in [str(i) for i in range(1, 23)]:
            total += CHROMOSOME_VARIANT_COUNT.get(chrom, 3_000_000)

    return total


def generate_estimated_workflow(
    intent_dict: dict,
    parallelism: str | None = None,
    ind_jobs: int | None = None,
    vcpus: int | None = None
) -> dict:
    """
    Generate workflow with estimated variant counts (part of Phase 2: PLAN).

    Parallelism precedence:
    1. ind_jobs (explicit)
    2. vcpus (recommend_parallelism)
    3. parallelism preset (mem_budget_mb via MEMORY_BUDGET_PRESETS, same tool)
    4. default "small" preset
    """
    from workflow_composer.core.models import ResearchIntent, GenomicRegion
    from workflow_composer.core.generator import HyperFlowGenerator, ChromosomeData
    from workflow_composer.core.data_resolver import estimate_variant_count

    regions = None
    if intent_dict.get("regions"):
        regions = [GenomicRegion(**r) for r in intent_dict["regions"]]

    intent = ResearchIntent(
        analysis_type=intent_dict["analysis_type"],
        populations=intent_dict["populations"],
        chromosomes=intent_dict.get("chromosomes"),
        regions=regions,
        focus=intent_dict.get("focus", "all_variants")
    )

    generator = HyperFlowGenerator()
    chromosomes = []

    if intent.regions:
        for region in intent.regions:
            estimated = estimate_variant_count(region=region)
            chromosomes.append(ChromosomeData(
                vcf_file=f"ALL.chr{region.chromosome}.{region.name.lower()}.vcf",
                row_count=estimated,
                annotation_file=f"ALL.chr{region.chromosome}.{region.name.lower()}.annotation.vcf",
                chromosome=region.chromosome
            ))
    elif intent.chromosomes:
        for chrom in intent.chromosomes:
            estimated = estimate_variant_count(chromosome=chrom)
            chromosomes.append(ChromosomeData(
                vcf_file=f"ALL.chr{chrom}.vcf",
                row_count=estimated,
                annotation_file=f"ALL.chr{chrom}.annotation.vcf",
                chromosome=chrom
            ))
    else:
        for chrom in [str(i) for i in range(1, 23)]:
            estimated = estimate_variant_count(chromosome=chrom)
            chromosomes.append(ChromosomeData(
                vcf_file=f"ALL.chr{chrom}.vcf",
                row_count=estimated,
                annotation_file=f"ALL.chr{chrom}.annotation.vcf",
                chromosome=chrom
            ))

    # Determine ind_jobs with precedence
    if ind_jobs is not None:
        final_ind_jobs = ind_jobs
    elif vcpus is not None:
        final_ind_jobs = recommend_harness_parallelism(intent_dict, vcpus=vcpus).ind_jobs
    elif parallelism is not None:
        final_ind_jobs = recommend_harness_parallelism(intent_dict, parallelism=parallelism).ind_jobs
    else:
        final_ind_jobs = recommend_harness_parallelism(intent_dict, parallelism="small").ind_jobs

    return generator.generate(
        chromosomes=chromosomes,
        populations=intent.populations,
        ind_jobs=final_ind_jobs,
        name="1000genome-estimated"
    )


def determine_stop_point(
    estimated_transfer_mb: float,
    threshold_extract: float,
    threshold_execute: float,
    explicit_stop: str | None,
    force_yes: bool
) -> str:
    """
    Determine where to stop based on volume and flags.

    Returns: StopPoint value as string
    """
    if explicit_stop == "extract":
        return StopPoint.AFTER_PLAN.value
    if explicit_stop == "execute":
        return StopPoint.AFTER_GENERATE.value
    if force_yes:
        return StopPoint.NEVER.value

    if estimated_transfer_mb > threshold_extract:
        return StopPoint.AFTER_PLAN.value
    if estimated_transfer_mb > threshold_execute:
        return StopPoint.AFTER_GENERATE.value

    return StopPoint.NEVER.value


def validate_intent(actual: dict, expected: dict | None) -> tuple[bool, list[str]]:
    """
    Validate actual intent against expected intent.

    Returns (is_valid, list_of_differences)
    """
    if expected is None:
        return True, []

    differences = []

    if actual.get("analysis_type") != expected.get("analysis_type"):
        differences.append(
            f"analysis_type: expected {expected.get('analysis_type')}, "
            f"got {actual.get('analysis_type')}"
        )

    actual_pops = set(actual.get("populations", []))
    expected_pops = set(expected.get("populations", []))
    if actual_pops != expected_pops:
        differences.append(
            f"populations: expected {expected_pops}, got {actual_pops}"
        )

    if expected.get("chromosomes"):
        actual_chroms = set(actual.get("chromosomes") or [])
        expected_chroms = set(expected.get("chromosomes"))
        if actual_chroms != expected_chroms:
            differences.append(
                f"chromosomes: expected {expected_chroms}, got {actual_chroms}"
            )

    if expected.get("regions"):
        from workflow_composer.core.data_resolver import KNOWN_REGIONS

        actual_regions = actual.get("regions") or []
        actual_by_name = {r["name"].upper(): r for r in actual_regions}
        # An expected region may be a bare name, as in a mock intent.
        expected_regions = [
            {"name": r} if isinstance(r, str) else r for r in expected["regions"]
        ]
        expected_names = {r["name"].upper() for r in expected_regions}
        if set(actual_by_name) != expected_names:
            differences.append(
                f"regions: expected {expected_names}, got {set(actual_by_name)}"
            )
        for region in expected_regions:
            got = actual_by_name.get(region["name"].upper())
            if (got is not None and region.get("chromosome") is not None
                    and str(got["chromosome"]) != str(region["chromosome"])):
                differences.append(
                    f"region {region['name']} chromosome: expected "
                    f"{region.get('chromosome')}, got {got['chromosome']}"
                )
        for got in actual_regions:
            known = KNOWN_REGIONS.get(got["name"].upper())
            got_at = f"{got['chromosome']}:{got['start']}-{got['end']}"
            if known is not None and got_at != f"{known.chromosome}:{known.start}-{known.end}":
                differences.append(
                    f"region {got['name']}: expected {known.chromosome}:{known.start}-"
                    f"{known.end} from the region table, got {got_at}"
                )

    if expected.get("focus") and actual.get("focus") != expected.get("focus"):
        differences.append(
            f"focus: expected {expected.get('focus')}, got {actual.get('focus')}"
        )

    return len(differences) == 0, differences


def verify_outputs(workflow_dir: Path, expected_outputs: list[str]) -> tuple[int, list[str]]:
    """
    Verify expected output files exist and are non-empty.

    Returns (missing_count, list_of_missing_files)
    """
    missing = []
    for output in expected_outputs:
        output_path = workflow_dir / output
        if not output_path.exists():
            missing.append(f"{output} (not found)")
        elif output_path.stat().st_size == 0:
            missing.append(f"{output} (empty)")
    return len(missing), missing


def compare_estimated_to_final(estimated: dict, final: dict) -> dict:
    """Check that regenerating a workflow only repartitioned the individuals stage.

    Deferred generation plans a workflow from an estimated variant count, then
    regenerates it once the data is on disk and the exact count is known. Only
    the individuals stage may change: it is the one stage whose task count comes
    from the row count. If the exact count also changed which populations are
    analysed, or dropped the merge or sifting step, the estimate was not a
    preview of the same workflow and reviewing it proved nothing.

    Also reports how far the estimated variant count fell from the exact one.
    That estimate decides where a run auto-stops and how large the previewed
    workflow is, so a drift in it misroutes those decisions silently; the
    percentage is the only place it becomes visible. It is reported, never
    asserted -- the estimator deliberately carries a safety margin.

    Returns a dict with ``ok``, the per-stage task counts of both workflows,
    the two variant counts with their percentage difference, and ``problems``
    -- an empty list when the only differing stage is individuals.
    """
    def stage_counts(wf: dict) -> dict[str, int]:
        counts: dict[str, int] = {}
        for proc in wf.get("processes", []):
            name = proc.get("name", "?")
            counts[name] = counts.get(name, 0) + 1
        return counts

    def variant_count(wf: dict) -> int | None:
        """The row count an individuals task was told to span, or None."""
        for proc in wf.get("processes", []):
            if proc.get("name") != "individuals":
                continue
            args = proc.get("config", {}).get("executor", {}).get("args", [])
            if len(args) >= 5:
                try:
                    return int(args[4])
                except (TypeError, ValueError):
                    return None
        return None

    est, fin = stage_counts(estimated), stage_counts(final)
    est_variants, fin_variants = variant_count(estimated), variant_count(final)
    variant_diff_pct = None
    if est_variants is not None and fin_variants:
        variant_diff_pct = round((est_variants - fin_variants) / fin_variants * 100, 1)
    problems = []

    for stage in sorted(set(est) | set(fin)):
        e, f = est.get(stage, 0), fin.get(stage, 0)
        if stage == "individuals":
            if f == 0:
                problems.append("final workflow has no individuals tasks")
            continue
        if e != f:
            problems.append(
                f"stage '{stage}' changed from {e} to {f} tasks; only the "
                f"individuals stage may be repartitioned"
            )

    return {
        "ok": not problems,
        "estimated_stages": est,
        "final_stages": fin,
        "estimated_individuals": est.get("individuals", 0),
        "final_individuals": fin.get("individuals", 0),
        "estimated_variants": est_variants,
        "final_variants": fin_variants,
        "variant_diff_pct": variant_diff_pct,
        "problems": problems,
    }


def get_tabix_commands(plan_dict: dict) -> list[dict]:
    """
    Extract data preparation commands from a workflow plan.

    Reads steps directly from the plan's data_preparation section,
    which contains accurate URLs, regions, and ready-to-execute commands.

    Returns list of command specs with: chromosome, region, vcf_url, annotation_url, output_files
    """
    commands = []

    data_prep = plan_dict.get("data_preparation", {})
    for step in data_prep.get("steps", []):
        if step["action"] not in ("extract_region", "download"):
            continue

        # Extract chromosome from region string or output filename
        region = step.get("region")
        if region:
            chrom = region.split(":")[0]
        else:
            # Parse from output filename like ALL.chr22.vcf
            chrom = step["output_file"].split(".")[1].replace("chr", "")

        commands.append({
            "chromosome": chrom,
            "region": region or "",
            "vcf_url": step.get("source", ""),
            "annotation_url": step.get("annotation_source", ""),
            "output_vcf": step["output_file"],
            "output_annotation": step.get("output_annotation", ""),
        })

    return commands


# ============================================================================
# CLI Interface
# ============================================================================

def main():
    """CLI entry point for shell script integration."""
    import argparse

    parser = argparse.ArgumentParser(description="E2E Test Framework Library")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # List command
    list_parser = subparsers.add_parser("list", help="List test cases")
    list_parser.add_argument("--yaml", required=True)
    list_parser.add_argument("--verbose", "-v", action="store_true")

    # Interpret command
    interp_parser = subparsers.add_parser("interpret", help="Interpret NL prompt")
    interp_parser.add_argument("--yaml", required=True)
    interp_parser.add_argument("--test-id", required=True)
    interp_parser.add_argument("--mock", action="store_true")
    interp_parser.add_argument("--model", default=None)

    # Plan command
    plan_parser = subparsers.add_parser("plan", help="Create advisory plan")
    plan_parser.add_argument("--intent-json", required=True)
    plan_parser.add_argument("--compute-env", default="local")

    # Estimate command
    est_parser = subparsers.add_parser("estimate", help="Generate estimated workflow")
    est_parser.add_argument("--intent-json", required=True)
    est_parser.add_argument("--parallelism", default=None)
    est_parser.add_argument("--ind-jobs", type=int, default=None)
    est_parser.add_argument("--vcpus", type=int, default=None)

    # Adaptive parallelism command
    adapt_parser = subparsers.add_parser("adaptive-parallelism", help="Recommend both parallelism dials")
    adapt_parser.add_argument("--intent-json", required=True)
    adapt_parser.add_argument("--vcpus", type=int, required=True)

    # Stop-point command
    stop_parser = subparsers.add_parser("stop-point", help="Determine stop point")
    stop_parser.add_argument("--transfer-mb", type=float, required=True)
    stop_parser.add_argument("--yaml", required=True)
    stop_parser.add_argument("--explicit-stop", default=None)
    stop_parser.add_argument("--force-yes", action="store_true")

    # Validate command
    val_parser = subparsers.add_parser("validate", help="Validate intent")
    val_parser.add_argument("--actual-json", required=True)
    val_parser.add_argument("--yaml", required=True)
    val_parser.add_argument("--test-id", required=True)

    # Verify outputs command
    verify_parser = subparsers.add_parser("verify-outputs", help="Verify expected outputs")
    verify_parser.add_argument("--workflow-dir", required=True)
    verify_parser.add_argument("--yaml", required=True)
    verify_parser.add_argument("--test-id", required=True)

    # Tabix commands
    cmp_parser = subparsers.add_parser(
        "compare-workflows",
        help="Check the final workflow only repartitioned the individuals stage",
    )
    cmp_parser.add_argument("--estimated", required=True, help="workflow-estimated.json")
    cmp_parser.add_argument("--final", required=True, help="workflow.json")

    tabix_parser = subparsers.add_parser("tabix-commands", help="Generate tabix extraction commands")
    tabix_parser.add_argument("--plan-json", required=True, help="Plan JSON string or @file path")

    # Get test case info
    info_parser = subparsers.add_parser("test-info", help="Get test case info")
    info_parser.add_argument("--yaml", required=True)
    info_parser.add_argument("--test-id", required=True)
    info_parser.add_argument("--field", required=True)

    args = parser.parse_args()

    try:
        if args.command == "list":
            cases = load_test_cases(Path(args.yaml))
            for tc in cases.values():
                if args.verbose:
                    skip_info = []
                    if tc.skip_interpret:
                        skip_info.append("skip-interpret")
                    if tc.skip_extract:
                        skip_info.append("skip-extract")
                    skip_str = f" [{', '.join(skip_info)}]" if skip_info else ""
                    print(f"{tc.id}\t{tc.name}{skip_str}")
                else:
                    print(f"{tc.id}\t{tc.name}")

        elif args.command == "interpret":
            cases = load_test_cases(Path(args.yaml))
            tc = cases.get(args.test_id)
            if not tc:
                print(f"Error: Unknown test ID: {args.test_id}", file=sys.stderr)
                sys.exit(1)

            intent = interpret_prompt(
                tc.prompt,
                args.mock or tc.skip_interpret,
                tc.mock_intent,
                args.model
            )
            print(json.dumps(intent, indent=2))

        elif args.command == "plan":
            intent = json.loads(args.intent_json)
            plan = create_plan(intent, args.compute_env)
            print(json.dumps(plan, indent=2))

        elif args.command == "estimate":
            intent = json.loads(args.intent_json)
            workflow = generate_estimated_workflow(
                intent,
                parallelism=args.parallelism,
                ind_jobs=args.ind_jobs,
                vcpus=args.vcpus
            )
            print(json.dumps(workflow, indent=2))

        elif args.command == "adaptive-parallelism":
            intent = json.loads(args.intent_json)
            total_variants = estimate_total_variants(intent)
            result = recommend_harness_parallelism(intent, vcpus=args.vcpus)
            print(json.dumps({
                "vcpus": args.vcpus,
                "estimated_variants": total_variants,
                "ind_jobs": result.ind_jobs,
                "max_parallelism": result.max_parallelism,
                "est_peak_mb": result.est_peak_mb,
                "reason": result.reason,
            }))

        elif args.command == "stop-point":
            threshold_dl, threshold_exec = load_thresholds(Path(args.yaml))
            stop = determine_stop_point(
                args.transfer_mb,
                threshold_dl,
                threshold_exec,
                args.explicit_stop,
                args.force_yes
            )
            print(stop)

        elif args.command == "validate":
            cases = load_test_cases(Path(args.yaml))
            tc = cases.get(args.test_id)
            if not tc:
                print(f"Error: Unknown test ID: {args.test_id}", file=sys.stderr)
                sys.exit(1)

            actual = json.loads(args.actual_json)
            is_valid, diffs = validate_intent(actual, tc.expected_intent)

            result = {"valid": is_valid, "differences": diffs}
            print(json.dumps(result))

        elif args.command == "compare-workflows":
            with open(args.estimated) as fh:
                estimated = json.load(fh)
            with open(args.final) as fh:
                final = json.load(fh)
            print(json.dumps(compare_estimated_to_final(estimated, final), indent=2))

        elif args.command == "verify-outputs":
            cases = load_test_cases(Path(args.yaml))
            tc = cases.get(args.test_id)
            if not tc:
                print(f"Error: Unknown test ID: {args.test_id}", file=sys.stderr)
                sys.exit(1)

            missing_count, missing_files = verify_outputs(
                Path(args.workflow_dir),
                tc.expected_outputs
            )
            print(json.dumps({
                "missing_count": missing_count,
                "missing_files": missing_files,
                "expected_count": len(tc.expected_outputs)
            }))

        elif args.command == "tabix-commands":
            plan_input = args.plan_json
            if plan_input.startswith("@"):
                with open(plan_input[1:]) as f:
                    plan = json.load(f)
            else:
                plan = json.loads(plan_input)
            commands = get_tabix_commands(plan)
            print(json.dumps(commands))

        elif args.command == "test-info":
            cases = load_test_cases(Path(args.yaml))
            tc = cases.get(args.test_id)
            if not tc:
                print(f"Error: Unknown test ID: {args.test_id}", file=sys.stderr)
                sys.exit(1)

            field_value = getattr(tc, args.field, None)
            if field_value is None:
                print("null")
            elif isinstance(field_value, bool):
                print("true" if field_value else "false")
            elif isinstance(field_value, (list, dict)):
                print(json.dumps(field_value))
            else:
                print(field_value)

    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
