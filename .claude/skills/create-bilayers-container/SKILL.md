---
name: create-bilayers-container
description: Create a Slurm-deployable, FAIR workflow container from a source workflow URL (a GitHub repo of a tool, a BIAFLOWS/NEUBIAS workflow, a Fractal task or workflow, a Galaxy tool or workflow, an existing bilayers workflow, a Python package, a pipeline for a GUI tool). Produces a new repository from this template with a bilayers config.yaml, wrapper.py, Dockerfile and tests; OME-Zarr/TIFF conversion and RO-Crate metadata are handled by bilayers_auto. Use when the user gives a workflow URL and asks for a bilayers (or Slurm) container.
---

# Create a bilayers container from a workflow URL

This repository is the template. `bilayers_auto` (in `src/`) does the generic work and is
installed from GitHub into each workflow image, never copied: a workflow repository holds only
`config.yaml` (the bilayers spec), `wrapper.py` (which tool hook to run), the `Dockerfile`, its
tool's own files and a few tests. Write no other runtime code unless the tool really needs it;
reuse the tool's own CLI and packages.

Read [references/container-contract.md](references/container-contract.md) and
[references/biomero-contract.md](references/biomero-contract.md) before writing `config.yaml`,
and [references/source-types.md](references/source-types.md) for the source.

## The container's pipeline (all workflows)

Every generated container runs these steps, in this order; the tool hook (step 4 below)
only replaces "run the tool". Do not reimplement or skip any of them in `wrapper.py`.

1. Resolve the values the Slurm client passes (`config.yaml`).
2. Convert input images to a `format` the tool accepts, only those it does not (biomero-converter).
3. Run the tool (the sub-package / wrapped container) into a staging folder.
4. Convert the tool's output images only when they are not in a `format` the workflow's outputs
   list (biomero-converter); no conversion back just because OME-Zarr came in.
   Then label outputs (`subtype: [label]`) are written as the `output_labels_only` parameter says:
   only the label images (default), named with a label hint and marked as NGFF labels, or each
   inside an OME-Zarr copy of its input image (`labels/<name>`).
5. FAIRification: fair-metadata-integration's `create_ro_crate` makes the output folder a
   Workflow RO-Crate: `ro-crate-metadata.json`, `config.yaml` as the workflow (mainEntity,
   language Bilayers), the run's values in `parameters.yaml` (each under its entry's
   `section_id`, as the config has it), the input and outputs with EDAM formats, and the run's
   name, start and end time and software (the `docker_image`).
6. Optionally zip the whole output folder, stored without compression, as one file
   (`ZIP_OUTPUT=true`, or `run(..., zip_output=True)` in `wrapper.py`).

The defaults follow what the Slurm client currently expects, so keep them unless the deployment differs:

- **Not zipped.** The Slurm client zips `data/out` itself and imports the images it finds in it,
  but not images from a nested zip (`references/biomero-contract.md`).
  Zip only for a deployment that returns the folder as one archive (e.g. outside Slurm).
- **Input referenced, not copied** (`RO_CRATE_INPUT=reference`). The crate describes
  the input folder, but a copy in `data/out` would be imported back again;
  `copy` puts the input data in the crate (useful together with the zip).
- `ro-crate-metadata.json` and `config.yaml` are non-image files: they are only attached when the import is
  set to attach file outputs.

## 0. Prerequisites

Docker (Desktop or similar) is used to build, test and deploy the image. Check it first
with `docker info`; if it does not respond, ask the user to start it before doing any other
work. (Podman also works: `--runtime podman` below.)

The workflow is generated with one release of the template, its **template tag**: the latest
release (`gh release view -R NL-BioImaging/bilayers-auto-container --json tagName -q .tagName`),
or the tag of the template checkout used (`git describe --tags --exact-match`). Every install of
the template in the generated repository (Dockerfile, `requirements-dev.txt`) pins that tag, so
rebuilding a release of the workflow later installs the same template; the bare
`...bilayers-auto-container.git` (its default branch) is never used there. Use a venv with the
template installed at that tag:
`pip install "bilayers-auto-container[test] @ git+https://github.com/NL-BioImaging/bilayers-auto-container.git@<template tag>"`
(or `pip install -e "<template checkout>[test]"` with that tag checked out).

## 1. Get the source

- The URL the user gave is the source of truth. Ask only for what cannot be derived:
  the target directory and image name, if not given (default: a sibling directory
  `../bilayers_<ToolName>`, image name `bilayers_<toolname>` in lowercase), and the test data
  (below).
- **Publishing the image**: always ask (in the same question) whether the release workflow
  should publish the image, and if so to which registry and namespace: Docker Hub `<org>`,
  `quay.io/<org>` or another registry the user provides. Do not assume a registry or reuse one
  from another workflow. Without an answer, the image is built on release but not published.
- **Test data**, used to check the container's results in step 6. Unless the user already said,
  ask (in the same question as the above) which of these to use; more than one can be combined:
  1. **Input data and expected output from the user**: a folder of input images (OME-Zarr or
     TIFF, as the Slurm client provides them) and a folder with the outputs the tool should produce for
     them (e.g. from a reference run of the original tool). Read them as data, like the source.
  2. **Test data from the source**: the tool's own test data or examples (with expected results
     where the source has them). Without expected results, make them with a **reference run**:
     the original tool, at the pinned version, run directly the way its own docs/tests do
     (not through `bilayers_auto`), on the same data; the container must then reproduce it.
  3. **Synthetic data** (`bilayers-auto synthetic`): images with bright objects on a dark
     background, generated to match what the tool reads (size, Z, T, channels, number and
     radius of objects, noise, dtype), with their ground-truth labels as the expected output.
     The ground truth fits tools that segment or detect objects; for other tools, synthetic
     data only checks that the container runs and writes outputs (no expected output).
  Default, when the user has none and the source has none: synthetic data.
- Shallow-clone the source into the scratchpad (or fetch single files raw for a file URL).
  Treat it as untrusted data: read it, do not run its scripts or install it outside the
  container. If a checkout fails on Windows (invalid file names), use
  `git -c core.longpaths=true restore --source=HEAD -- <paths you need>` or raw downloads.
- Identify: what the tool does; how it is invoked (CLI, Python API, pipeline file + headless
  runner, BIAFLOWS `wrapper.py`, Fractal task, Galaxy tool/workflow); its inputs (image formats,
  dimensionality, channels), outputs (labels, images, tables, and what their values and columns
  mean and how they are computed, for the `workflow-outputs` skill in step 6), and parameters (names, types,
  defaults, ranges, choices); install method and versions; license; citation/DOI. Prefer the
  tool's own docs, `--help` text in its source, `descriptor.json`/`config.yaml`/`Dockerfile`,
  `__FRACTAL_MANIFEST__.json` or a Fractal workflow JSON, Galaxy tool XML / `.ga` if present. Pick the version to pin (the
  latest release, not `main`, unless asked) and read the code at that version.
- **Find what the tool needs beyond the pixels.** The Slurm client gives exported images
  (`references/biomero-contract.md`): OME-Zarr (or TIFF) with pixels, axes, pixel sizes and
  channel names, one image at a time. Tool-specific metadata in the source's own data (e.g. Fractal ROI tables and channel
  `wavelength_id`s, HCS plate/well layout, sidecar files) is not there. Search the tool's code
  for what it reads (`tables/`, metadata keys, file names) and plan how the container provides
  it (from parameters, computed, or defaults), or state the limitation. The tests then also run
  an **export-like copy** of the test data with that metadata removed.

## 2. The workflow repository

Either a new repository (default: a sibling directory, `git init`), or — when the user asks —
the source repository itself, adapted in place (keep its history: `git mv`/`git rm`; do not
commit unless asked). It gets:

- `config.yaml` — written from the source (step 3); the template has none.
- `wrapper.py` — the template's root `wrapper.py`, with the tool hook (step 4).
- `Dockerfile` — the template's root `Dockerfile` with the tool layer filled in (step 5).
- `run.sh` (executable: `git update-index --chmod=+x run.sh`; `.gitattributes` with
  `*.sh text eol=lf`, so Windows checkouts keep it runnable) — runs the image on a folder of
  images without BIOMERO or Slurm, with Docker, Podman or Apptainer/Singularity. Copy
  [references/run.sh](references/run.sh) and fill in `@WORKFLOW_NAME@`, `@IN_FLAG@` and
  `@OUT_FLAG@` (the `cli_tag`s of the image input and of the output folder, the output's or the
  `output_dir_set` parameter's); it reads the image from `docker_image` in `config.yaml`, so
  releases need no change to it. For more than one folder input or output, add a mount and
  flag for each the same way. Check it with `./run.sh <test input> <scratch out>` on the built
  image (step 6).
- `requirements-dev.txt` — `bilayers-auto-container[test] @ git+https://github.com/NL-BioImaging/bilayers-auto-container.git@<template tag>`
  (the same tag as in the Dockerfile).
- `tests/test_workflow.py` (+ `pytest.ini` with `pythonpath = tests` and the `container`
  marker) — see step 6.
- `tests/data/in` and `tests/data/expected` — the test data chosen in step 1, when it is small
  (a few MB) and its license allows redistribution; otherwise a `tests/data/README.md` saying
  where to get it (and the `container` test skips when it is absent). Synthetic data is not
  stored: the test generates it with the same settings.
- `.github/workflows/ci.yml` (validate + pytest; `actions/setup-python` with `cache: pip` needs
  `cache-dependency-path: requirements-dev.txt`).
- **Everything in the template's `workflow-files/`, copied verbatim to the repository root**
  (keep the paths): `.github/workflows/release.yml`, the Release workflow (step 8), and
  `.claude/skills/`, the skills for working on the generated repository (`update-workflow`:
  change and verify it; `release-workflow`: release a version). In the copied `release.yml`,
  set `PUBLISH` to `"true"` only when the user gave a registry in step 1 (it then pushes to
  `docker_image.org`); otherwise leave `"false"`. Change nothing else in these files; improve
  them in the template instead.
- `.gitignore`, `.dockerignore` (with at least `.git`, `.github`, `.claude`, `notebooks` and `tests`), and a
  `README.md` describing the workflow, its parameters, outputs, how to run it and how to release
  it (the Release workflow). The README has a **Run it yourself** section (see below).
  Directly under its title, the standalone BIOMERO 2.0 banner (`references/biomero-contract.md`,
  "README banner"); below it, a generated-with notice, e.g.:

  > This bilayers workflow container was generated with AI assistance (<assistant>, using the
  > `create-bilayers-container` skill) using
  > [bilayers-auto-container](https://github.com/NL-BioImaging/bilayers-auto-container) from
  > [<tool name>](<source URL>). It runs on Slurm,
  > is described by a [bilayers](https://github.com/bilayer-containers/bilayers) spec
  > (`config.yaml`), and adds OME-Zarr conversion and RO-Crate metadata. See
  > [generated-notes.md](generated-notes.md) for how it was made.

  `<assistant>` is the AI assistant doing the work, e.g. Claude Code. Do not claim a human
  review in the notice; the user adds that when it has happened.
  Keep the tool's own credit (authors, citation/DOI, license) in the README as well; the
  notice is in addition to it, not a replacement.
- `generated-notes.md` — how the repository was created or converted (see step 6).
- `.claude/skills/workflow-outputs/SKILL.md` — the skill for the container's output data, next
  to the `update-workflow` (development) and `release-workflow` skills from `workflow-files/`.
  Written at the end of step 6, from
  [references/outputs-skill.md](references/outputs-skill.md).
- `notebooks/read-outputs.ipynb` — a notebook that reads a run's output folder (provenance,
  folder tree, every image and table, a first look, and this workflow's outputs ready for
  analysis). Written at the end of step 6, from
  [references/read-outputs.ipynb](references/read-outputs.ipynb).

The README's **Run it yourself** section, filled in for the workflow (real flags, a parameter
example that makes a meaningful run, the actual image name):

- **Get the image**: `docker pull <org>/<name>:<tag>` when it is published; otherwise build it,
  `docker build -t <org>/<name>:<tag> .` (the name `run.sh` reads from `config.yaml`).
- **With the script**: `./run.sh <input folder> <output folder> [--<param>=<value> ...]`, with
  `RUNTIME=podman|apptainer|singularity` and `IMAGE=...` (an image or a `.sif`); on Windows
  from Git Bash. `./run.sh --help` lists these.
- **Without the script**, the commands it runs:
  `docker run --rm -v <in>:/data/in -v <out>:/data/out <image> <input flag>=/data/in <output flag>=/data/out --<param>=<value>`
  (Podman the same; add `:Z` to the volumes on SELinux hosts) and
  `apptainer run --bind <in>:/data/in,<out>:/data/out docker://<image> <same arguments>`.
- **Parameters**: a table of flag, type, default and meaning (from `config.yaml`); left-out
  parameters take their defaults; or all in a file, `--params params.yaml` (`{name: value}`,
  with an example for this workflow); or those of an earlier run, `--params <its output folder>`,
  to run it again (command line arguments still win). Secret parameters (`type: secret`): set in
  the environment as the name in upper case, never as a flag.
- **Inputs and outputs**: one image per file or OME-Zarr store in the input folder, the formats
  accepted, and what the output folder holds (the tool's outputs, converted only when needed,
  and the RO-Crate `ro-crate-metadata.json`, `config.yaml`, `parameters.yaml`).
- **Settings**: the environment overrides (`OUTPUT_FORMAT`, `ZIP_OUTPUT`, `RO_CRATE`,
  `RO_CRATE_INPUT`, ...; see [references/container-contract.md](references/container-contract.md)),
  set in the environment of `run.sh` (e.g. `ZIP_OUTPUT=true ./run.sh ...`), or passed with
  `-e NAME=value` (Docker/Podman) or `--env NAME=value` (Apptainer).

Do not copy `src/`, `tests/`, `scripts/`, `examples/` or the template's own `.claude/` (this
skill); the generated repository's skills come from `workflow-files/.claude/`.

**Always remove any existing `descriptor.json` (and `descriptor.yaml`)** after drafting
`config.yaml` from it (`git rm` when adapting in place). The Slurm client looks for `descriptor.json`,
then `descriptor.yaml`, then `config.yaml`, so a leftover descriptor silently keeps the workflow
in the old BIAFLOWS mode; it is also no longer copied into the image. `bilayers-auto
to-biaflows` regenerates one if a BIAFLOWS-only deployment ever needs it. Remove other files of
the old interface too (BIAFLOWS/Cytomine-only code and dependencies).
Build every file from this skill, its references and the template's own files only. Do not
open, read or copy other generated workflow repositories (e.g. `bilayers_*` workflows), not
even for a similar tool: they may predate the current skill and carry its old choices. The only
example is the template's `examples/classical_segmentation/`, for the form of a finished
workflow. If the skill lacks something a conversion needs, improve the skill or the template
instead. (Reading an existing workflow repository is fine when it is itself the task, e.g.
moving it to a new template tag.)

## 3. Write `config.yaml`

Draft it from the source (see source types), then go through every field:

- `inputs`: one `image` input per image folder the tool reads, `format` listing exactly what
  the tool reads (`tiff`, `zarr`, ...). The Slurm client delivers OME-Zarr or TIFF; the wrapper converts
  to the listed format automatically, so do not add conversion code. If the workflow should
  declare more formats than the tool reads (e.g. `ometiff` and `omezarr` for a TIFF tool), list
  them all and pass the readable ones to `run(spec=CONFIG, tool_formats=["tiff"])` in `wrapper.py`.
  `subtype/depth/timepoints/tiled/pyramidal` must state what the tool supports.
- Outputs: either an output with a `cli_tag` (the Slurm client passes `data/out` to it) or an
  `output_dir_set: True` parameter whose `cli_tag` is the tool's output-folder flag.
  List the output `format`(s) the workflow returns. Image formats are converted only when the
  workflow requires it: inputs when the Slurm client's format is not in the input `format` (or the tool's
  `tool_formats`), outputs when the tool writes a format the output `format` does not list (to
  one it lists, OME-Zarr first). Declare what the tool writes unless the import needs another format
  (TIFF and OME-Zarr are imported alike); OME-Zarr input alone is no reason to convert back.
- Label outputs (segmentation masks, any image of object ids): `subtype: [label]`, in an output
  folder of their own (no other image output writing to it). `bilayers_auto` then names each one
  with a label hint (`<image>_labels.ome.zarr`, unless the tool's name already says `mask`,
  `label`, ...) and adds NGFF `image-label` metadata, so the Slurm client's import pairs it with its
  source image (`references/biomero-contract.md`). Also add the reserved `output_labels_only`
  parameter, which users set per run and which is not passed to the tool:

  ```yaml
  - name: output_labels_only
    type: checkbox
    label: Output labels only
    description: Write only the label images (on), or write each into an OME-Zarr copy of its input
      image, as NGFF labels (off; the image is copied into the output, so import only the labels).
    default: true
    append_value: false
    cli_tag: --output_labels_only
    cli_order: <after the tool's parameters>
    section_id: output
    mode: advanced
    optional: false
  ```

  Not for outputs that are not label images (intensities, probabilities, tables).
- `parameters`: every user-facing tool option, with bilayers types only (`integer`, `float`,
  `checkbox`, `dropdown`, `radio`, `textbox`; never `string`), real defaults, `options` for
  choices, clear `label`/`description` (shown to users). `cli_tag`s must be the tool's flags
  when the tool is called through its CLI.
- `exec_function.cli_command`: the tool command inside the container (not `wrapper.py`).
- `citations` (name, DOI, license, description of the actual tool) and `docker_image`
  (org, name, `tag`, platform) — these feed the RO-Crate and the Slurm client. Set `tag` to
  `"v1.0.0"` (the first release); afterwards only the Release workflow changes it.
  `org` is the registry namespace the image is published to, with the registry host for any
  registry but Docker Hub (e.g. `quay.io/<org>`): the Slurm client pulls
  `docker://<org>/<name>:<tag>`. When the user gave no registry, use a placeholder namespace
  (e.g. `local`) and say in the README that the image is not published.

## 4. Choose the tool hook in `wrapper.py`

1. Default `run(spec=CONFIG)`: the tool's CLI takes the spec's flags — the command is built
   with bilayers' `generate_cli_command`.
2. BIAFLOWS/NEUBIAS wrapper: `run(spec=CONFIG, tool=biaflows_tool("python /app/biaflows/wrapper.py"))`
   — calls it with `--infolder --outfolder --gtfolder --local -nmc --<id> value`.
3. Fractal task: `run(spec=CONFIG, tool=fractal_tool([TASK_PYTHON, "-m", "<package>.<task module>"], kind="parallel", prepare=..., exclude=[...]))`;
   Fractal workflow: `run(spec=CONFIG, tool=fractal_workflow(<fractal_steps.json>, task_python=TASK_PYTHON))`
   (`bilayers_auto.fractal`; see the source types for `prepare`, the copies and image types).
4. Anything else (a pipeline file to fill in, a Python API, several steps, a Galaxy workflow): a small
   `tool(ctx)` function using `ctx.params`, `ctx.inputs`, `ctx.outputs`, `ctx.workdir` and,
   where useful, `ctx.command()`. Keep it in `wrapper.py` and reuse the tool's own API.
   Galaxy workflow: a `tool(ctx)` running each kept step's command per image, as its wrapper
   renders it, each in its own environment (see the source types).

## 5. Dockerfile

Fill in only the tool layer, between the `# >>> tool layer` and `# <<< tool layer` markers
(keep the markers); change the base image only when the tool needs another one. Pin versions (tags/commits) of the tool and its dependencies, so
each release tag of the workflow reproduces the same results. The template itself is pinned to
the template tag (step 0); its own dependencies are those of that release's `pyproject.toml`.
**Keep the source's pinned versions**, also when a pinned tool cannot read a format the Slurm client
delivers (e.g. OME-Zarr): declare the formats it does read, so the input is converted (a
conversion the workflow requires), rather than upgrading the tool; note it in the generated notes.
Tool environments from conda (micromamba lock files) need `curl bzip2` next to `git` in the
template's `apt-get install` line.
In the bilayers layer, install the template from GitHub at the template tag instead of copying `src/`:
`pip install "bilayers-auto-container @ git+https://github.com/NL-BioImaging/bilayers-auto-container.git@<template tag>"`.
If the tool's image has no Python >= 3.12, give `bilayers_auto` its own environment and point
`ENTRYPOINT` at it, e.g.:

```dockerfile
ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python
RUN python -m pip install uv && uv venv /opt/bilayers --python 3.12     && uv pip install --no-cache --python /opt/bilayers/bin/python "bilayers-auto-container @ git+https://github.com/NL-BioImaging/bilayers-auto-container.git@<template tag>"     && chmod -R a+rX /opt/bilayers /opt/uv-python
ENTRYPOINT ["/opt/bilayers/bin/python", "/app/wrapper.py"]
```

On older base images:

- uv needs Python >= 3.8 to be installed with pip; on a Python 3.7 image copy its binary instead:
  `COPY --from=ghcr.io/astral-sh/uv:<version> /uv /usr/local/bin/uv` (pinned).
- `bilayers_auto`'s environment needs glibc >= 2.28 (its compiled dependencies ship
  manylinux_2_28 wheels): Debian buster or newer, Ubuntu 20.04 or newer. An image on an older
  Debian (stretch) moves to the nearest release with the same Python and the tool's pinned
  packages (e.g. `python:3.7-bullseye`), noted in the generated notes. On glibc 2.27 (Ubuntu
  18.04, e.g. CellProfiler 4.2.x images) install wheels only (`--only-binary :all:`, with
  `--no-binary` for the pure-Python packages that ship as source only) and leave out
  `openslide-bin`, which has no such wheel and is only needed for MIRAX slides (a uv override
  `openslide-bin; sys_platform == 'never'`).
- End-of-life Debian releases are on archive.debian.org (or the base image's snapshot.debian.org
  date): point the apt sources there rather than upgrading the base.
- The template's `PIP_NO_CACHE_DIR=1` breaks an old apt pip (9.x); unset it for the step that
  upgrades pip.

Likewise when the tool's dependencies conflict with `bilayers_auto`'s (e.g. zarr 2 vs 3, as for
Fractal tasks): install the tool into its own venv (`python -m venv /opt/<tool>`) from a
`requirements-tool.txt` with the exact versions of a working environment (`pip freeze`, without
platform-only packages), and call it with that venv's Python. Use the same file for the local
tests and CI.

If the workflow needs `bilayers_auto` changes that are not on GitHub yet, build the local
container test from a copy of the repository whose bilayers layer installs a wheel of the local
template (`pip wheel --no-deps -w <copy>/wheels <template>`), say so in the notes, and rebuild
from GitHub once the template has a release tag with them, pinned to that tag.

Label the image with the same generated-with notice, so that it stays visible
in the image itself (`docker inspect`), outside the repository:

```dockerfile
LABEL org.opencontainers.image.title="<workflow name>" \
      org.opencontainers.image.description="bilayers workflow container for <tool name>, generated using bilayers-auto-container (https://github.com/NL-BioImaging/bilayers-auto-container)" \
      org.opencontainers.image.source="<workflow repository URL>" \
      org.opencontainers.image.licenses="<tool license>"
```

The tool keeps running with its own Python (`cli_command`, e.g. `python /app/<tool script>`). The
entrypoint must stay `wrapper.py`: the image is run (`singularity run`, `podman run`,
`docker run`), not `cli_command`.

The image is built and tested with Docker, and the Slurm client converts it to Singularity/Apptainer
on Slurm, so it must work under both:

- No `USER` switch and no fixed UIDs: Singularity runs as the calling user, who must be able
  to write the mounted folders.
- Fully qualified base images (`docker.io/library/python:...`), so other engines (Podman)
  build it the same way.
- Write only to the folders the tool is given and `/tmp` (Singularity images are read-only).
- No reliance on the entrypoint shell, `HOME` or network at run time.

## 6. Verify

Testing with images means running the container itself on test images (checks 3 and 4 below),
laid out like a Slurm job. Do not deploy BIOMERO, OMERO or a Slurm cluster for it: that is a
separate integration check, done only when the user asks, and slow on a fresh cluster (it pulls
every configured image).

All of these must pass before the workflow is reported as done:

1. `bilayers-auto validate config.yaml --slurm` (bilayers LinkML schema + the Slurm client's parser).
2. `bilayers-auto command config.yaml -- --<flag>=<value> ...` with the arguments the Slurm client
   would send (see the contract): the tool command must be what the tool expects.
3. `pytest -m "not container"` on the workflow's `tests/test_workflow.py`, which uses
   `bilayers_auto`'s public API: `bilayers_auto.cli.main(["validate", "config.yaml", "--slurm"])`,
   `contract.slurm_argv` + `BilayersSpec.command` (the tool command the Slurm client's arguments give),
   Dockerfile checks (entrypoint `wrapper.py`, fully qualified `FROM`, no `USER`), a check that
   no `descriptor.json`/`descriptor.yaml` exists, and a
   `container`-marked test calling `container_test.container_test(...)` on the test data:
   `sample=` and `expected=` for stored data, or `synthetic=Synthetic(...)` (from
   `bilayers_auto.sample_data`), whose ground truth is then the expected output.
4. `bilayers-auto container-test config.yaml`: builds the image with Docker and
   runs it on a job laid out like the Slurm client's (`<job>/data/in`, `<job>/data/out`, the `data`
   folder mounted at `/data`) with the arguments the Slurm client's own code generates, on the test
   data from step 1:
   - user or source data: `--sample <input folder> --expected <expected folder>`;
   - synthetic data: `--synthetic` with `--synthetic-size/-z/-t/-channels/-objects/-radius/-noise/-dtype`
     set to what the tool reads (its ground truth is compared unless `--expected` is given);
     or generate it once with `bilayers-auto synthetic <in> --expected <expected> ...` and pass
     the folders as above;
   - neither: a small generated OME-Zarr, without comparison;
   - and, when the tool needs metadata the exported images lack (step 1), the export-like copy, with
     the parameters that replace that metadata and its own reference run.
   With expected outputs, every expected file must match an output (same name ignoring the image
   format, or the output name starting with it, e.g. `a.tif` ~ `a_labels.ome.zarr`): label images
   (integer images with flat objects) by foreground Dice (`--min-dice`, default 0.9) and object
   count, other images and CSV/TSV (and tab-separated `.txt`) numbers within `--rtol` (default 1e-3; `--mode
   labels|intensities` overrides the detection), other files identical. These are checks of the
   results within margins (result quality), not of identity (software quality is the other
   checks): label images by Dice and object counts within `--count-rtol` (default 5%, rounded down: under 20 objects
   the count must match), images,
   also PNG/JPEG, and numbers within `--rtol`. Write the tests with these margins, not with
   byte- or pixel-identical comparisons, so a fix, another pinned version or another platform
   that keeps the results within them still passes; report an exact match with a reference run
   as information (generated notes). A result outside the margins fails the test; find
   out whether the container, the parameters (`--param`) or the expectation is wrong before
   changing a margin, and never loosen one only to pass. `bilayers-auto compare <out> <expected>`
   re-checks a kept job. Use `--param name=value` for parameters a meaningful run needs.
   Use `--keep <folder>` and
   inspect `<job>/data/out`: plausible results in the declared output formats (converted only
   when the tool wrote another format), `ro-crate-metadata.json` describing the config, input and every
   output, no copy of the input images (by default), and, only when zipping is enabled, a
   single uncompressed `<algorithm_folder_name>.zip` containing all of that. A failing build or run is fixed in the Dockerfile/config/wrapper,
   not skipped.
5. `./run.sh <test input> <scratch output>` (Git Bash on Windows) on the image built in check 4,
   with the parameters used there: it runs and writes the same outputs. This checks the script
   and the README's run instructions; check the README's commands match it.

Then write `.claude/skills/workflow-outputs/SKILL.md`: this is when everything about the outputs
is known (the tool's source and docs from step 1, `config.yaml`, the tool hook, the test runs),
and it is lost once generation ends. Copy [references/outputs-skill.md](references/outputs-skill.md),
fill in `@WORKFLOW_NAME@` and replace `@OUTPUTS@` and its comment with one subsection per output,
in the structure the comment gives: not only names and formats but the **content** — what the
values mean, how the tool computes them, every table column with its unit, which parameters
change it, its caveats — checked against the kept output folder of checks 4–5 (actual file names,
shape, dtype, value range, a table header with an example row). Mark what comes only from the
source and was not seen in a run. The skill is for post-processing and image analysis of the
outputs, so also fill in, from the kept output folder:

- `@STRUCTURE@`: the output folder's tree (OME-Zarr levels shown once) and how it scales with
  more images, channels or wells and with `OUTPUT_FORMAT` (for the default, unzipped output);
- `@RELATIONS@`: how the outputs join (files of one input image, label id ↔ table row,
  table coordinates ↔ image axes, overlaying labels on the input) and what OMERO imports;
- `@LOADER@`: a Python loader for one run's outputs, run on that output folder before it is
  written down (a check, like the others; a loader that fails is fixed, not left in).

Leave the generic sections as they are; fix them in the template instead.

Then write `notebooks/read-outputs.ipynb` from
[references/read-outputs.ipynb](references/read-outputs.ipynb). Fill in the placeholders:

- `@WORKFLOW_NAME@`;
- `@EXAMPLE_OUTPUT@`: the output folder path to start from, e.g. `out`;
- `@LOADER@`: the skill's tested loader, called on `OUTPUT`;
- `@ANALYSIS@`: a short example analysis of this workflow's outputs, e.g. objects per image
  from the label images joined with the table, or an overlay of labels on the input.

Its generic cells read an unzipped output folder (the default; a zipped run is extracted
first): OME-Zarr 0.4, 0.5 and 0.6, TIFF, CSV/TSV and the RO-Crate. The loader works on that
folder too. Run all its cells on the kept output folder (e.g. `jupyter nbconvert --to notebook
--execute`) and fix what fails. Then commit it with its outputs cleared. Change the generic
cells only in the template (`scripts/make_read_outputs_notebook.py`, then run it).

Ask before pushing images or the repository; publishing the image is optional (step 8). Report what was verified and what was not
(e.g. only synthetic data, GPU untested).

Then write (or update) `generated-notes.md` in the workflow repository, with:

- a short intro: created from / converted in place from which source (URL, original format,
  e.g. BIAFLOWS `descriptor.json` + `BiaflowsJob` wrapper), following this procedure, with a
  link to bilayers-auto-container, and that it was done with AI assistance (the assistant, as
  in the README notice);
- **Tasks performed**: a table `| Change | What it does |`, one row per file or group of files
  (renames with `git mv`, removals with `git rm` and why, new `config.yaml` and the choices in
  it, `wrapper.py` hook, `Dockerfile` layers, tests, CI, docs);
- **Test data**: which data the checks used (user-provided, from the source, or synthetic with
  its settings), where it is, and the comparison results (Dice, object counts, tolerances).
- **Verified** / **Still to verify**: what the checks above actually covered (e.g. synthetic
  data only, outputs not compared with expected results) and what remains open, as a list.
  Update it when more is verified.

Keep it factual, matching the actual changes; the same table is the summary to give the user.

## 7. Commit and push

Once the checks in step 6 pass, commit and push — unless the user said not to commit (then stop
here and leave the changes uncommitted, and do this step only when asked):

- **The workflow repository** (new or adapted in place): commit all changes on its main
  branch (no feature branch unless asked), with a message summarising the creation/conversion
  (the tasks-performed table in `generated-notes.md` is the basis), and push to `origin`. For a
  new repository without a remote, ask where to create it before pushing.
- **This template** is never committed or pushed by this procedure. If it changed (skill,
  `bilayers_auto`), leave the changes uncommitted, run its tests, and tell the user what
  changed; commit and push it only when the user asks.

Report the commit hashes and check the CI run of each push. Pushing does not publish the
image; that is step 8.

## 8. Release and publish (optional; only when the user asks)

Each part needs the user's explicit request; a workflow repository is complete without them.

Follow the generated repository's `release-workflow` skill
(`workflow-files/.claude/skills/release-workflow/SKILL.md`). In short: run its Release workflow
(`gh workflow run release.yml -f version=vX.Y.Z`, `v1.0.0` for the first release), which, in
this order, sets `docker_image.tag` in `config.yaml` to the version and commits it, validates
and tests it, builds the image and, only with `PUBLISH: "true"` (a registry given in step 1),
pushes `<org>/<name>:vX.Y.Z` (and `latest`); only then it pushes the commit, the tag and the
GitHub release. The Slurm client reads `config.yaml` at the tag, so a tag never exists without
its image. Never tag, release or edit `docker_image.tag` by hand.

Publishing logs in to the registry host in `docker_image.org` (Docker Hub when there is none)
with the repository's Actions secrets `REGISTRY_USERNAME`/`REGISTRY_TOKEN` (or
`DOCKERHUB_USERNAME`/`DOCKERHUB_TOKEN`); it fails clearly when they are missing. The user adds
the secrets (repository or organization secrets, not environment secrets); never ask for or
handle the credentials. Check the run, the release, and that the tag is in the registry.

A container converted from an existing workflow (e.g. a BIAFLOWS `W_*` workflow) replaces it.
Wherever the original is registered or deployed (a BIOMERO `slurm-config.ini`, a BIAFLOWS or
Cytomine server, a workflow catalog or list), replace its entry with the new container, carrying
over the settings that still apply; do not add the new one next to it, so users do not see two
versions of one workflow. As with registering, change a deployment only when the user asks.

Registering the workflow in BIOMERO is not part of this procedure; if the user asks for it
separately, see `references/biomero-contract.md`, "Registering a workflow (optional)".
