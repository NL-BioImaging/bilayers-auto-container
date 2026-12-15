"""Outputs with ``subtype: label``: only labels (default), or labels inside a copy of the input image."""
import json

import pytest

from bilayers_auto import BilayersSpec, run
from bilayers_auto.conversion import find_images
from bilayers_auto.labels import LABEL_NAME_HINTS, finalize_labels, ngff_version
from conftest import slurm_argv

LABELS_PARAM = {"name": "output_labels_only", "type": "checkbox", "label": "Output labels only",
                "description": "Only the label images, or the labels inside a copy of the input image",
                "default": True, "append_value": False, "cli_tag": "--output_labels_only", "cli_order": 9, "section_id": "output",
                "mode": "beginner", "optional": False}


@pytest.fixture
def spec(config_path, python_cli_command):
    spec = BilayersSpec(config_path)
    spec.parsed["exec_function"]["cli_command"] = python_cli_command
    return spec


def _attrs(store):
    if (store / "zarr.json").exists():
        return json.loads((store / "zarr.json").read_text())["attributes"]["ome"]
    return json.loads((store / ".zattrs").read_text())


def test_labels_only_are_named_and_marked(spec, config_path, zarr_folder, monkeypatch):
    """Default: the label images alone, named with a label hint, with NGFF image-label metadata."""
    monkeypatch.setenv("OUTPUT_FORMAT", "zarr")
    data_path = zarr_folder.parents[1]
    argv = slurm_argv(config_path, data_path, min_diameter=1, max_diameter=50)
    assert run(argv, spec=spec, ro_crate=False) == 0
    out = data_path / "data" / "out"
    assert [path.name for path in find_images(out)] == ["blobs_output_labels.ome.zarr"]
    assert "image-label" in _attrs(out / "blobs_output_labels.ome.zarr")


def test_name_with_a_hint_is_kept(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    (folder / "blobs_cp_masks.tif").write_bytes(b"")
    (folder / "blobs.tif").write_bytes(b"")  # the tool's labels under the input's own name
    sources = [tmp_path / "in" / "blobs.ome.zarr"]
    assert sorted(path.name for path in finalize_labels(folder, sources)) == ["blobs_cp_masks.tif", "blobs_labels.tif"]
    assert "mask" in LABEL_NAME_HINTS


@pytest.mark.parametrize("input_kind", ["zarr", "tiff"])
def test_labels_inside_a_copy_of_the_input(spec, config_path, tmp_path, tiff_folder, zarr_folder, input_kind):
    """output_labels_only=False (a parameter of the run): the labels go into an OME-Zarr copy of their
    input image, as NGFF labels; the parameter is not passed to the tool."""
    spec.parsed["parameters"]["output_labels_only"] = dict(LABELS_PARAM)
    if input_kind == "tiff":
        data_path = tmp_path / "job"
        (data_path / "data").mkdir(parents=True)
        tiff_folder.rename(data_path / "data" / "in")
    else:
        data_path = zarr_folder.parents[1]
    seen = {}

    def tool(ctx):
        seen.update(params=dict(ctx.params), command=ctx.command())
        from bilayers_auto.runner import run_command
        run_command(ctx)

    argv = slurm_argv(config_path, data_path, min_diameter=1, max_diameter=50) + ["--output_labels_only=False"]
    assert run(argv, spec=spec, tool=tool) == 0
    assert "output_labels_only" not in seen["params"]
    assert not any("output_labels_only" in arg for arg in seen["command"])
    out = data_path / "data" / "out"
    assert [path.name for path in find_images(out)] == ["blobs.ome.zarr"]
    image = out / "blobs.ome.zarr"
    assert _attrs(image / "labels")["labels"] == ["blobs_output"]
    label = image / "labels" / "blobs_output"
    assert _attrs(label)["image-label"]["source"] == {"image": "../../"}
    assert ngff_version(label) == ngff_version(image)
    if input_kind == "zarr":  # the input store itself, copied
        assert _attrs(image).get("omero") == _attrs(zarr_folder / "blobs.ome.zarr").get("omero")
    crate = json.loads((out / "ro-crate-metadata.json").read_text())
    assert any(entity["@id"].rstrip("/") == "blobs.ome.zarr" for entity in crate["@graph"])
    parameters = (out / "parameters.yaml").read_text()
    assert "output_labels_only: false" in parameters


def test_label_that_does_not_fit_stays_standalone(spec, config_path, zarr_folder):
    """A label image with another shape than its input image is kept as a standalone label image."""
    import numpy as np
    import tifffile

    def tool(ctx):
        tifffile.imwrite(ctx.outputs["segmented_images"] / "blobs_mask.tif", np.ones((32, 32), dtype=np.uint16))

    data_path = zarr_folder.parents[1]
    argv = slurm_argv(config_path, data_path, min_diameter=1, max_diameter=50)
    assert run(argv, spec=spec, tool=tool, output_labels_only=False, ro_crate=False) == 0
    out = data_path / "data" / "out"
    assert sorted(path.name for path in find_images(out)) == ["blobs.ome.zarr", "blobs_mask.tif"]
    assert not (out / "blobs.ome.zarr" / "labels").exists()


def test_label_without_input_image_stays_standalone(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    (folder / "other.tif").write_bytes(b"")
    assert [path.name for path in finalize_labels(folder, [tmp_path / "blobs.tif"], labels_only=False)] == ["other_labels.tif"]
