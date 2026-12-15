"""Container entrypoint logic.

Resolve values, convert inputs, run the tool, convert outputs back, FAIRify the output
folder into a Workflow RO-Crate, and optionally zip it (stored) for the return.

Settings can be passed to :func:`run` or overridden with environment variables:

``CONVERT_INPUTS``  convert input images to a format the spec accepts (default ``true``)
``TOOL_FORMATS``    comma-separated image formats the tool reads, when fewer than the spec's
                    input ``format`` (what the workflow accepts); the others are converted
``OUTPUT_FORMAT``   ``auto`` (convert only output images in a format the spec's output ``format``
                    does not list, to one it lists), ``zarr``, ``tiff`` or ``keep``
``OMEZARR_VERSION`` OME-Zarr version written by conversions (default ``omezarr04``)
``RO_CRATE``        make the output folder a Workflow RO-Crate (default ``true``)
``RO_CRATE_INPUT``  ``reference`` the input in the crate (default) or ``copy`` it into the output folder
``ZIP_OUTPUT``      replace the output folder contents by one uncompressed zip (default ``false``)
``OUTPUT_LABELS_ONLY`` for outputs with ``subtype: label``: only label images (default ``true``), or
                    ``false``: the labels inside an OME-Zarr copy of their input image; a
                    ``output_labels_only`` parameter in the spec sets it per run (see ``labels``)
``WORKDIR``         folder for staging data (default: next to the output folder)

The defaults leave the output unzipped and without a copy of the input: the Slurm client zips
``data/out`` itself and every image found in it is imported.
"""
from __future__ import annotations

import copy
import dataclasses
import logging
import os
import shlex
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

from . import conversion, labels
from .spec import BilayersSpec, RunValues, SpecError, to_bool

logger = logging.getLogger("bilayers_auto")

Tool = Callable[["RunContext"], None]


@dataclass
class RunContext:
    """What a tool function gets: the spec, the resolved values and the folders to use."""

    spec: BilayersSpec
    values: RunValues  # as received; outputs are the final (Slurm job) folders
    inputs: dict[str, Path]  # folders the tool reads (converted copies if needed)
    outputs: dict[str, Path]  # folders the tool writes (staging folders if outputs get converted)
    workdir: Path

    @property
    def params(self) -> dict:
        return self.values.params

    def tool_values(self) -> RunValues:
        """The values with input/output folders replaced by the folders the tool should use."""
        values = copy.deepcopy(self.values)
        replaced = {Path(self.values.outputs[name]): path for name, path in self.outputs.items() if self.values.outputs.get(name)}
        values.inputs.update(self.inputs)
        values.outputs.update(self.outputs)
        for name in self.spec.output_dir_params():
            if values.params.get(name) and Path(values.params[name]) in replaced:
                values.params[name] = str(replaced[Path(values.params[name])])
        return values

    def command(self, cli_command: str | Sequence[str] | None = None) -> list[str]:
        """The tool command line, built from the spec (bilayers' generate_cli_command)."""
        return self.spec.command(self.tool_values(), cli_command)


def run_command(ctx: RunContext) -> None:
    """Default tool: run ``exec_function.cli_command`` with the spec's arguments."""
    argv = ctx.command()
    logger.info("Running: %s", shlex.join(argv))
    subprocess.run(argv, check=True)


# run() setting -> environment variable that overrides it
ENV_SETTINGS = {
    "convert_inputs": "CONVERT_INPUTS",
    "tool_formats": "TOOL_FORMATS",
    "output_format": "OUTPUT_FORMAT",
    "zarr_format": "OMEZARR_VERSION",
    "ro_crate": "RO_CRATE",
    "ro_crate_input": "RO_CRATE_INPUT",
    "zip_output": "ZIP_OUTPUT",
    "output_labels_only": "OUTPUT_LABELS_ONLY",
    "workdir": "WORKDIR",
}


def _setting(name: str, value, default):
    env = os.environ.get(ENV_SETTINGS[name])
    if env is not None:
        return env
    return default if value is None else value


def _formats(value: Sequence[str] | str | None) -> set[str]:
    """Tool formats from a list or a comma-separated string; empty when not set."""
    if isinstance(value, str):
        value = [entry.strip() for entry in value.split(",") if entry.strip()]
    formats = conversion.normalize_formats(value)
    unknown = [entry for entry in value or [] if not conversion.normalize_formats(entry)]
    if unknown:
        raise SpecError(f"tool formats must be zarr/tiff formats, not {unknown}")
    return formats


def run(argv: Sequence[str] | None = None, *, spec: str | Path | BilayersSpec, tool: Tool | None = None,
        convert_inputs: bool | None = None, tool_formats: Sequence[str] | str | None = None,
        output_format: str | None = None, zarr_format: str | None = None,
        ro_crate: bool | None = None, ro_crate_input: str | None = None, zip_output: bool | None = None,
        output_labels_only: bool | None = None, workdir: str | Path | None = None) -> int:
    """Run the workflow; returns the process exit code."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    try:
        spec = spec if isinstance(spec, BilayersSpec) else BilayersSpec(spec)
        values = spec.parse_args(argv)
        logger.info("Values: %s", values.as_dict())
        if tool is None:
            entrypoint = Path(sys.argv[0]).name
            if entrypoint.endswith(".py") and entrypoint in [Path(arg).name for arg in shlex.split(spec.cli_command)]:
                raise SpecError(f"exec_function.cli_command runs {entrypoint} itself; pass tool= to run() instead")
            tool = run_command
        settings = {
            "convert_inputs": to_bool(_setting("convert_inputs", convert_inputs, True)),
            "tool_formats": _formats(_setting("tool_formats", tool_formats, None)),
            "output_format": _setting("output_format", output_format, "auto"),
            "zarr_format": _setting("zarr_format", zarr_format, None),
            "ro_crate": to_bool(_setting("ro_crate", ro_crate, True)),
            "ro_crate_input": _setting("ro_crate_input", ro_crate_input, "reference"),
            "zip_output": to_bool(_setting("zip_output", zip_output, False)),
            "output_labels_only": to_bool(_setting("output_labels_only", output_labels_only, True)),
        }
        # a spec that declares output_labels_only sets it per run: the run's value (or the
        # parameter's default) overrides OUTPUT_LABELS_ONLY and run(output_labels_only=...)
        if values.params.get(labels.OUTPUT_LABELS_ONLY) is not None:
            settings["output_labels_only"] = to_bool(values.params[labels.OUTPUT_LABELS_ONLY])
        if settings["ro_crate_input"] not in ("reference", "copy"):
            raise SpecError(f"RO_CRATE_INPUT must be 'reference' or 'copy', not {settings['ro_crate_input']!r}")
        final_outputs = {name: path for name, path in values.outputs.items() if path is not None}
        default_workdir = (next(iter(final_outputs.values())).resolve().parent if final_outputs else Path.cwd())
        # not a hidden (dot) folder: tools skip those, e.g. CellProfiler's default Images filter
        work = Path(_setting("workdir", workdir, default_workdir)) / f"bilayers-work-{uuid.uuid4().hex[:8]}"
        work.mkdir(parents=True)
        try:
            _run(spec, values, tool, final_outputs, work, settings)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return 0
    except Exception as error:  # noqa: BLE001 - report any failure as a non-zero exit code
        logger.exception("Workflow failed: %s", error)
        return 1


def _run(spec, values, tool, final_outputs, work, settings) -> None:
    tool_inputs, input_formats = {}, set()
    for name in spec.folder_inputs():
        path = values.inputs.get(name)
        if path is None:
            continue
        item = spec.inputs[name]
        accepted = set()
        if settings["convert_inputs"] and item["type"] == "image":
            accepted = conversion.normalize_formats(item.get("format"))
            if settings["tool_formats"]:
                accepted = settings["tool_formats"]
        tool_inputs[name], found = conversion.prepare_input(path, accepted, work / "in" / name, settings["zarr_format"])
        input_formats |= found

    image_outputs = [name for name in final_outputs if spec.outputs[name].get("type") == "image"]
    output_formats = set().union(*(conversion.normalize_formats(spec.outputs[name].get("format")) for name in image_outputs))
    target = conversion.output_target(settings["output_format"], input_formats, output_formats) if image_outputs else None
    allowed = conversion.allowed_outputs(settings["output_format"], output_formats, target)
    # With FAIRification the tool always writes to staging: the RO-Crate is built into the output folder.
    # Without it, the tool writes to the output folder, and images not in an allowed format are converted
    # there afterwards (auto: only when the workflow requires it), or it writes to staging for a forced format.
    fair = settings["ro_crate"] and bool(tool_inputs)
    in_place = settings["output_format"] == "auto"
    staging = {}
    for name, final in final_outputs.items():
        final.mkdir(parents=True, exist_ok=True)
        if fair or (target and name in image_outputs and not in_place):
            staging.setdefault(final, work / "out" / str(len(staging)))
    tool_outputs = {name: staging.get(final, final) for name, final in final_outputs.items()}
    for folder in staging.values():
        folder.mkdir(parents=True, exist_ok=True)

    # the tool gets the values without the parameters bilayers_auto handles itself (output_labels_only);
    # what it sets in ctx.params is kept for the RO-Crate
    tool_params = {name: value for name, value in values.params.items() if name not in labels.RESERVED_PARAMS}
    start_time = datetime.now(timezone.utc)
    tool(RunContext(spec=spec, values=dataclasses.replace(values, params=tool_params), inputs=tool_inputs,
                    outputs=tool_outputs, workdir=work))
    end_time = datetime.now(timezone.utc)
    values.params.update(tool_params)

    if target and in_place:
        for final in dict.fromkeys(final for name, final in final_outputs.items()
                                   if name in image_outputs and final not in staging):
            conversion.convert_in_place(final, target, settings["zarr_format"], allowed)

    input_paths = [values.inputs[name] for name in spec.folder_inputs() if name in tool_inputs]
    label_folders = _label_folders(spec, final_outputs)
    source_images = [image for name in spec.folder_inputs() if name in tool_inputs
                     and spec.inputs[name].get("type") == "image"
                     for image in conversion.find_images(Path(values.inputs[name]))]

    def write_labels(final: Path, results: Path) -> None:
        if final in label_folders and results.is_dir():
            labels.finalize_labels(results, source_images, settings["output_labels_only"], settings["zarr_format"])

    for final in label_folders:
        if final not in staging:
            write_labels(final, final)
    for final, folder in staging.items():
        results = folder
        if target:
            results = work / "results" / folder.name if fair else final
            conversion.finalize_output(folder, results, target, settings["zarr_format"], allowed)
        write_labels(final, results)
        if fair:
            from .fair import run_name, run_parameters, software_of, write_ro_crate

            write_ro_crate(spec.path, input_paths, sorted(results.iterdir()) if results.is_dir() else [], final,
                           copy_inputs=settings["ro_crate_input"] == "copy", parameters=run_parameters(spec, values),
                           run_name=run_name(spec), start_time=start_time, end_time=end_time,
                           software=software_of(spec))

    if settings["zip_output"]:
        from .fair import zip_folder

        for final in dict.fromkeys(final_outputs.values()):
            zip_folder(final, spec.parsed.get("algorithm_folder_name") or "output")


def _label_folders(spec, final_outputs) -> set[Path]:
    """Output folders that hold label images only: those of outputs with ``subtype: label`` that
    no other image output writes to."""
    folders = {}
    for name, final in final_outputs.items():
        item = spec.outputs[name]
        if item.get("type") == "image":
            folders.setdefault(final, []).append(labels.is_label_output(item))
    for final, kinds in folders.items():
        if any(kinds) and not all(kinds):
            logger.warning("%s holds label and other images: its label images are left as the tool wrote them", final)
    return {final for final, kinds in folders.items() if all(kinds)}


__all__ = ["RunContext", "run", "run_command"]
