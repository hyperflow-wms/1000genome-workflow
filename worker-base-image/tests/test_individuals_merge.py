"""
Tests for ``scripts/individuals_merge.py``, which merges the archives of one
chromosome's individuals jobs into ``chr<c>n.tar.gz``.

The script runs as the image runs it: as a subprocess, with the chromosome
and the input archives as its arguments, in the folder that holds them.
Each input is built the way a folder of per-individual files is tarred:
an empty-named directory member, then one file per individual,
``chr<c>.<id>``, in sorted order. The inputs hold the same individuals.

1. The merged archive holds the empty-named directory member, then one file
   per individual in sorted order, whose content is that individual's files
   in the inputs joined in argument order. Individuals with no rows in some
   inputs, or in all of them, keep their file.
2. When one input lacks the last individual that the other holds, the
   script exits with a non-zero status.
3. Such a failed merge leaves the folder as it was: an earlier
   ``chr<c>n.tar.gz`` keeps its bytes, and no new file, partial archive or
   temporary file, remains.
4. With a soft limit on open files below its number of inputs, and a hard
   limit above it, the script raises the soft limit and merges them.
5. ``archive.py``, imported in the test, keeps at most one member in each
   tarfile handle it reads, in a merge and in ``read_archive``: tarfile
   would otherwise hold every member it has read until the handle closes.
"""
from __future__ import annotations

import importlib
import resource
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "individuals_merge.py"

CHROMOSOME = "22"
# Not in sorted order, so that the merged archive's order is the script's.
INDIVIDUALS = ["NA00007", "HG00100", "HG00002", "HG00010"]


def rows(*positions: int) -> str:
    return "".join(f"{pos}        rs{pos}    A    G    0.1\n" for pos in positions)


# The rows of each individual in each of three inputs, in argument order.
# HG00010 has no rows in any input.
INPUTS: list[dict[str, str]] = [
    {"NA00007": rows(1, 2), "HG00100": rows(2), "HG00002": "", "HG00010": ""},
    {"NA00007": rows(5), "HG00100": "", "HG00002": rows(4, 5), "HG00010": ""},
    {"NA00007": rows(9), "HG00100": rows(7, 8, 9), "HG00002": rows(8), "HG00010": ""},
]


def write_input(folder: Path, name: str, contents: dict[str, str]) -> str:
    """Write ``contents``, one file per individual, into a folder and tar
    it as ``<name>``. Return the archive's file name."""
    staging = folder / name.removesuffix(".tar.gz")
    staging.mkdir()
    for individual, text in contents.items():
        (staging / f"chr{CHROMOSOME}.{individual}").write_text(text)
    with tarfile.open(folder / name, "w:gz") as tar:
        tar.add(f"{staging}/", arcname="")
    return name


def run_merge(folder: Path, inputs: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), CHROMOSOME, *inputs],
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_merge_joins_each_individual_in_argument_order(tmp_path):
    inputs = [
        write_input(tmp_path, f"chr{CHROMOSOME}n-{k * 10}-{k * 10 + 10}.tar.gz", contents)
        for k, contents in enumerate(INPUTS)
    ]

    result = run_merge(tmp_path, inputs)

    assert result.returncode == 0, result.stderr
    with tarfile.open(tmp_path / f"chr{CHROMOSOME}n.tar.gz", "r:gz") as tar:
        members = [(member.name, member.type) for member in tar.getmembers()]
        contents = {
            member.name: tar.extractfile(member).read().decode()
            for member in tar.getmembers()
            if member.isfile()
        }
    assert members == [("", tarfile.DIRTYPE)] + [
        (f"chr{CHROMOSOME}.{name}", tarfile.REGTYPE) for name in sorted(INDIVIDUALS)
    ]
    assert contents == {
        f"chr{CHROMOSOME}.{name}": "".join(text[name] for text in INPUTS)
        for name in INDIVIDUALS
    }


@pytest.mark.parametrize("short", [0, 1], ids=["first-input-short", "second-input-short"])
def test_input_without_the_last_individual_stops_the_merge(tmp_path, short):
    last = sorted(INDIVIDUALS)[-1]
    inputs = []
    for k, contents in enumerate(INPUTS[:2]):
        if k == short:
            contents = {name: text for name, text in contents.items() if name != last}
        inputs.append(write_input(tmp_path, f"chr{CHROMOSOME}n-{k * 10}-{k * 10 + 10}.tar.gz", contents))

    result = run_merge(tmp_path, inputs)

    assert result.returncode != 0, result.stdout


@pytest.mark.parametrize("earlier", [True, False], ids=["earlier-output", "no-earlier-output"])
def test_failed_merge_leaves_the_folder_as_it_was(tmp_path, earlier):
    last = sorted(INDIVIDUALS)[-1]
    short = {name: text for name, text in INPUTS[1].items() if name != last}
    inputs = [
        write_input(tmp_path, f"chr{CHROMOSOME}n-{k * 10}-{k * 10 + 10}.tar.gz", contents)
        for k, contents in enumerate([INPUTS[0], short])
    ]
    output = tmp_path / f"chr{CHROMOSOME}n.tar.gz"
    if earlier:
        assert run_merge(tmp_path, inputs[:1]).returncode == 0
        before = output.read_bytes()
    files = sorted(path.name for path in tmp_path.iterdir())

    result = run_merge(tmp_path, inputs)

    assert result.returncode != 0, result.stdout
    assert sorted(path.name for path in tmp_path.iterdir()) == files
    if earlier:
        assert output.read_bytes() == before


def test_merge_raises_a_soft_open_file_limit_below_its_input_count(tmp_path):
    soft = 32
    _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    contents = [INPUTS[k % len(INPUTS)] for k in range(2 * soft)]
    inputs = [
        write_input(tmp_path, f"chr{CHROMOSOME}n-{k}-{k + 1}.tar.gz", text)
        for k, text in enumerate(contents)
    ]

    result = subprocess.run(
        [sys.executable, str(SCRIPT), CHROMOSOME, *inputs],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard)),
    )

    assert result.returncode == 0, result.stderr
    with tarfile.open(tmp_path / f"chr{CHROMOSOME}n.tar.gz", "r:gz") as tar:
        merged = {
            member.name: tar.extractfile(member).read().decode()
            for member in tar.getmembers()
            if member.isfile()
        }
    assert merged == {
        f"chr{CHROMOSOME}.{name}": "".join(text[name] for text in contents)
        for name in INDIVIDUALS
    }


def test_archive_keeps_no_read_members_in_its_handles(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    archive = importlib.import_module("archive")
    inputs = [
        str(tmp_path / write_input(tmp_path, f"chr{CHROMOSOME}n-{k * 10}-{k * 10 + 10}.tar.gz", contents))
        for k, contents in enumerate(INPUTS)
    ]
    output = str(tmp_path / f"chr{CHROMOSOME}n.tar.gz")
    handles = []
    open_archive = tarfile.open

    def recording_open(*args, **kwargs):
        handle = open_archive(*args, **kwargs)
        handles.append(handle)
        return handle

    monkeypatch.setattr(tarfile, "open", recording_open)
    archive.merge_archives(output, inputs)
    read = list(archive.read_archive(output))

    assert [name for name, _ in read] == [f"chr{CHROMOSOME}.{name}" for name in sorted(INDIVIDUALS)]
    readers = [handle for handle in handles if handle.mode == "r"]
    assert len(readers) == len(inputs) + 1
    assert all(len(handle.members) <= 1 for handle in readers), [len(handle.members) for handle in readers]
