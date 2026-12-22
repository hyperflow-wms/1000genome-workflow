"""
Tests for the random draws of individuals in ``scripts/frequency.py``.

The script runs as the image runs it: as a subprocess, with its arguments,
in a folder that holds its inputs. The inputs are synthetic. Every
individual has one private mutation, and all of them share one mutation;
both kinds are in the sifted file. In each of its 1,000 rounds the script
draws ``min(52, n)`` of the ``n`` individuals at random and counts, for each
mutation, how many of the drawn individuals carry it.

For ``n`` individuals and every round:

1. The script exits with status 0.
2. The round's random-individuals file lists ``min(52, n)`` different
   individuals of the population.
3. The round's mutation-overlap file gives the shared mutation the count
   ``min(52, n)`` and the private mutation of each listed individual the
   count 1, and lists no other mutation.

Each check runs with 30 individuals, fewer than 52, where every round draws
all of them, and with 60, where every round draws 52. A draw that takes
every second individual of the shuffled list draws 15 and 30. The script
runs once for each count, and the two runs happen at the same time, since
each writes 1,000 plots. The script orders the individuals through a set
and draws them without a fixed seed, so no check depends on the order or
on which individuals a round draws.
"""
from __future__ import annotations

import io
import subprocess
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "frequency.py"

CHROMOSOME = 1
POP = "GBR"
N_RUNS = 1000
N_INDIV = 52
SHARED_MUTATION = "rs1"
VCF_HEADER = ["#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO", "FORMAT"]
OUTDATA_DIR = "output_no_sift"
RANDOM_INDIV_FILE = f"random_indiv{CHROMOSOME}_sNO-SIFT_{POP}_"
MUTATION_OVERLAP_FILE = f"Mutation_overlap_chr{CHROMOSOME}_sNO-SIFT_{POP}_"
INDIVIDUAL_COUNTS = [30, 60]


def individual_ids(n_individuals: int) -> list[str]:
    return ["HG%05d" % i for i in range(n_individuals)]


def private_mutations(ids: list[str]) -> dict[str, str]:
    """Return the private mutation of each individual."""
    return {name: "rs%d" % (i + 2) for i, name in enumerate(ids)}


def write_inputs(folder: Path, n_individuals: int) -> None:
    """Write the population file, columns.txt, the sifted file and the
    archive of per-individual mutation files that the script reads."""
    ids = individual_ids(n_individuals)
    private = private_mutations(ids)
    rs_numbers = [SHARED_MUTATION] + [private[name] for name in ids]

    (folder / POP).write_text("\n".join(ids) + "\n")
    (folder / "columns.txt").write_text("\t".join(VCF_HEADER + ids) + "\n")
    (folder / f"sifted.SIFT.chr{CHROMOSOME}.txt").write_text("".join(
        "%d %s ENSG%011d deleterious\n" % (line, rs, line)
        for line, rs in enumerate(rs_numbers, start=1)
    ))
    # Each row is one mutation, with its variant id in the second column, as
    # individuals.py writes it. The members sit at the archive's root, as
    # individuals_merge.py writes them; the script reads them from the archive.
    with tarfile.open(folder / f"chr{CHROMOSOME}n.tar.gz", "w:gz") as tar:
        for name in ids:
            data = "".join(
                "%d        %s    A    G    0.1\n" % (pos, rs)
                for pos, rs in enumerate([SHARED_MUTATION, private[name]], start=1)
            ).encode()
            member = tarfile.TarInfo(f"chr{CHROMOSOME}.{name}")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))


def read_random_indiv(path: Path) -> list[str]:
    """Return the individuals listed under the file's header line."""
    return path.read_text().splitlines()[1:]


def read_mutation_overlap(path: Path) -> dict[str, int]:
    """Return the count of each mutation listed under the file's header
    line, from its rows ``<mutation>-<count>``."""
    counts: dict[str, int] = {}
    for line in path.read_text().splitlines()[1:]:
        mutation, count = line.rsplit("-", 1)
        counts[mutation] = int(count)
    return counts


@pytest.fixture(scope="module")
def runs(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[int, tuple[Path, subprocess.CompletedProcess[str]]]:
    """Run the script once for each of the two counts in
    ``INDIVIDUAL_COUNTS``, both at the same time, each in its own folder of
    synthetic inputs. Return, by count, the script's output folder and its
    result."""
    folders: dict[int, Path] = {}
    for n_individuals in INDIVIDUAL_COUNTS:
        folders[n_individuals] = tmp_path_factory.mktemp(f"{n_individuals}-individuals")
        write_inputs(folders[n_individuals], n_individuals)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = {
            n_individuals: executor.submit(
                subprocess.run,
                [sys.executable, str(SCRIPT), "-c", str(CHROMOSOME), "-pop", POP],
                cwd=folder,
                capture_output=True,
                text=True,
            )
            for n_individuals, folder in folders.items()
        }
    return {
        n_individuals: (folders[n_individuals] / OUTDATA_DIR, future.result())
        for n_individuals, future in futures.items()
    }


@pytest.fixture(scope="module", params=INDIVIDUAL_COUNTS, ids=lambda n: f"{n}-individuals")
def run(
    request: pytest.FixtureRequest,
    runs: dict[int, tuple[Path, subprocess.CompletedProcess[str]]],
) -> tuple[int, Path, subprocess.CompletedProcess[str]]:
    """Return the run of the script on ``request.param`` synthetic
    individuals, whose folder the checks for that count share."""
    n_individuals: int = request.param
    outdata_dir, result = runs[n_individuals]
    return n_individuals, outdata_dir, result


def test_script_exits_with_status_zero(run):
    _, _, result = run
    assert result.returncode == 0, result.stderr


def test_each_round_draws_the_full_sample_of_different_individuals(run):
    n_individuals, outdata_dir, _ = run
    n_drawn = min(N_INDIV, n_individuals)
    population = set(individual_ids(n_individuals))
    for run_index in range(N_RUNS):
        drawn = read_random_indiv(outdata_dir / f"{RANDOM_INDIV_FILE}{run_index}.txt")
        assert len(drawn) == n_drawn, f"round {run_index}"
        assert len(set(drawn)) == n_drawn, f"round {run_index}"
        assert set(drawn) <= population, f"round {run_index}"


def test_each_round_counts_the_mutations_of_the_drawn_individuals(run):
    n_individuals, outdata_dir, _ = run
    n_drawn = min(N_INDIV, n_individuals)
    private = private_mutations(individual_ids(n_individuals))
    for run_index in range(N_RUNS):
        drawn = read_random_indiv(outdata_dir / f"{RANDOM_INDIV_FILE}{run_index}.txt")
        counts = read_mutation_overlap(outdata_dir / f"{MUTATION_OVERLAP_FILE}{run_index}.txt")
        assert counts == {
            SHARED_MUTATION: n_drawn,
            **{private[name]: 1 for name in drawn},
        }, f"round {run_index}"
