# The container contract

What a container built from this template takes and produces, independent of who runs it.
How BIOMERO calls it and what OMERO does with the results: [biomero-contract.md](biomero-contract.md).

## Arguments

The image **entrypoint** (`wrapper.py`) gets the `config.yaml` values as arguments:

- `<cli_tag>=<folder>` for each folder-type input (`image`, `file`, `array`, `measurement`,
  `executable`), normally `/data/in`;
- `<cli_tag>=<folder>` for each output with a `cli_tag`, and for each parameter with
  `output_dir_set: true`, normally `/data/out`;
- `<cli_tag>=<value>` for every other parameter, booleans as `True`/`False`; parameters left
  out take their spec defaults.

Also accepted: bilayers-UI style, BIAFLOWS style (`--infolder --outfolder --gtfolder --local
-nmc --<id> <value>`) and `--params params.yaml` (`{name: value}`), or `--params <folder>` with an
earlier run's output folder (its `parameters.yaml`), to run again with its values.

A `secret` parameter is never passed as an argument: the tool reads it from the environment
variable named as the parameter in upper case (ending in `_TOKEN`, `_KEY`, `_SECRET` or `_PASSWORD`).

Inputs are single images (OME-Zarr or TIFF) in the input folder, one image per file or store.
The run must write at least one file to the output folder.

## What the wrapper does with them

`bilayers_auto.run`:

1. Parses the arguments against the spec; validates choices, numbers and required values.
2. For each `image` input whose files are not in the input's `format` list (or in `tool_formats`,
   when the workflow accepts more formats than the tool reads), converts them (biomero-converter)
   into a staging folder next to the output folder.
3. Runs the tool into a staging folder.
4. Converts output images only when required (`OUTPUT_FORMAT`: `auto` converts images
   in a format the output `format` does not list, to one it lists, OME-Zarr first; `zarr`/`tiff`
   force a format; `keep` never converts).
5. Label outputs (outputs with `subtype: [label]`, in a folder of their own): with
   `output_labels_only` true (default) only the label images, each renamed to
   `<name>_labels<suffix>` unless its name already has a label hint (`mask`, `label`, `segment`,
   `instance`, `prediction`) and, for OME-Zarr, given NGFF `image-label` metadata; with false,
   each label image is written into an OME-Zarr copy of the input image whose name it starts with
   (or, for a tool that renamed it, e.g. `a_Nuclei` -> `a_Cells`, the one input sharing its name
   up to the last `_`), as `<image>.zarr/labels/<label name>` (converted to that image's OME-Zarr
   version, with the image's pixel sizes, origin and units); a label image with no single matching
   input, or with another shape, stays standalone, and an image copy that gets no labels is not
   written. The copy is OME-Zarr
   whatever `OUTPUT_FORMAT` says. Set by the spec's `output_labels_only` parameter (a reserved
   name: never passed to the tool), whose run value or default then wins; only workflows without
   it use `OUTPUT_LABELS_ONLY` (or `run(output_labels_only=...)`).
6. FAIRification: `create_ro_crate` (fair-metadata-integration) writes the Workflow RO-Crate
   into the output folder: `ro-crate-metadata.json`, the config, the run's values
   (`parameters.yaml`, by the config's sections) and the outputs; the input is
   described in it (`RO_CRATE_INPUT=reference`, default) or copied (`copy`).
7. With `ZIP_OUTPUT=true` (default `false`): replaces the contents of the output folder by
   `<algorithm_folder_name>.zip`, stored (no compression).

The defaults (no zip, input referenced rather than copied) suit a caller that imports every
image it finds in the output folder; see [biomero-contract.md](biomero-contract.md).

## Settings

Environment overrides: `CONVERT_INPUTS`, `TOOL_FORMATS`, `OUTPUT_FORMAT`, `OMEZARR_VERSION`,
`RO_CRATE`, `RO_CRATE_INPUT`, `ZIP_OUTPUT`, `OUTPUT_LABELS_ONLY`, `WORKDIR` (see `src/bilayers_auto/runner.py`).

## Running it with Docker

Only the entrypoint arguments matter. Lay out a job folder with `data/in` and `data/out` and
mount `data`, so staging stays on the host disk:

```
docker run --rm -v <job>/data:/data <image> --<input tag>=/data/in --<output tag>=/data/out --<param>=<value>
docker run --rm -v <job>/data:/data <image> --params /data/params.yaml
```

Podman takes the same arguments (add `:Z` to the volume on SELinux hosts).
`bilayers-auto container-test` builds the image and runs it this way. Each workflow repository's
`run.sh` (from [run.sh](run.sh)) does it for any input and output folder, with Docker, Podman or
Apptainer/Singularity, staging in a temporary folder (`WORKDIR`).
