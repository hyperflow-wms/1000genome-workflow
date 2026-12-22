#!/usr/bin/env python3

import sys
import time

import archive


def merging(c, tar_files):
    print('= Merging chromosome {}...'.format(c))
    tic = time.perf_counter()

    # The inputs are read in lockstep and each individual's merged content is
    # written as soon as it is formed, so only one individual's content is held
    # in memory and no staging folder is used. Parallel merges of different
    # chromosomes therefore share no files. See archive.merge_archives.
    outputfile = "chr{}n.tar.gz".format(c)
    print("== Merging {} archives into {}.".format(len(tar_files), outputfile))

    archive.merge_archives(outputfile, tar_files)

    print("= Chromosome {} merged in {:0.2f} seconds.".format(
        c, time.perf_counter() - tic))


if __name__ == "__main__":
    merging(c=sys.argv[1], tar_files=sys.argv[2:])
