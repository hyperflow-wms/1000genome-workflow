#!/usr/bin/env python3

import os
import sys
import itertools
import time
import tarfile
import shutil


def compress(output, input_dir):
    with tarfile.open(output, "w:gz") as file:
        file.add(input_dir, arcname=os.path.basename(input_dir))

def readfile(file):
    with open(file, 'r') as f:
        content = f.readlines()
    return content

def processing(inputfile, columfile, c, counter, stop, total):
    print('= Now processing chromosome: {}'.format(c), flush=True)
    tic = time.perf_counter()

    counter = int(counter)
    stop = int(stop)
    total = int(total)

    ### step 0
    unzipped = 'ALL.chr{}.individuals.vcf'.format(c)
    # unzipped = os.path.splitext(inputfile)[0]  # Remove .gz

    # shutil.move(inputfile, unzipped)

    # if not os.path.exists(unzipped):
    #     decompress(inputfile, unzipped)

    # This job handles the line range [counter, ending). When total == -1 the
    # range simply runs to EOF (matching the original min(stop, len(file))).
    ending = stop if total == -1 else min(stop, total)

    ### step 2
    ## Giving a different directory name (chromosome no-counter) for each individuals job
    ndir = 'chr{}n-{}/'.format(c, counter)

    print("== Processing {} from line {} to {}".format(unzipped, counter, stop), flush=True)

    columndata = readfile(columfile)[0].rstrip('\n').split('\t')

    start_data = 9  # where the real data start, the first 0|1, 1|1, 1|0 or 0|0
    # position of the last element (normally equals to len(data[0].split(' '))
    #end_data = 2504
    end_data = len(columndata) - start_data
    print("== Number of columns {}".format(end_data), flush=True)

    # columns.txt may name only some of the VCF's samples, in any order, so
    # each name's genotype column is looked up in the VCF's #CHROM line, the
    # header line that starts with '#CHROM' and a tab. That line is read from
    # the start of the file, since this job's line range may begin after the
    # header. A name that appears twice takes its first column.
    header = None
    with open(inputfile) as f:
        for line in f:
            if not line.startswith('#'):
                break
            if line.startswith('#CHROM\t'):
                header = line.rstrip('\n').split('\t')
                break
    if header is None:
        sys.exit("Error: {} has no #CHROM line before its first data line".format(inputfile))
    sample_columns = {}
    for j in range(start_data, len(header)):
        sample_columns.setdefault(header[j], j)
    names = columndata[start_data:]
    missing = [name for name in names if name not in sample_columns]
    if missing:
        listed = ', '.join(missing[:10])
        if len(missing) > 10:
            listed += ' and {} more'.format(len(missing) - 10)
        sys.exit("Error: the #CHROM line of {} lacks {} of the names in {}: {}".format(
            inputfile, len(missing), columfile, listed))
    columns = [sample_columns[name] for name in names]
    os.makedirs(ndir, exist_ok=True)

    # Stream the input VCF over this job's line range [counter, ending), filling
    # per-individual output buffers in a single pass. Each line is read, split
    # once, used to append its row to the matching individuals' buffers, then
    # discarded. Memory stays proportional to the (small) output rather than to
    # the whole VCF, which lets many jobs run in parallel without exhausting RAM.
    tic_fill = time.perf_counter()
    buffers = [[] for _ in range(end_data)]
    n_lines = 0
    n_skipped = 0
    with open(inputfile) as f:
        for line in itertools.islice(f, counter, ending):
            if line.startswith('#'):
                continue
            fields = line.rstrip('\n').split('\t')
            try:
                # The global allele frequency is the INFO key AF; flags without '=' are ignored
                info = dict(e.split('=', 1) for e in fields[7].split(';') if '=' in e)
                af_value = info['AF']
                # Keep only the first value if more than one (matches the awk logic)
                af_f = float(af_value.split(',')[0]) if ',' in af_value else float(af_value)
            except (ValueError, IndexError, KeyError):
                n_skipped += 1
                continue
            row = "{0}        {1}    {2}    {3}    {4}\n".format(
                fields[1], fields[2], fields[3], fields[4], af_value)
            want = '0' if af_f >= 0.5 else '1'
            for i in range(end_data):
                # We keep the mutation for an individual depending on the allele and AF
                if fields[columns[i]].split('|')[0] == want:
                    buffers[i].append(row)
            n_lines += 1

    print("== Kept {} lines, skipped {} without a readable AF, filled {} individuals in {:0.2f} sec".format(
        n_lines, n_skipped, end_data, time.perf_counter() - tic_fill), flush=True)

    for i in range(0, end_data):
        name = columndata[i + start_data]
        filename = "{}/chr{}.{}".format(ndir, c, name)
        with open(filename, 'w') as f:
            f.write(''.join(buffers[i]))

    outputfile = "chr{}n-{}-{}.tar.gz".format(c, counter, stop)
    print("== Done. Zipping {} files into {}.".format(end_data, outputfile), flush=True)

    # tar -zcf .. /$outputfile .
    compress(outputfile, ndir)

    # Cleaning temporary files
    try:
        shutil.rmtree(ndir)
    except OSError as e:
        print("Error: %s : %s" % (ndir, e.strerror), flush=True)

    print("= Chromosome {} processed in {:0.2f} seconds.".format(c, time.perf_counter() - tic), flush=True)

if __name__ == "__main__":
    inputfile = sys.argv[1]
    c = sys.argv[2]
    counter = sys.argv[3]
    stop = sys.argv[4]
    total = sys.argv[5]
    columfile = 'columns.txt'

    processing(inputfile=inputfile, 
            columfile=columfile, 
            c=c, 
            counter=counter, 
            stop=stop,
            total=total)
