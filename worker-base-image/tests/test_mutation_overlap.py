"""
Tests for the pairing of individuals in ``scripts/mutation_overlap.py``.

The script runs as the image runs it: as a subprocess, with its arguments,
in a folder that holds its inputs. The inputs are synthetic. Every pair of
individuals shares one mutation that no other individual has, and each
individual also has a few private mutations; all of them are in the sifted
file. The overlap of two different individuals is then 1, and an
individual's overlap with itself is its own count, at least 26.

For ``n`` individuals:

1. The script exits with status 0.
2. The random-pair file has one row of ``n // 2`` overlaps, each 1: every
   pair holds two different individuals.
3. The half file has ``n // 2`` rows of ``n - n // 2`` overlaps, each 1:
   each individual of the first half is compared with each individual of
   the second half, and no individual is in both halves.

Each check runs with 27 individuals and with 26, and the script runs once
for each count. 27 is odd, and Python's ``round(13.5)`` is 14, so a pair
count taken with ``round(n / 2)``, with two different individuals in each
pair, reads past the list of individuals. 26 is
the smallest count a full run takes, because ``group_indivuals`` samples 26
individuals. The script orders the individuals through a set, so the order
differs between runs and no check depends on it.
"""
from __future__ import annotations

import io
import itertools
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "mutation_overlap.py"

CHROMOSOME = 1
POP = "EUR"
PRIVATE_MUTATIONS = 3
VCF_HEADER = ["#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO", "FORMAT"]
OUTDATA_DIR = "output_no_sift"
RANDOM_PAIRS_FILE = f"100_individual_overlap_chr{CHROMOSOME}_sNO-SIFT_{POP}.txt"
HALF_PAIRS_FILE = f"individual_half_pairs_overlap_chr{CHROMOSOME}_sNO-SIFT_{POP}.txt"


def write_inputs(folder: Path, n_individuals: int) -> None:
    """Write the population file, columns.txt, the sifted file and the
    archive of per-individual mutation files that the script reads."""
    ids = ["HG%05d" % i for i in range(n_individuals)]
    mutations: dict[str, list[str]] = {name: [] for name in ids}
    rs_numbers: list[str] = []
    for first, second in itertools.combinations(ids, 2):
        rs_numbers.append("rs%d" % (len(rs_numbers) + 1))
        mutations[first].append(rs_numbers[-1])
        mutations[second].append(rs_numbers[-1])
    for name in ids:
        for _ in range(PRIVATE_MUTATIONS):
            rs_numbers.append("rs%d" % (len(rs_numbers) + 1))
            mutations[name].append(rs_numbers[-1])

    (folder / POP).write_text("\n".join(ids) + "\n")
    (folder / "columns.txt").write_text("\t".join(VCF_HEADER + ids) + "\n")
    (folder / f"sifted.SIFT.chr{CHROMOSOME}.txt").write_text("".join(
        "%d %s ENSG%011d deleterious\n" % (line, rs, line)
        for line, rs in enumerate(rs_numbers, start=1)
    ))
    # The members sit at the archive's root, as individuals_merge.py writes
    # them; the script extracts them into chr<c>n/.
    with tarfile.open(folder / f"chr{CHROMOSOME}n.tar.gz", "w:gz") as tar:
        for name in ids:
            data = ("\n".join(mutations[name]) + "\n").encode()
            member = tarfile.TarInfo(f"chr{CHROMOSOME}.{name}")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))


def read_rows(path: Path) -> list[list[int]]:
    return [[int(value) for value in line.split()] for line in path.read_text().splitlines()]


@pytest.fixture(scope="module", params=[27, 26], ids=lambda n: f"{n}-individuals")
def run(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> tuple[int, Path, subprocess.CompletedProcess[str]]:
    """Run the script once on ``request.param`` synthetic individuals, in a
    folder that the checks for that count share."""
    n_individuals: int = request.param
    folder = tmp_path_factory.mktemp(f"{n_individuals}-individuals")
    write_inputs(folder, n_individuals)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "-c", str(CHROMOSOME), "-pop", POP],
        cwd=folder,
        capture_output=True,
        text=True,
    )
    return n_individuals, folder / OUTDATA_DIR, result


def test_script_exits_with_status_zero(run):
    _, _, result = run
    assert result.returncode == 0, result.stderr


def test_random_pairs_hold_two_different_individuals(run):
    n_individuals, outdata_dir, _ = run
    rows = read_rows(outdata_dir / RANDOM_PAIRS_FILE)
    assert rows == [[1] * (n_individuals // 2)]


def test_half_pairs_compare_first_half_with_second_half(run):
    n_individuals, outdata_dir, _ = run
    n_half = n_individuals // 2
    rows = read_rows(outdata_dir / HALF_PAIRS_FILE)
    assert rows == [[1] * (n_individuals - n_half) for _ in range(n_half)]
