"""Writing, merging and reading the per-individual archives in memory.

The individuals stage writes, and the analysis stages read, one .tar.gz per
individuals job and one merged .tar.gz per chromosome. Each archive holds:

* a leading directory member whose name is empty, the member that tarring a
  folder as `add('chr7n-0/', arcname=os.path.basename('chr7n-0/'))` writes;
* one regular member per individual, named `chr{c}.{individual}`, in sorted
  order, holding that individual's rows.

The directory has mode 0755 and the files 0644. The functions here build and
read these members in memory, with no staging folder on disk.
"""

import io
import os
import tarfile
import time

DIR_MODE = 0o755
FILE_MODE = 0o644


def _member(name, mode, mtime, uid, gid):
    info = tarfile.TarInfo(name)
    info.mode = mode
    info.mtime = mtime
    info.uid = uid
    info.gid = gid
    return info


def write_archive(archive, contents):
    """Write `contents`, a mapping of member name to its list of lines, as a
    .tar.gz. The lines are joined one member at a time."""
    mtime = int(time.time())
    uid, gid = os.getuid(), os.getgid()

    with tarfile.open(archive, "w:gz") as handle:
        root = _member("", DIR_MODE, mtime, uid, gid)
        root.type = tarfile.DIRTYPE
        handle.addfile(root)

        for name in sorted(contents):
            payload = ''.join(contents[name]).encode()
            member = _member(name, FILE_MODE, mtime, uid, gid)
            member.size = len(payload)
            handle.addfile(member, io.BytesIO(payload))


def merge_archives(archive, inputs):
    """Concatenate the same-named members of `inputs`, in the order given,
    into one archive.

    Every individuals job of a chromosome writes the same members in the same
    sorted order, so the inputs are walked in lockstep and only one
    individual's merged content is held in memory at a time. Each input is
    read once: a .tar.gz is not seekable, so looking members up by name would
    decompress the archive again for every lookup. Inputs that do not hold
    the same members in the same order raise ValueError.
    """
    mtime = int(time.time())
    uid, gid = os.getuid(), os.getgid()
    handles = [tarfile.open(path, "r:*") for path in inputs]

    def members(handle):
        # A function rather than a generator expression, so that each stream
        # reads its own handle and not the last one the loop bound.
        for member in handle:
            if member.isfile():
                yield member.name, handle.extractfile(member)

    try:
        streams = [members(h) for h in handles]
        with tarfile.open(archive, "w:gz") as out:
            root = _member("", DIR_MODE, mtime, uid, gid)
            root.type = tarfile.DIRTYPE
            out.addfile(root)

            # strict=True stops the merge when one input runs out of members
            # before the others.
            for group in zip(*streams, strict=True):
                names = {name for name, _ in group}
                if len(names) != 1:
                    raise ValueError(
                        "archives disagree on member order: %s" % sorted(names))
                name = names.pop()
                payload = b''.join(fh.read() for _, fh in group if fh is not None)
                member = _member(name, FILE_MODE, mtime, uid, gid)
                member.size = len(payload)
                out.addfile(member, io.BytesIO(payload))
    finally:
        for h in handles:
            h.close()


def read_archive(archive):
    """Yield `(name, lines)` for every regular member, in archive order.

    `lines` keeps its line endings, as `readlines()` on the member's file
    would return them.
    """
    with tarfile.open(archive, "r:*") as handle:
        for member in handle.getmembers():
            if not member.isfile():
                continue
            payload = handle.extractfile(member)
            if payload is None:
                continue
            yield member.name, payload.read().decode().splitlines(keepends=True)
