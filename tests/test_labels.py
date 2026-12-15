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
    # the image copy got no labels, so it is not written (it would be imported as a new image)
    assert [path.name for path in find_images(out)] == ["blobs_mask.tif"]


def test_label_without_input_image_stays_standalone(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    (folder / "other.tif").write_bytes(b"")
    assert [path.name for path in finalize_labels(folder, [tmp_path / "blobs.tif"], labels_only=False)] == ["other_labels.tif"]


def test_reserved_parameter_never_reaches_the_tool(spec, config_path, zarr_folder):
    """True emits a checkbox flag, so this fails if output_labels_only leaks into the command or ctx.params."""
    spec.parsed["parameters"]["output_labels_only"] = dict(LABELS_PARAM)
    seen = {}

    def tool(ctx):
        seen.update(params=dict(ctx.params), command=ctx.command(), values=dict(ctx.tool_values().params))
        (ctx.outputs["segmented_images"] / "x.txt").write_text("x")

    data_path = zarr_folder.parents[1]
    argv = slurm_argv(config_path, data_path, min_diameter=1, max_diameter=50) + ["--output_labels_only=True"]
    assert run(argv, spec=spec, tool=tool, ro_crate=False) == 0
    assert "output_labels_only" not in seen["params"] and "output_labels_only" not in seen["values"]
    assert not any("output_labels_only" in arg for arg in seen["command"])


def test_tool_changes_to_params_are_kept(spec, config_path, zarr_folder):
    """A tool (e.g. a Fractal prepare hook) may set ctx.params; the RO-Crate records the value it set."""
    def tool(ctx):
        ctx.params["min_diameter"] = 7.0
        (ctx.outputs["segmented_images"] / "x.txt").write_text(str(ctx.params["min_diameter"]))

    data_path = zarr_folder.parents[1]
    argv = slurm_argv(config_path, data_path, min_diameter=1, max_diameter=50)
    assert run(argv, spec=spec, tool=tool) == 0
    out = data_path / "data" / "out"
    assert (out / "x.txt").read_text() == "7.0"
    assert "min_diameter: 7.0" in (out / "parameters.yaml").read_text()


def test_label_named_like_its_input(spec, config_path, zarr_folder, monkeypatch):
    """A label image with the input's own name (blobs.tif -> blobs.ome.zarr with OUTPUT_FORMAT=zarr) goes
    into the copy of that input, which has the same name."""
    import numpy as np
    import tifffile

    monkeypatch.setenv("OUTPUT_FORMAT", "zarr")

    def tool(ctx):
        mask = np.zeros((64, 64), dtype=np.uint16)
        mask[10:20, 10:20] = 1
        tifffile.imwrite(ctx.outputs["segmented_images"] / "blobs.tif", mask)

    data_path = zarr_folder.parents[1]
    argv = slurm_argv(config_path, data_path, min_diameter=1, max_diameter=50)
    assert run(argv, spec=spec, tool=tool, output_labels_only=False, ro_crate=False) == 0
    out = data_path / "data" / "out"
    assert [path.name for path in find_images(out)] == ["blobs.ome.zarr"]
    assert _attrs(out / "blobs.ome.zarr" / "labels")["labels"] == ["blobs"]


@pytest.mark.parametrize("version", ["omezarr04", "omezarr05"])
def test_ngff_versions(spec, config_path, tiff_folder, tmp_path, monkeypatch, version):
    """image-label metadata as each NGFF version has it: with its own version in 0.4 (zarr v2),
    under attributes.ome in 0.5 (zarr v3); the labels group lists the label."""
    monkeypatch.setenv("OMEZARR_VERSION", version)
    out = tmp_path / "out"
    assert run(["--folder", str(tiff_folder), "--save_dir", str(out)], spec=spec, output_labels_only=False) == 0
    image = out / "blobs.ome.zarr"
    label = image / "labels" / "blobs_output"
    if version == "omezarr04":
        assert (label / ".zattrs").exists() and _attrs(label)["image-label"]["version"] == "0.4"
        assert (image / "labels" / ".zgroup").exists()
    else:
        assert (label / "zarr.json").exists() and "version" not in _attrs(label)["image-label"]
        assert json.loads((image / "labels" / "zarr.json").read_text())["node_type"] == "group"
        assert ngff_version(image) == "0.5"
    assert _attrs(image / "labels")["labels"] == ["blobs_output"]


def test_hint_counts_only_beyond_the_input_name(tmp_path):
    """An input called mask_img: its label mask_img_out.tif has no hint of its own, so it is renamed."""
    folder = tmp_path / "out"
    folder.mkdir()
    (folder / "mask_img_out.tif").write_bytes(b"")
    assert [p.name for p in finalize_labels(folder, [tmp_path / "mask_img.tif"])] == ["mask_img_out_labels.tif"]


def test_longest_matching_input_wins():
    from bilayers_auto.labels import _source_image
    from pathlib import Path

    sources = [Path("img1.ome.zarr"), Path("img10.ome.zarr")]
    assert _source_image(Path("img10_mask.tif"), sources) == Path("img10.ome.zarr")
    assert _source_image(Path("img1_mask.tif"), sources) == Path("img1.ome.zarr")


def test_folder_shared_with_other_images_is_left_alone(spec, tiff_folder, tmp_path):
    """A folder also holding a non-label image output is not treated as label images."""
    spec.parsed["outputs"]["probabilities"] = {**spec.outputs["segmented_images"], "name": "probabilities",
                                               "subtype": ["grayscale"]}
    out = tmp_path / "out"
    assert run(["--folder", str(tiff_folder), "--save_dir", str(out)], spec=spec, ro_crate=False) == 0
    assert [path.name for path in find_images(out)] == ["blobs_output.tiff"]


def test_label_in_copy_gets_the_image_pixel_size(spec, config_path, zarr_folder):
    """A label image converted from the tool's TIFF (no pixel size) gets the image's pixel sizes and units,
    and none of the converter's own RO-Crate files."""
    import numpy as np
    import tifffile

    image = zarr_folder / "blobs.ome.zarr"
    document = json.loads((image / ".zattrs").read_text())
    multiscale = document["multiscales"][0]
    names = [axis["name"] for axis in multiscale["axes"]]
    for axis in multiscale["axes"]:
        if axis["name"] in "yx":
            axis["unit"] = "micrometer"
    for level, dataset in enumerate(multiscale["datasets"]):
        for transform in dataset["coordinateTransformations"]:
            if transform["type"] == "scale":
                transform["scale"] = [0.5 * 2 ** level if name in "yx" else value
                                      for name, value in zip(names, transform["scale"])]
        # a stage position as the image's origin, plus each level's own half-pixel offset
        dataset["coordinateTransformations"] = [t for t in dataset["coordinateTransformations"]
                                                if t["type"] != "translation"]
        dataset["coordinateTransformations"].append(
            {"type": "translation", "translation": [{"y": 100.0, "x": 200.0}.get(name, 0.0)
                                                    + (0.25 * (2 ** level - 1) if name in "yx" else 0.0)
                                                    for name in names]})
    (image / ".zattrs").write_text(json.dumps(document))

    def tool(ctx):
        mask = np.zeros((64, 64), dtype=np.uint16)
        mask[10:20, 10:20] = 1
        tifffile.imwrite(ctx.outputs["segmented_images"] / "blobs_mask.tif", mask)

    data_path = zarr_folder.parents[1]
    argv = slurm_argv(config_path, data_path, min_diameter=1, max_diameter=50)
    assert run(argv, spec=spec, tool=tool, output_labels_only=False, ro_crate=False) == 0
    label = data_path / "data" / "out" / "blobs.ome.zarr" / "labels" / "blobs_mask"
    label_ms = _attrs(label)["multiscales"][0]
    axes = [axis["name"] for axis in label_ms["axes"]]
    scale0 = next(t for t in label_ms["datasets"][0]["coordinateTransformations"] if t["type"] == "scale")["scale"]
    assert dict(zip(axes, scale0))["x"] == 0.5 and dict(zip(axes, scale0))["y"] == 0.5
    if len(label_ms["datasets"]) > 1:
        scale1 = next(t for t in label_ms["datasets"][1]["coordinateTransformations"] if t["type"] == "scale")["scale"]
        assert dict(zip(axes, scale1))["x"] == 1.0
    assert {axis["name"]: axis.get("unit") for axis in label_ms["axes"]}["x"] == "micrometer"

    def translation(level):
        transforms = label_ms["datasets"][level]["coordinateTransformations"]
        found = [t for t in transforms if t["type"] == "translation"]
        return dict(zip(axes, found[0]["translation"])) if found else None

    assert translation(0)["y"] == 100.0 and translation(0)["x"] == 200.0  # added: the label had none
    if len(label_ms["datasets"]) > 1:  # each level keeps its own offset (half the pixel-size growth)
        assert translation(1)["x"] == pytest.approx(200.25)
    extras = ("ro-crate-metadata.json", "ro-crate-preview.html", "ro-crate-preview_files", "OME",
              "acquisition-metadata.yaml")  # what biomero-converter writes besides the image
    assert not [extra for extra in extras if (label / extra).exists()]


def test_renamed_label_matches_its_input():
    """A tool that renames its output (CellExpansion: a_Nuclei -> a_Cells) still finds the input."""
    from pathlib import Path

    from bilayers_auto.labels import _source_image

    sources = [Path("a_Nuclei.tif"), Path("b_Nuclei.tif")]
    assert _source_image(Path("a_Cells.tif"), sources) == Path("a_Nuclei.tif")
    assert _source_image(Path("c_Cells.tif"), sources) is None
    assert _source_image(Path("a_Cells.tif"), [Path("a_Nuclei.tif"), Path("a_Other.tif")]) is None  # ambiguous
