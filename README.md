# 1000genome-workflow

HyperFlow port of the Pegasus 1000genome workflow for identifying mutational overlaps using data from the 1000 Genomes Project.

## Overview

This workflow analyzes genetic variation data from the 1000 Genomes Project to identify mutational overlaps across populations. It processes VCF files for multiple chromosomes through a series of analysis steps including individual processing, sifting, mutation overlap detection, and frequency calculation.

```mermaid
flowchart LR
    subgraph Input
        VCF["VCF Files<br/>(variants)"]
        ANN["Annotations<br/>(SIFT scores)"]
        POP["Population<br/>files"]
    end

    subgraph Workflow["HyperFlow Workflow"]
        IND["individuals<br/>×N parallel"]
        MRG["merge"]
        SFT["sifting"]
        MUT["mutation_overlap<br/>×7 populations"]
        FRQ["frequency<br/>×7 populations"]
    end

    subgraph Output
        TAR["Analysis<br/>results"]
        PLT["Plots"]
    end

    VCF --> IND --> MRG --> MUT & FRQ --> TAR & PLT
    ANN --> SFT --> MUT
    POP --> MUT & FRQ
```

## End-to-End Pipeline

This project implements the **workflow composer agent** which enables a 5-phase pipeline from natural language research questions to executed workflows.
Note that the composer provides plan for phases 3 and 5, but they need to be executed by workflow execution agents on the target system.

```mermaid
flowchart LR
    subgraph Step1["1. INTERPRET"]
        A["Research Question"]
    end

    subgraph Step2["2. PLAN"]
        B["Advisory Plan +<br/>Estimated Workflow"]
    end

    subgraph Step3["3. EXTRACT"]
        C["Data via tabix"]
    end

    subgraph Step4["4. GENERATE"]
        D["workflow.json"]
    end

    subgraph Step5["5. EXECUTE"]
        E["HyperFlow"]
    end

    A --> B --> C --> D --> E

    style A fill:#e1f5fe
    style B fill:#fff9c4
    style C fill:#fff3e0
    style D fill:#e8f5e9
    style E fill:#f3e5f5
```

| Phase | Description |
|-------|-------------|
| **INTERPRET** | Parse natural language research question into structured intent |
| **PLAN** | Create advisory plan with estimated workflow for validation |
| **EXTRACT** | Acquire genomic data via tabix remote extraction |
| **GENERATE** | Create final workflow.json from actual data counts |
| **EXECUTE** | Run workflow with HyperFlow + Docker workers |

See [workflow-composer/README.md](workflow-composer/README.md) for detailed phase documentation.

## Repository Structure

```
1000genome-workflow/
├── workflow-composer/      # Native workflow generator + MCP server (recommended)
├── worker-base-image/      # Base Docker image with analysis scripts
├── worker-image/           # HyperFlow worker image (Kubernetes)
├── workflow-generator/     # Legacy DAG generation (Pegasus-based)
├── data-container/         # Input data + workflow.json (~1.7GB image)
├── tests/integration/      # Integration tests with Docker Compose
├── scripts/                # Utility scripts
└── fargate/                # AWS Fargate-specific components (legacy)
```

## Docker Images

| Image | Description |
|-------|-------------|
| `hyperflowwms/1000genome-worker-base` | Base image with Python analysis scripts |
| `hyperflowwms/1000genome-worker` | HyperFlow worker with job-executor |
| `hyperflowwms/1000genome-generator` | Workflow DAG generator |
| `hyperflowwms/1000genome-mcp` | MCP server for AI integration |
| `hyperflowwms/1000genome-data` | Input data (VCF + annotations, ~1.7GB) |

CI builds the worker images for pull requests that change them, and publishes the images when such a change lands on `main`. It first runs the worker script tests in `worker-base-image/tests/` in a separate job, and builds only when they pass. One version, such as `1.9`, names both images: `VERSION` in `worker-base-image/Makefile`, `VERSION` in `worker-image/Makefile` and the tag in the `FROM` line of `worker-image/Dockerfile` must be equal, or CI fails. `hyperflowwms/1000genome-worker-base` is tagged with that version and with `latest`; `hyperflowwms/1000genome-worker` is tagged with the version and the job executor version, such as `1.9-je1.4.3`, and with `<VERSION>-latest`. The base image carries the label `io.github.hyperflow-wms.worker-base.source`, the git object ids of the committed `Dockerfile` and `scripts/` in `worker-base-image/` that it was built from. CI checks both version tags with `docker buildx imagetools inspect` before it builds anything, and pushes an image only when that check reports its tag not found; any other error, such as a rate limit, fails the job. Each push sends the version tag after the moving one, so a version tag on Docker Hub counts as fully pushed. A missing base is built, and the worker is built on it. A base already on Docker Hub is pulled, and the worker is built on it if the base's label matches the checkout's; otherwise CI fails, so a change to the base's Dockerfile or scripts needs a new version in all three places. A Renovate bump of the job executor in `worker-image/Makefile` makes a new worker tag on the published base.

CI builds `hyperflowwms/1000genome-mcp` for pull requests that change `workflow-composer/`, imports the MCP server in the built image, and publishes the image when such a change lands on `main`, tagged with `VERSION` from `workflow-composer/Makefile` and with `latest`. The import check fails when `mcp` is missing or lacks the API the server uses at import. CI pushes only when `docker manifest inspect` reports that version missing, so a change to the image needs a new `VERSION`; any other error it reports, such as a rate limit, fails the job. The composer's `[mcp]` extra holds `mcp` below 2, because the server uses the decorator API, which mcp 2.x does not provide.

The generator in `workflow-composer/` and the worker scripts in `worker-base-image/scripts/` must count the individuals ranges the same way, so deploy them together. The generator gives each `individuals` task the variants `[start, stop)`, counted from 0 over the VCF's data lines, and the scripts count variants, not file lines, so a VCF's header takes no part of a range. A workflow whose ranges start at 1, such as one generated by `hyperflowwms/1000genome-mcp` 2.5 and earlier or the `workflow.json` in the data image, skips each chromosome's first variant when run with these scripts. This generator with worker scripts that count file lines loses the last variants of each chromosome, as many as the VCF has header lines. `hyperflowwms/1000genome-worker-base` 1.9, and the worker images built on it, carry these scripts, and so go with `hyperflowwms/1000genome-mcp` 2.6 and later.

## Input Data

The workflow requires input data (~1.7GB) including VCF files, annotation files, and population sample lists.

**Note:** Annotation files (~1.2GB) are not stored in the git repository due to size. Use one of the following methods:

### Option 1: Use the data image (recommended)

```bash
# Prepare input data in a local directory
docker run --rm -v $(pwd)/input-data:/mnt/data hyperflowwms/1000genome-data:1.0 sh /prepare_data.sh
```

### Option 2: Download annotation files manually

```bash
cd data-container
./download_annotations.sh    # Downloads ~1.2GB from 1000 Genomes FTP
make image                   # Build data image locally
```

See [data-container/README.md](data-container/README.md) for details.

## Building

```bash
# Build all images
make build-all

# Build individual images
make build-worker-base
make build-worker
make build-generator
make build-mcp
make build-data

# Push all images to Docker Hub
make push-all
```

## Generating Workflows

### Using workflow-composer (recommended)

The `workflow-composer` package generates HyperFlow workflows natively in Python:

```bash
# Install
pip install -e workflow-composer

# Generate workflow from data.csv
workflow-composer generate \
    --data-csv workflow-generator/data.csv \
    --populations-dir workflow-generator/data/populations \
    --parallelism medium \
    --output workflow.json
```

**Parallelism presets:**
| Preset | Jobs per chromosome | Use case |
|--------|---------------------|----------|
| small | 10 | Testing, small regions |
| medium | 50 | Standard analysis |
| large | 250 | Full genome |

See [workflow-composer/README.md](workflow-composer/README.md) for details.

### Using Docker (legacy)

```bash
make generate
```

Or manually:
```bash
cd workflow-generator
docker build -t hyperflowwms/1000genome-generator .
docker run --rm -v $(pwd)/../data:/output hyperflowwms/1000genome-generator \
    sh -c "cd /1000genome-workflow && ./generate_workflow.sh && cp workflow.json /output/"
```

## MCP Server

The MCP server enables AI-assisted workflow generation. See [workflow-composer/README.md](workflow-composer/README.md#mcp-server) for details.

Add to Claude Desktop configuration:
```json
{
  "mcpServers": {
    "1000genome": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "hyperflowwms/1000genome-mcp:2.6"]
    }
  }
}
```

## Integration Tests

Run integration tests to validate the complete pipeline:

```bash
cd tests/integration

# Test with the micro dataset (fast, ~2-3 minutes)
./run-research-tests.sh -y micro

# Test with real 1000 Genomes data via tabix
./run-research-tests.sh --mock-llm -y brca1-gbr
```

See [tests/integration/README.md](tests/integration/README.md) for detailed documentation on the end-to-end workflow execution pipeline.

## License

This project is licensed under the Apache License 2.0 - see the [LICENSE](LICENSE) file for details.

## Acknowledgments

This project is a HyperFlow port of the [Pegasus 1000genome-workflow](https://github.com/pegasus-isi/1000genome-workflow), originally developed by the University of Southern California. The workflow generator and Pegasus DAX libraries are used under the Apache License 2.0.

## References

- [1000 Genomes Project](https://www.internationalgenome.org/)
- [HyperFlow Workflow Management System](https://github.com/hyperflow-wms/hyperflow)
- [Pegasus Workflow Management System](https://pegasus.isi.edu/)
