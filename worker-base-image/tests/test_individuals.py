"""
Tests for ``scripts/individuals.py``: the allele frequency it reads, and
the genotype column it reads for each individual.

The script runs as the image runs it: as a subprocess, with its arguments,
in a folder that holds the VCF and ``columns.txt``. A job covers the
variants ``[counter, stop)``, counted from 0 over the VCF's data lines;
header lines are not counted. For each data line in that range it reads
the global allele frequency, the value of the INFO key ``AF``, and gives
the line to every individual whose first haplotype is ``'0'`` when
that frequency is at least 0.5 and ``'1'`` otherwise. When ``AF`` holds
several values, the first one decides. The output archive holds one file
per individual, ``chr<c>.<id>``, with one row per line it received; the
row's last column is the ``AF`` value.

``columns.txt`` names the individuals after the VCF's nine fixed columns.
The script finds each name's genotype column by name in the VCF's
``#CHROM`` line, the header line that starts with ``#CHROM`` and a tab,
which it reads from the start of the input file whatever variant range the
job covers. A ``columns.txt`` that names some of the VCF's
samples, in any order, gives each named individual the rows that its own
column selects, and the archive holds no file for the other samples. The
script exits with status 1, before it writes any output, when the input
has no ``#CHROM`` line before its first data line or when ``columns.txt``
names a sample that the ``#CHROM`` line lacks.

The INFO fields are copied from the first data lines of the 1000 Genomes
release 20130502 chr22 VCF, in their real key order; the genotypes of the
four individuals are synthetic. The lines are:

1. two SNPs whose global ``AF`` and ``EUR_AF`` (the entry at index 8 of
   their INFO field) lie on different sides of 0.5, so the two frequencies
   select different individuals: ``EUR_AF`` of the first is set to 0.5934
   and ``AF`` of the second to 0.519169;
2. a copy-number variant with four ALT values, whose INFO field holds
   ``CS``, ``END`` and ``SVTYPE`` after ``AN``;
3. a SNP with its ``AF`` entry removed, so its INFO field has no ``AF``
   key, which the script skips;
4. a multi-allelic SNP whose INFO field ends in the flag ``MULTI_ALLELIC``,
   an entry without ``=``, which the script keeps.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import NamedTuple

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "individuals.py"

CHROMOSOME = "22"
VCF_FILE = f"ALL.chr{CHROMOSOME}.vcf"
VCF_HEADER = ["#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO", "FORMAT"]
INDIVIDUALS = ["HG00000", "HG00001", "HG00002", "HG00003"]


class Line(NamedTuple):
    pos: str
    ref: str
    alt: str
    info: str
    genotypes: list[str]  # one per individual in INDIVIDUALS


# Each kept line, with the global AF as its row shows it and the individuals
# that receive it.
KEPT_LINES: dict[str, tuple[Line, str, list[str]]] = {
    "snp-af-below-eur-af-above": (
        Line(
            "16051249", "T", "C",
            "AC=563;AF=0.11242;AN=5008;NS=2504;DP=24401;EAS_AF=0.0893;AMR_AF=0.1455;"
            "AFR_AF=0.0038;EUR_AF=0.5934;SAS_AF=0.2791;AA=.|||;VT=SNP",
            ["1|0", "0|1", "1|1", "0|0"],
        ),
        "0.11242",
        ["HG00000", "HG00002"],
    ),
    "snp-af-above-eur-af-below": (
        Line(
            "16050840", "C", "G",
            "AC=26;AF=0.519169;AN=5008;NS=2504;DP=23832;EAS_AF=0;AMR_AF=0.0058;"
            "AFR_AF=0;EUR_AF=0.0209;SAS_AF=0.001;AA=.|||;VT=SNP",
            ["0|1", "1|1", "0|0", "1|0"],
        ),
        "0.519169",
        ["HG00000", "HG00002"],
    ),
    "cnv-several-alts": (
        Line(
            "16050654", "A", "<CN0>,<CN2>,<CN3>,<CN4>",
            "AC=9,87,599,20;AF=0.00179712,0.0173722,0.119609,0.00399361;AN=5008;"
            "CS=DUP_gs;END=16063474;NS=2504;SVTYPE=CNV;DP=22545;"
            "EAS_AF=0.001,0.0169,0.2361,0.0099;AMR_AF=0,0.0101,0.219,0.0072;"
            "AFR_AF=0.0061,0.0363,0.0053,0;EUR_AF=0,0.007,0.0944,0.003;"
            "SAS_AF=0,0.0082,0.1094,0.002;VT=SV",
            ["0|0", "1|0", "3|1", "1|2"],
        ),
        "0.00179712,0.0173722,0.119609,0.00399361",
        ["HG00001", "HG00003"],
    ),
    "multi-allelic-flag": (
        Line(
            "16051453", "A", "C,G",
            "AC=478,17;AF=0.0954473,0.00339457;AN=5008;NS=2504;DP=22548;"
            "EAS_AF=0.0744,0;AMR_AF=0.1239,0;AFR_AF=0.003,0;EUR_AF=0.0746,0.003;"
            "SAS_AF=0.2434,0.0143;AA=.|||;VT=SNP;MULTI_ALLELIC",
            ["0|0", "2|0", "1|0", "1|1"],
        ),
        "0.0954473,0.00339457",
        ["HG00002", "HG00003"],
    ),
}

NO_AF_LINE = Line(
    "16050075", "A", "G",
    "AC=1;AN=5008;NS=2504;DP=8012;EAS_AF=0;AMR_AF=0;AFR_AF=0;EUR_AF=0;"
    "SAS_AF=0.001;AA=.|||;VT=SNP",
    ["1|1", "1|0", "0|1", "0|0"],
)


def vcf_line(line: Line) -> str:
    return "\t".join(
        [CHROMOSOME, line.pos, ".", line.ref, line.alt, "100", "PASS", line.info, "GT"]
        + line.genotypes
    ) + "\n"


def rows_at(archive: Path, pos: str) -> dict[str, list[str]]:
    """Return, for each individual, the rows of its file in the archive
    that belong to the line at ``pos``."""
    with tarfile.open(archive, "r:gz") as tar:
        files = {
            Path(member.name).name: tar.extractfile(member).read().decode()
            for member in tar.getmembers()
            if member.isfile()
        }
    return {
        name: [
            row for row in files[f"chr{CHROMOSOME}.{name}"].splitlines(keepends=True)
            if row.split()[0] == pos
        ]
        for name in INDIVIDUALS
    }


@pytest.fixture(scope="module")
def run(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, subprocess.CompletedProcess[str]]:
    """Run the script once over every line, in POS order, and return the
    path of its output archive and the finished process. A failed or hung
    run fails every test that uses it: a failed run with the script's
    stderr, a hung run after 60 seconds."""
    folder = tmp_path_factory.mktemp("individuals")
    header = "\t".join(VCF_HEADER + INDIVIDUALS) + "\n"
    lines = sorted(
        [line for line, _, _ in KEPT_LINES.values()] + [NO_AF_LINE],
        key=lambda line: int(line.pos),
    )
    (folder / "columns.txt").write_text(header)
    (folder / VCF_FILE).write_text(header + "".join(vcf_line(line) for line in lines))
    # The job covers the variants [0, n_variants), all of them.
    n_variants = len(lines)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), VCF_FILE, CHROMOSOME, "0", str(n_variants), str(n_variants)],
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        pytest.fail(f"individuals.py exited with {result.returncode}:\n{result.stderr}")
    return folder / f"chr{CHROMOSOME}n-0-{n_variants}.tar.gz", result


def test_script_exits_with_status_zero(run):
    _, result = run
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("case", KEPT_LINES)
def test_line_goes_to_the_individuals_that_its_global_af_selects(run, case):
    archive, _ = run
    line, af, receivers = KEPT_LINES[case]
    row = f"{line.pos}        .    {line.ref}    {line.alt}    {af}\n"
    assert rows_at(archive, line.pos) == {
        name: [row] if name in receivers else [] for name in INDIVIDUALS
    }


def test_line_without_af_is_skipped(run):
    archive, _ = run
    assert rows_at(archive, NO_AF_LINE.pos) == {name: [] for name in INDIVIDUALS}


def test_skipped_line_is_counted(run):
    _, result = run
    assert "skipped 1 without a readable AF" in result.stdout


# The tests below run the script on a VCF whose header holds meta-information
# lines before its #CHROM line, as the 1000 Genomes files do, and on a
# columns.txt that names only the fourth and the second of its samples, in
# that order.
DATA_LINES = sorted(
    [line for line, _, _ in KEPT_LINES.values()] + [NO_AF_LINE],
    key=lambda line: int(line.pos),
)
HEADER_LINES = [
    "##fileformat=VCFv4.1\n",
    '##INFO=<ID=AF,Number=A,Type=Float,Description="Estimated allele frequency">\n',
    "\t".join(VCF_HEADER + INDIVIDUALS) + "\n",
]
VCF_TEXT = "".join(HEADER_LINES) + "".join(vcf_line(line) for line in DATA_LINES)
N_LINES = len(HEADER_LINES) + len(DATA_LINES)
SELECTED = ["HG00003", "HG00001"]
UNKNOWN = ["NA%05d" % (90000 + i) for i in range(12)]


def run_script(
    folder: Path, columns: list[str], vcf: str, counter: int, stop: int,
) -> subprocess.CompletedProcess[str]:
    """Write columns.txt, naming ``columns`` after the fixed columns, and
    the VCF, then run the script over the variants [counter, stop)."""
    (folder / "columns.txt").write_text("\t".join(VCF_HEADER + columns) + "\n")
    (folder / VCF_FILE).write_text(vcf)
    return subprocess.run(
        [sys.executable, str(SCRIPT), VCF_FILE, CHROMOSOME, str(counter), str(stop), str(stop)],
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=60,
    )


def archive_files(archive: Path) -> dict[str, str]:
    """Return the content of each file in the archive, by file name."""
    with tarfile.open(archive, "r:gz") as tar:
        return {
            Path(member.name).name: tar.extractfile(member).read().decode()
            for member in tar.getmembers()
            if member.isfile()
        }


def selected_rows(name: str, counter: int, stop: int) -> str:
    """Return the rows that the individual's own VCF column selects among
    the variants [counter, stop) of VCF_TEXT, in file order."""
    receivers = {line.pos: (af, names) for line, af, names in KEPT_LINES.values()}
    rows = []
    for index, line in enumerate(DATA_LINES):
        if counter <= index < stop and line.pos in receivers:
            af, names = receivers[line.pos]
            if name in names:
                rows.append(f"{line.pos}        .    {line.ref}    {line.alt}    {af}\n")
    return "".join(rows)


@pytest.mark.parametrize(
    "counter, stop",
    [
        pytest.param(0, len(DATA_LINES), id="whole-file"),
        # Starts past the first two data lines, the second of which gives rows
        # to the named individuals; the #CHROM line lies before the range.
        pytest.param(2, len(DATA_LINES), id="range-after-header"),
        # Ends before the last line, which gives a row to a named individual.
        pytest.param(0, len(DATA_LINES) - 1, id="range-before-last-line"),
    ],
)
def test_named_individuals_get_the_rows_of_their_own_vcf_columns(tmp_path, counter, stop):
    result = run_script(tmp_path, SELECTED, VCF_TEXT, counter, stop)
    assert result.returncode == 0, result.stderr
    archive = tmp_path / f"chr{CHROMOSOME}n-{counter}-{stop}.tar.gz"
    assert archive_files(archive) == {
        f"chr{CHROMOSOME}.{name}": selected_rows(name, counter, stop) for name in SELECTED
    }


@pytest.mark.parametrize("n_unknown", [1, 12])
def test_name_missing_from_the_chrom_line_stops_the_script_before_any_output(
    tmp_path, n_unknown,
):
    unknown = UNKNOWN[:n_unknown]
    result = run_script(tmp_path, [SELECTED[0]] + unknown + [SELECTED[1]], VCF_TEXT, 0, N_LINES)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    # The message names every missing name, or the first ten and their count.
    assert [name for name in unknown if name in result.stderr] == unknown[:10]
    if n_unknown > 10:
        assert re.search(rf"\b{n_unknown}\b", result.stderr), result.stderr
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(["columns.txt", VCF_FILE])


@pytest.mark.parametrize(
    "vcf",
    [
        pytest.param(
            "".join(HEADER_LINES[:-1]) + "".join(vcf_line(line) for line in DATA_LINES),
            id="no-chrom-line",
        ),
        pytest.param(
            "".join(HEADER_LINES[:-1]) + vcf_line(DATA_LINES[0]) + HEADER_LINES[-1]
            + "".join(vcf_line(line) for line in DATA_LINES[1:]),
            id="chrom-line-after-a-data-line",
        ),
        # A line whose first field only begins with #CHROM is not the header.
        pytest.param(
            "".join(HEADER_LINES[:-1])
            + "\t".join(["#CHROMOSOME"] + VCF_HEADER[1:] + INDIVIDUALS) + "\n"
            + "".join(vcf_line(line) for line in DATA_LINES),
            id="first-field-longer-than-chrom",
        ),
    ],
)
def test_input_without_a_chrom_line_stops_the_script_before_any_output(tmp_path, vcf):
    result = run_script(tmp_path, SELECTED, vcf, 0, vcf.count("\n"))
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert VCF_FILE in result.stderr
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(["columns.txt", VCF_FILE])
