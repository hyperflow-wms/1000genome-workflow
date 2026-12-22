"""
Tests for how ``scripts/frequency.py`` and ``scripts/mutation_overlap.py``
read their input, the merged archive ``chr<c>n.tar.gz`` of per-individual
mutation files.

The scripts run as the image runs them: as subprocesses, with their
arguments, in a folder that holds their inputs. Both read the archive's
members in place, without extracting them. The inputs are synthetic: 26
individuals, the i-th (from 0) with i + 1 private mutations, so that no two
have the same count, and one mutation that all of them share, all in the
sifted file. 26 is the smallest count ``mutation_overlap.py`` takes, and
fewer than the 52 that ``frequency.py`` draws, so every round of
``frequency.py`` draws all of them.

1. Started at the same time in one folder, for one chromosome and
   population, as a workflow runs them, both scripts exit with status 0 and
   leave no ``chr<c>n/`` folder. In every round of ``frequency.py`` the
   shared mutation counts 26 and each private mutation 1, and
   ``mutation_overlap.py`` gives each individual its private mutations and
   the shared one.
2. ``mutation_overlap.py`` lists the individuals in its total-mutations file,
   the only output that names them, in the order of the lines of its
   mutation-index-array file: row i's count is the length of line i.
3. When the population file and ``columns.txt`` both name individuals that
   the archive holds no file for, each script exits with status 1, without
   a traceback, and names them on stderr: all of them, or the first ten in
   sorted order and their count.
"""
from __future__ import annotations

import ast
import io
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parent.parent / "scripts"
FREQUENCY = SCRIPTS / "frequency.py"
MUTATION_OVERLAP = SCRIPTS / "mutation_overlap.py"

CHROMOSOME = 1
POP = "GBR"
N_RUNS = 1000
SHARED_MUTATION = "rs1"
VCF_HEADER = ["#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO", "FORMAT"]
OUTDATA_DIR = "output_no_sift"
MUTATION_OVERLAP_FILE = f"Mutation_overlap_chr{CHROMOSOME}_sNO-SIFT_{POP}_"
TOTAL_MUTATIONS_FILE = f"total_mutations_individual{CHROMOSOME}_sNO-SIFT_{POP}.txt"
MUTATION_INDEX_ARRAY_FILE = f"mutation_index_array{CHROMOSOME}_sNO-SIFT_{POP}.txt"
IDS = ["HG%05d" % i for i in range(26)]
# The private mutations of each individual: rs2 for the first, rs3 and rs4
# for the second, and so on.
PRIVATE = {
    name: ["rs%d" % (2 + i * (i + 1) // 2 + k) for k in range(i + 1)]
    for i, name in enumerate(IDS)
}
UNKNOWN = ["NA%05d" % (90000 + i) for i in range(12)]


def write_inputs(folder: Path, unknown: list[str]) -> None:
    """Write the population file, columns.txt, the sifted file and the
    archive. The population file and columns.txt also name ``unknown``,
    which the archive holds no file for."""
    rs_numbers = [SHARED_MUTATION] + [rs for name in IDS for rs in PRIVATE[name]]
    (folder / POP).write_text("\n".join(IDS + unknown) + "\n")
    (folder / "columns.txt").write_text("\t".join(VCF_HEADER + IDS + unknown) + "\n")
    (folder / f"sifted.SIFT.chr{CHROMOSOME}.txt").write_text("".join(
        "%d %s ENSG%011d deleterious\n" % (line, rs, line)
        for line, rs in enumerate(rs_numbers, start=1)
    ))
    # Each row is one mutation, with its variant id in the second column, as
    # individuals.py writes it.
    with tarfile.open(folder / f"chr{CHROMOSOME}n.tar.gz", "w:gz") as tar:
        for name in IDS:
            data = "".join(
                "%d        %s    A    G    0.1\n" % (pos, rs)
                for pos, rs in enumerate([SHARED_MUTATION] + PRIVATE[name], start=1)
            ).encode()
            member = tarfile.TarInfo(f"chr{CHROMOSOME}.{name}")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))


def command(script: Path) -> list[str]:
    return [sys.executable, str(script), "-c", str(CHROMOSOME), "-pop", POP]


def read_mutation_overlap(path: Path) -> dict[str, int]:
    """Return the count of each mutation listed under the file's header
    line, from its rows ``<mutation>-<count>``."""
    counts: dict[str, int] = {}
    for line in path.read_text().splitlines()[1:]:
        mutation, count = line.rsplit("-", 1)
        counts[mutation] = int(count)
    return counts


def read_total_mutations(path: Path) -> dict[str, int]:
    """Return the mutation count of each individual, from the file's rows
    ``<individual><tab><count>``."""
    counts: dict[str, int] = {}
    for line in path.read_text().splitlines():
        name, count = line.split("\t")
        counts[name] = int(count)
    return counts


def test_scripts_side_by_side_in_one_folder_read_the_archive_in_place(tmp_path):
    write_inputs(tmp_path, [])
    processes = [
        subprocess.Popen(
            command(script), cwd=tmp_path,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for script in (FREQUENCY, MUTATION_OVERLAP)
    ]
    results = [process.communicate() for process in processes]

    for process, (_, stderr) in zip(processes, results):
        assert process.returncode == 0, stderr
    assert not (tmp_path / f"chr{CHROMOSOME}n").exists()

    outdata_dir = tmp_path / OUTDATA_DIR
    for run_index in range(N_RUNS):
        counts = read_mutation_overlap(outdata_dir / f"{MUTATION_OVERLAP_FILE}{run_index}.txt")
        assert counts == {
            SHARED_MUTATION: len(IDS),
            **{rs: 1 for name in IDS for rs in PRIVATE[name]},
        }, f"round {run_index}"
    assert read_total_mutations(outdata_dir / TOTAL_MUTATIONS_FILE) == {
        name: 1 + len(PRIVATE[name]) for name in IDS
    }


def test_total_mutations_rows_follow_the_mutation_index_array(tmp_path):
    write_inputs(tmp_path, [])

    result = subprocess.run(command(MUTATION_OVERLAP), cwd=tmp_path, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    outdata_dir = tmp_path / OUTDATA_DIR
    rows = (outdata_dir / TOTAL_MUTATIONS_FILE).read_text().splitlines()
    lines = (outdata_dir / MUTATION_INDEX_ARRAY_FILE).read_text().splitlines()
    assert [int(row.split("\t")[1]) for row in rows] == [
        len(ast.literal_eval(line)) for line in lines
    ]


@pytest.mark.parametrize("n_unknown", [1, 12])
@pytest.mark.parametrize("script", [FREQUENCY, MUTATION_OVERLAP], ids=lambda path: path.stem)
def test_individual_missing_from_the_archive_stops_the_script(tmp_path, script, n_unknown):
    unknown = UNKNOWN[:n_unknown]
    write_inputs(tmp_path, unknown)

    result = subprocess.run(command(script), cwd=tmp_path, capture_output=True, text=True)

    assert result.returncode == 1, result.stderr
    assert "Traceback" not in result.stderr
    # The message names every missing individual, or the first ten and their count.
    assert [name for name in unknown if name in result.stderr] == unknown[:10]
    if n_unknown > 10:
        assert re.search(rf"\b{n_unknown}\b", result.stderr), result.stderr
