# Workflow Composer

Transform natural language research questions into executable HyperFlow workflows for the 1000 Genomes Project.

## Quick Start

```bash
pip install -e ".[all]"

# From natural language
g1kwf compose "Compare EUR vs AFR populations in the HLA region"

# From data files
g1kwf generate --data-csv data.csv --populations-dir data/populations -o workflow.json
```

## Pipeline Overview

```mermaid
flowchart LR
    A["Research Question"] --> B["Plan + Estimated Workflow"]
    B --> C["Extract Data"]
    C --> D["Generate Workflow"]
    D --> E["Execute"]

    style A fill:#e1f5fe
    style B fill:#fff9c4
    style C fill:#fff3e0
    style D fill:#e8f5e9
    style E fill:#f3e5f5
```

| Phase | What happens |
|-------|--------------|
| **INTERPRET** | LLM parses research question → `ResearchIntent` |
| **PLAN** | Resolves data sources, estimates costs → advisory plan + estimated workflow |
| **EXTRACT** | Downloads/extracts VCF data via tabix → `data.csv` |
| **GENERATE** | Creates workflow from actual variant counts → `workflow.json` |
| **EXECUTE** | Runs workflow via HyperFlow → output archives |

## Installation

```bash
pip install -e .              # Basic
pip install -e ".[mcp]"       # + MCP server
pip install -e ".[llm]"       # + LLM interpretation
pip install -e ".[all]"       # Everything
```

## CLI Commands

```bash
g1kwf compose "research question"    # Natural language → workflow
g1kwf plan '{"analysis_type":...}'   # Structured intent → plan
g1kwf generate --data-csv ...        # Data files → workflow.json
g1kwf regions                        # List known genomic regions
g1kwf populations                    # List population codes
```

## MCP Server

For Claude Desktop integration:

```bash
# Run locally
python -m workflow_composer.mcp_server

# Or via Docker
docker run -i --rm hyperflowwms/1000genome-mcp:2.6
```

Add to `~/.config/Claude/claude_desktop_config.json`:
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

**Available tools:** `plan_workflow`, `generate_workflow`, `estimate_variants`, `list_known_regions`, `list_populations`

## Task Count Formula

For **C** chromosomes, **P** populations, **J** parallel jobs:

**Total tasks = C × (J + 2 + 2P)**

Example: 10 chromosomes, 7 populations, 250 jobs → 10 × (250 + 2 + 14) = **2,660 tasks**

## Architecture

```
src/workflow_composer/
├── core/                  # Business logic
│   ├── generator.py       # HyperFlow workflow generation
│   ├── planner.py         # Advisory plans + metadata
│   ├── models.py          # Pydantic contracts
│   └── data_resolver.py   # Data source resolution
├── interpretation/        # LLM layer
│   └── llm_interpreter.py # Research question → intent
├── mcp_server.py          # MCP interface
└── cli.py                 # CLI interface
```

## Testing

```bash
pytest tests/ -v
```

---

## Detailed Documentation

### INTERPRET — Parse research question

The researcher asks a question like *"Do European and African populations show different mutation patterns in the HLA region?"*

The LLM extracts:
- **Populations**: EUR, AFR
- **Genomic scope**: HLA region (chr6:28477797-33448354)
- **Analysis type**: population_comparison
- **Variant focus**: all_variants

Output: `ResearchIntent` — a structured contract for downstream phases.

`compose` replaces every region named in the region table (`g1kwf regions`)
with a copy of the table's entry (name, chromosome, coordinates and context)
before it plans. It reports on stderr each region whose coordinates it
changed, and each region not in the table, whose coordinates come from the
LLM unchecked.

`compose` and `plan` build the plan's workflow from
`workflow-generator/data.csv`, which lists the sample files
`ALL.chr<N>.250000.vcf` for chromosomes 1 to 10 from the data image
(`hyperflowwms/1000genome-data`). This workflow is a preview that reads those
files, not the requested regions; a region's coordinates appear only in the
plan's data preparation steps and parameters, and the plan's task and file
counts and its estimated run time describe only the preview. For every
request on chromosomes 1 to 22, both commands write the plan and print a
warning on stderr naming each requested chromosome the file lacks. A request
that names anything else as a chromosome, such as `chr6`, `99`, X or Y, stops
with an error naming each of them, and no plan is written. `extract-data.sh`
with the plan, followed by the `g1kwf generate` command it prints, builds the
workflow that runs.
`extract-data.sh` needs a JSON plan made with `--env local`. `plan` and
`compose --json-only` write JSON, while `compose` without `--json-only` writes
Markdown; plans for `--env aws` and `--env gcp` name `s3://` and `gs://`
sources that the script cannot download.

### PLAN — Estimate costs and generate preliminary workflow

Resolves the abstract request to concrete data sources:

- **Data commands**: Tabix extraction commands or download URLs
- **Transfer estimate**: How many MB will be downloaded
- **Estimated workflow**: Complete HyperFlow DAG based on estimated variant counts

This enables early review before committing to large downloads.

### EXTRACT — Acquire genomic data

Executes data preparation from the plan:

```bash
# Region extraction via tabix
tabix -h "https://ftp.1000genomes.ebi.ac.uk/.../ALL.chr6...vcf.gz" \
  6:28477797-33448354 > ALL.chr6.hla.vcf
```

Produces VCF files + `data.csv` manifest with actual variant counts.

### GENERATE — Create production workflow

Regenerates workflow with exact task boundaries from actual data:

```bash
# Count variants
VARIANTS=$(grep -v '^#' ALL.chr6.hla.vcf | wc -l)

# Create manifest
echo "ALL.chr6.hla.vcf,${VARIANTS},ALL.chr6.hla.annotation.vcf" > data.csv

# Generate (all populations)
g1kwf generate --data-csv data.csv --populations-dir populations/ -o workflow.json

# Generate (specific populations only)
g1kwf generate --data-csv data.csv --populations-dir populations/ --populations EUR,AFR -o workflow.json
```

A run holds at most one region per chromosome. The workflow names its files
by chromosome, so `data.csv` lists at most one VCF file per chromosome;
`g1kwf generate` and the MCP `generate_workflow` tool stop with an error that
names the chromosome and its VCF files when two rows share a chromosome.

Task parallelism can be tuned based on cluster size (vCPUs).

### EXECUTE — Run via HyperFlow

Submit `workflow.json` to HyperFlow for execution on your compute infrastructure (Kubernetes, HPC cluster, or local Docker for testing).

**Workflow stages:**
1. `individuals` — Partition VCF, extract sample columns. Each task covers
   the variants `[start, stop)`, counted from 0 over the VCF's data lines,
   and `individuals_merge` joins the tasks' archives, in the order the
   generator lists them, into `chr{N}n.tar.gz`
2. `sifting` — Filter by SIFT deleteriousness scores
3. `mutation_overlap` — Count shared mutations per population
4. `frequency` — Calculate allele frequencies

**Outputs:** `chr{N}-{POP}.tar.gz`, `chr{N}-{POP}-freq.tar.gz`

### MCP Tools Reference

| Tool | Description |
|------|-------------|
| `plan_workflow` | Generate advisory plan from research parameters |
| `generate_workflow` | Generate HyperFlow JSON from chromosome data |
| `estimate_variants` | Estimate variant count for chromosome/region |
| `list_known_regions` | List genomic regions with coordinates |
| `list_populations` | List population codes with descriptions |

### MCP Resources (Skills)

| Resource | Description |
|----------|-------------|
| `SKILL.md` | Workflow planning guidelines |
| `populations.md` | Population codes |
| `genomic-regions.md` | Known regions |
| `data-sources.md` | Data URLs (AWS, GCP, FTP) |

## License

See repository LICENSE file.
