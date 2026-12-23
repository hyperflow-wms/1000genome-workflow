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
``frequency.py`` draws all of them. The first individual also carries a
mutation that the sifted file does not list, and the archive and
``columns.txt`` also hold an individual whom the population file does not
name, with the shared mutation and a sifted mutation of its own.

1. Started at the same time in one folder, for one chromosome and
   population, as a workflow runs them, both scripts exit with status 0 and
   leave no ``chr<c>n/`` folder. In every round of ``frequency.py`` the
   shared mutation counts 26 and each private mutation 1, and
   ``mutation_overlap.py`` gives each individual its private mutations and
   the shared one. Neither the unsifted mutation nor the individual outside
   the population counts in either script.
2. ``mutation_overlap.py`` lists the individuals in its total-mutations file,
   the only output that names them, in the order of the lines of its
   mutation-index-array file: row i's count is the length of line i.
3. When the population file and ``columns.txt`` both name individuals that
   the archive holds no file for, each script exits with status 1, without
   a traceback, and names them on stderr: all of them, or the first ten in
   sorted order and their count.
4. Both scripts write the mutation-index-array file, to the same path, and
   ``mutation_overlap.py`` then packs the output folder into
   ``chr<c>-<pop>.tar.gz``. In one folder, each run with its own hash seed,
   ``frequency.py`` runs to its end just before ``mutation_overlap.py``
   packs the folder, and then ``mutation_overlap.py`` runs again, so that
   each script in turn writes that file last. Both times the packed
   total-mutations rows follow the packed mutation-index-array lines, as
   in 2. The two packed files, one from each script under its own hash
   seed, list the individuals in one order, and the first half of that
   order is not the first half by name.
5. ``mutation_overlap.py`` writes the rows and columns of its total-pairs
   file in the order of its total-mutations rows. Here each individual
   also carries the first private mutation of every individual before it,
   so that the i-th and j-th (from 0) share min(i, j) + 2 mutations; the
   file holds that count above the diagonal and 0 elsewhere.
"""
from __future__ import annotations

import ast
import io
import json
import os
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
TOTAL_PAIRS_FILE = f"total_individual_pairs_overlap_chr{CHROMOSOME}_sNO-SIFT_{POP}.txt"
MUTATION_INDEX_ARRAY_FILE = f"mutation_index_array{CHROMOSOME}_sNO-SIFT_{POP}.txt"
IDS = ["HG%05d" % i for i in range(26)]
# The private mutations of each individual: rs2 for the first, rs3 and rs4
# for the second, and so on.
PRIVATE = {
    name: ["rs%d" % (2 + i * (i + 1) // 2 + k) for k in range(i + 1)]
    for i, name in enumerate(IDS)
}
UNKNOWN = ["NA%05d" % (90000 + i) for i in range(12)]
UNSIFTED_MUTATION = "rs900"
OUTSIDER = "HG99999"
OUTSIDER_MUTATION = "rs800"


def write_inputs(folder: Path, unknown: list[str], nested: bool = False) -> None:
    """Write the population file, columns.txt, the sifted file and the
    archive. The population file and columns.txt also name ``unknown``,
    which the archive holds no file for. With ``nested``, each individual
    also carries the first private mutation of every individual before it
    in ``IDS``."""
    rs_numbers = [SHARED_MUTATION] + [rs for name in IDS for rs in PRIVATE[name]] + [OUTSIDER_MUTATION]
    mutations = {name: [SHARED_MUTATION] + PRIVATE[name] for name in IDS}
    if nested:
        for i, name in enumerate(IDS):
            mutations[name] += [PRIVATE[earlier][0] for earlier in IDS[:i]]
    mutations[IDS[0]].append(UNSIFTED_MUTATION)
    mutations[OUTSIDER] = [SHARED_MUTATION, OUTSIDER_MUTATION]
    (folder / POP).write_text("\n".join(IDS + unknown) + "\n")
    (folder / "columns.txt").write_text("\t".join(VCF_HEADER + IDS + [OUTSIDER] + unknown) + "\n")
    (folder / f"sifted.SIFT.chr{CHROMOSOME}.txt").write_text("".join(
        "%d %s ENSG%011d deleterious\n" % (line, rs, line)
        for line, rs in enumerate(rs_numbers, start=1)
    ))
    # Each row is one mutation, with its variant id in the second column, as
    # individuals.py writes it.
    with tarfile.open(folder / f"chr{CHROMOSOME}n.tar.gz", "w:gz") as tar:
        for name, rs_list in mutations.items():
            data = "".join(
                "%d        %s    A    G    0.1\n" % (pos, rs)
                for pos, rs in enumerate(rs_list, start=1)
            ).encode()
            member = tarfile.TarInfo(f"chr{CHROMOSOME}.{name}")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))


def command(script: Path) -> list[str]:
    return [sys.executable, str(script), "-c", str(CHROMOSOME), "-pop", POP]


def hashed(seed: int, args: list[str]) -> list[str]:
    """Return ``args`` run with the hash seed ``seed``, which fixes the
    order in which a process iterates a set of strings."""
    return ["env", f"PYTHONHASHSEED={seed}", *args]


# Runs a script, given with its arguments after the first argument, as the
# image runs it, except that when the script opens an archive for writing,
# the command given as JSON in the first argument runs to its end first.
# mutation_overlap.py opens one archive for writing, to pack its output
# folder, so that command writes into the folder just before it is packed.
RUN_BEFORE_PACKING = """
import json, os, runpy, subprocess, sys, tarfile
before = json.loads(sys.argv[1])
sys.argv = sys.argv[2:]
sys.path.insert(0, os.path.dirname(sys.argv[0]))
open_archive = tarfile.open
def run_before_writing(name, mode="r", *args, **kwargs):
    if mode.startswith("w"):
        subprocess.run(before, check=True)
    return open_archive(name, mode, *args, **kwargs)
tarfile.open = run_before_writing
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def read_mutation_overlap(path: Path) -> dict[str, int]:
    """Return the count of each mutation listed under the file's header
    line, from its rows ``<mutation>-<count>``."""
    counts: dict[str, int] = {}
    for line in path.read_text().splitlines()[1:]:
        mutation, count = line.rsplit("-", 1)
        counts[mutation] = int(count)
    return counts


def individuals_of(lines: list[str]) -> list[str]:
    """Return the individual of each mutation-index-array line: the one
    whose private mutations it lists."""
    owner = {rs: name for name in IDS for rs in PRIVATE[name]}
    return [{owner[rs] for rs in ast.literal_eval(line) if rs in owner}.pop() for line in lines]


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

    # The expected counts leave out the unsifted mutation and the individual
    # outside the population.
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


def test_packed_total_mutations_rows_follow_the_shared_index_array_file(tmp_path):
    write_inputs(tmp_path, [])
    frequency = hashed(1, command(FREQUENCY))
    runs = {
        "frequency.py last": hashed(2, [sys.executable, "-c", RUN_BEFORE_PACKING, json.dumps(frequency),
                                        *command(MUTATION_OVERLAP)[1:]]),
        "mutation_overlap.py last": hashed(3, command(MUTATION_OVERLAP)),
    }

    individuals = {}
    for order, args in runs.items():
        result = subprocess.run(args, cwd=tmp_path, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr

        with tarfile.open(tmp_path / f"chr{CHROMOSOME}-{POP}.tar.gz", "r:gz") as tar:
            packed = {os.path.normpath(member.name): member for member in tar.getmembers()}
            # frequency.py wrote into the folder before mutation_overlap.py packed it.
            assert f"{OUTDATA_DIR}/{MUTATION_OVERLAP_FILE}0.txt" in packed, order
            rows = tar.extractfile(packed[f"{OUTDATA_DIR}/{TOTAL_MUTATIONS_FILE}"]).read().decode().splitlines()
            lines = tar.extractfile(packed[f"{OUTDATA_DIR}/{MUTATION_INDEX_ARRAY_FILE}"]).read().decode().splitlines()
        assert [int(row.split("\t")[1]) for row in rows] == [
            len(ast.literal_eval(line)) for line in lines
        ], order
        individuals[order] = individuals_of(lines)

    # frequency.py wrote the first file and mutation_overlap.py the second,
    # each with its own hash seed.
    listed = individuals["frequency.py last"]
    assert individuals["mutation_overlap.py last"] == listed
    # half_pair_individuals compares the first half with the second.
    half = len(listed) // 2
    assert set(listed[:half]) != set(sorted(listed)[:half]), listed


def test_total_pairs_rows_and_columns_follow_the_total_mutations_rows(tmp_path):
    write_inputs(tmp_path, [], nested=True)

    result = subprocess.run(command(MUTATION_OVERLAP), cwd=tmp_path, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    outdata_dir = tmp_path / OUTDATA_DIR
    names = [row.split("\t")[0] for row in (outdata_dir / TOTAL_MUTATIONS_FILE).read_text().splitlines()]
    pairs = [[int(count) for count in line.split()] for line in (outdata_dir / TOTAL_PAIRS_FILE).read_text().splitlines()]
    position = {name: i for i, name in enumerate(IDS)}
    assert pairs == [
        [min(position[row], position[column]) + 2 if c > r else 0 for c, column in enumerate(names)]
        for r, row in enumerate(names)
    ]
