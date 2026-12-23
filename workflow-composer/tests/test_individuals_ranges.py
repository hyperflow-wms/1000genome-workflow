"""
Tests that the individuals stage, laid out by the generator, passes every
variant of a VCF to the merged archive exactly once.

The generator splits a chromosome's variants into ranges ``[counter, stop)``,
counted from 0 over the VCF's data lines, and lists their archives as the
merge task's inputs. ``individuals.py`` takes each range, not counting the
header lines, and caps the last stop at the row count;
``individuals_merge.py`` joins each individual's files in the order of its
arguments. The test generates the workflow for a VCF with 20 header lines and
30 variants, runs both scripts with the arguments the workflow gives them, as
the image runs them, and reads the merged archive. With ``ind_jobs`` 4 and 7
every range is shorter than the header.

Every variant has the global allele frequency 0.1, so it goes to the
individuals whose first haplotype is ``'1'``: HG00000 has ``'1'`` in every
variant and HG00001 in every second one, starting with the first.
"""
from __future__ import annotations

import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from workflow_composer.core.generator import ChromosomeData, HyperFlowGenerator

SCRIPTS = Path(__file__).parent.parent.parent / "worker-base-image" / "scripts"

CHROMOSOME = "22"
VCF_FILE = f"ALL.chr{CHROMOSOME}.test.vcf"
VCF_HEADER = ["#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO", "FORMAT"]
INDIVIDUALS = ["HG00000", "HG00001"]
N_HEADER_LINES = 20
N_VARIANTS = 30
POSITIONS = [1000 + i for i in range(N_VARIANTS)]


def genotypes(i: int) -> list[str]:
    return ["1|0", "1|0" if i % 2 == 0 else "0|0"]


def vcf_text() -> str:
    meta = [f"##contig=<ID={CHROMOSOME},length={n}>\n" for n in range(N_HEADER_LINES - 2)]
    header = ["##fileformat=VCFv4.1\n"] + meta + ["\t".join(VCF_HEADER + INDIVIDUALS) + "\n"]
    assert len(header) == N_HEADER_LINES
    data = [
        "\t".join(
            [CHROMOSOME, str(pos), f"rs{pos}", "A", "G", "100", "PASS", "AC=1;AF=0.1;AN=2", "GT"]
            + genotypes(i)
        ) + "\n"
        for i, pos in enumerate(POSITIONS)
    ]
    return "".join(header + data)


def row(pos: int) -> str:
    return f"{pos}        rs{pos}    A    G    0.1\n"


def run(script: str, args: list[str], folder: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"{script} {args}:\n{result.stderr}"


@pytest.mark.parametrize("ind_jobs", [1, 4, 7])
def test_every_variant_reaches_the_merged_archive_exactly_once(tmp_path, ind_jobs):
    chromosomes = [
        ChromosomeData(
            vcf_file=VCF_FILE,
            row_count=N_VARIANTS,
            annotation_file=f"ALL.chr{CHROMOSOME}.test.annotation.vcf",
            chromosome=CHROMOSOME,
        )
    ]
    workflow = HyperFlowGenerator().generate(
        chromosomes=chromosomes, populations=["EUR"], ind_jobs=ind_jobs,
    )
    processes = workflow["processes"]
    individuals = [p for p in processes if p["name"] == "individuals"]
    (merge,) = [p for p in processes if p["name"] == "individuals_merge"]
    merged_name = workflow["signals"][merge["outs"][0]]["name"]

    (tmp_path / "columns.txt").write_text("\t".join(VCF_HEADER + INDIVIDUALS) + "\n")
    (tmp_path / VCF_FILE).write_text(vcf_text())
    for process in individuals:
        run("individuals.py", process["config"]["executor"]["args"], tmp_path)
    run("individuals_merge.py", merge["config"]["executor"]["args"], tmp_path)

    with tarfile.open(tmp_path / merged_name, "r:gz") as tar:
        files = {
            member.name: tar.extractfile(member).read().decode()
            for member in tar.getmembers()
            if member.isfile()
        }
    assert files == {
        f"chr{CHROMOSOME}.HG00000": "".join(row(pos) for pos in POSITIONS),
        f"chr{CHROMOSOME}.HG00001": "".join(row(pos) for pos in POSITIONS[::2]),
    }
