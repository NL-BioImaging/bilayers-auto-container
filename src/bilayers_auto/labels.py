"""Label image outputs: outputs whose bilayers ``subtype`` is ``label``.

The reserved parameter ``output_labels_only`` (see :data:`OUTPUT_LABELS_ONLY`) chooses how they
are written:

* ``True`` (default): only the label images, each a standalone image named with a label hint
  (``<image>_labels.ome.zarr`` unless the tool's name already says ``mask``, ``label``, ...), so the
  Slurm client's import pairs it with its source image (e.g. to make ROIs). OME-Zarr label images
  get NGFF ``image-label`` metadata.
* ``False``: each label image is written into an OME-Zarr copy of the input image it belongs to,
  as ``<image>.ome.zarr/labels/<label name>`` (NGFF labels), so the labels travel with the image.
  The copy is OME-Zarr whatever ``OUTPUT_FORMAT`` says. A label image that cannot be matched to
  one input image, or whose shape differs from it, stays a standalone label image (which an import
  set to take only the labels inside images skips).
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Iterable

from . import conversion

logger = logging.getLogger("bilayers_auto")

OUTPUT_LABELS_ONLY = "output_labels_only"
RESERVED_PARAMS = (OUTPUT_LABELS_ONLY,)

# Name hints the Slurm client's import uses to tell label images from other results
# (biomero-scripts SLURM_Import_Results, ROI_LABEL_NAME_HINTS)
LABEL_NAME_HINTS = ("mask", "label", "segment", "instance", "prediction")


def is_label_output(item: dict) -> bool:
    subtype = item.get("subtype") or []
    if isinstance(subtype, str):
        subtype = [subtype]
    return item.get("type") == "image" and "label" in subtype


# --- NGFF metadata ------------------------------------------------------------

def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def ngff_version(store: Path) -> str:
    """The OME-Zarr (NGFF) version of an image store: ``0.4`` (zarr v2) or ``0.5``/``0.6`` (zarr v3)."""
    if (store / "zarr.json").exists():
        ome = _read_json(store / "zarr.json").get("attributes", {}).get("ome", {})
        return str(ome.get("version", "0.5"))
    multiscales = _read_json(store / ".zattrs").get("multiscales") or [{}]
    return str(multiscales[0].get("version", "0.4"))


def _attrs(group: Path) -> tuple[dict, dict]:
    """(document, NGFF attributes) of a group: ``.zattrs`` for zarr v2, ``zarr.json``'s ``attributes.ome`` for v3."""
    if (group / "zarr.json").exists():
        document = _read_json(group / "zarr.json")
        return document, document.setdefault("attributes", {}).setdefault("ome", {})
    document = _read_json(group / ".zattrs")
    return document, document


def _save_attrs(group: Path, document: dict) -> None:
    _write_json(group / ("zarr.json" if (group / "zarr.json").exists() else ".zattrs"), document)


def mark_label_image(store: Path, source: str | None = None) -> None:
    """Add NGFF ``image-label`` metadata to an OME-Zarr image store."""
    document, ome = _attrs(store)
    label = dict(ome.get("image-label") or {})
    if ngff_version(store) == "0.4":
        label.setdefault("version", "0.4")
    if source:
        label["source"] = {"image": source}
    ome["image-label"] = label
    _save_attrs(store, document)


def _axis_sizes(store: Path) -> dict[str, int]:
    """Size of each axis of the full-resolution array, by axis name."""
    _, ome = _attrs(store)
    multiscale = (ome.get("multiscales") or [{}])[0]
    axes = [axis["name"] if isinstance(axis, dict) else axis for axis in multiscale.get("axes", [])]
    array = store / multiscale.get("datasets", [{}])[0].get("path", "0")
    meta = _read_json(array / "zarr.json") or _read_json(array / ".zarray")
    return dict(zip(axes, meta.get("shape", [])))


def _axis_names(multiscale: dict) -> list[str]:
    return [axis["name"] if isinstance(axis, dict) else axis for axis in multiscale.get("axes", [])]


def _transforms(dataset: dict) -> dict[str, dict]:
    return {transform["type"]: transform for transform in dataset.get("coordinateTransformations", [])}


def _match_image_scale(image: Path, label: Path) -> None:
    """Give a label image the pixel sizes, origin and units of the image it labels: a label image
    converted from the tool's output may have none (scale 1), and NGFF viewers place it by them."""
    _, image_ome = _attrs(image)
    document, label_ome = _attrs(label)
    image_ms, label_ms = image_ome["multiscales"][0], label_ome["multiscales"][0]
    image_axes = _axis_names(image_ms)
    level0 = _transforms(image_ms["datasets"][0])
    scale = dict(zip(image_axes, level0.get("scale", {}).get("scale", [])))
    origin = dict(zip(image_axes, level0.get("translation", {}).get("translation", [])))
    axes = _axis_names(label_ms)
    first = _transforms(label_ms["datasets"][0])
    base = first.get("scale", {}).get("scale") or [1] * len(axes)
    base_shift = first.get("translation", {}).get("translation") or [0] * len(axes)
    # pixel size per axis: the image's, else the label's own (axes the image does not have)
    factor = [scale[axis] / reference if axis in scale and reference else 1 for axis, reference in zip(axes, base)]
    for dataset in label_ms["datasets"]:
        transforms = _transforms(dataset)
        if "scale" in transforms:  # the image's pixel size times the label level's own downsampling
            transforms["scale"]["scale"] = [value * f for value, f in zip(transforms["scale"]["scale"], factor)]
        # the image's origin plus the label level's own offset (half a pixel per downsampling), rescaled
        shift = transforms.get("translation", {}).get("translation") or [0] * len(axes)
        translation = [origin.get(axis, 0) + (value - reference) * f
                       for axis, value, reference, f in zip(axes, shift, base_shift, factor)]
        if "translation" in transforms:
            transforms["translation"]["translation"] = translation
        elif any(translation):
            dataset["coordinateTransformations"].append({"type": "translation", "translation": translation})
    units = {axis["name"]: axis["unit"] for axis in image_ms.get("axes", []) if isinstance(axis, dict) and "unit" in axis}
    label_ms["axes"] = [{**axis, "unit": units[axis["name"]]} if isinstance(axis, dict) and axis.get("name") in units
                        else axis for axis in label_ms.get("axes", [])]
    _save_attrs(label, document)


# what biomero-converter writes into every store it makes besides the image: its own RO-Crate,
# which the output's crate does not describe inside an image's labels/, and the OME-XML and
# acquisition metadata of the file it converted (the tool's label TIFF), which NGFF labels do not use
CONVERTER_EXTRAS = ("ro-crate-metadata.json", "ro-crate-preview.html", "ro-crate-preview_files",
                    "OME", "acquisition-metadata.yaml")


def _add_to_labels_group(image: Path, name: str) -> None:
    labels = image / "labels"
    labels.mkdir(exist_ok=True)
    if (image / "zarr.json").exists():
        document = _read_json(labels / "zarr.json") or {"zarr_format": 3, "node_type": "group", "attributes": {}}
        ome = document.setdefault("attributes", {}).setdefault("ome", {})
        ome.setdefault("version", ngff_version(image))
        _write_json(labels / "zarr.json", document)
    else:
        if not (labels / ".zgroup").exists():
            _write_json(labels / ".zgroup", {"zarr_format": 2})
        document = _read_json(labels / ".zattrs")
        ome = document
        _write_json(labels / ".zattrs", document)
    names = list(ome.get("labels", []))
    if name not in names:
        names.append(name)
    ome["labels"] = names
    _save_attrs(labels, document)


# --- the two modes ------------------------------------------------------------

def _source_image(label: Path, sources: Iterable[Path]) -> Path | None:
    """The input image a label image belongs to: the longest input name its name starts with; else,
    for a tool that renamed its output (e.g. ``a_Nuclei`` -> ``a_Cells``), the one input whose name
    without its last ``_`` part (``a_``) the label's name starts with."""
    sources = list(sources)
    stem = conversion.image_stem(label)
    matches = [source for source in sources if stem.startswith(conversion.image_stem(source))]
    if matches:
        return max(matches, key=lambda source: len(conversion.image_stem(source)))
    renamed = [source for source in sources if (base := conversion.image_stem(source).rpartition("_")[0])
               and stem.startswith(base + "_")]
    return renamed[0] if len(renamed) == 1 else None


def _with_hint(label: Path, source: Path | None) -> Path:
    """Rename a label image to ``<name>_labels<suffix>`` unless its name already has a label hint."""
    stem = conversion.image_stem(label)
    common = os.path.commonprefix([stem, conversion.image_stem(source)]) if source else ""
    distinguishing = stem[len(common):]
    if any(hint in distinguishing.lower() for hint in LABEL_NAME_HINTS):
        return label
    renamed = label.with_name(f"{stem}_labels{label.name[len(stem):]}")
    if renamed.exists():
        logger.warning("Not renaming label image %s: %s exists", label.name, renamed.name)
        return label
    logger.info("Label image %s -> %s", label.name, renamed.name)
    label.rename(renamed)
    return renamed


def _standalone(label: Path, source: Path | None) -> Path:
    label = _with_hint(label, source)
    if conversion.image_format(label) == conversion.ZARR:
        mark_label_image(label)
    return label


def _image_copy(source: Path, staging: Path, zarr_format: str | None) -> Path | None:
    """An OME-Zarr copy of an input image, made in ``staging`` (not the output folder, where a label
    image may have the input's name); None when the source holds more than one image."""
    if conversion.image_format(source) == conversion.ZARR:
        dest = staging / source.name
        shutil.copytree(source, dest)
        return dest
    written = conversion.convert(source, staging / conversion.image_stem(source), conversion.ZARR, zarr_format)
    if len(written) != 1:
        for path in written:
            shutil.rmtree(path, ignore_errors=True)
        return None
    return written[0]


def _into_image(label: Path, image: Path) -> bool:
    """Move a label image into ``image/labels/<name>``; False (label left as is) when it does not fit."""
    fmt = conversion.CONVERTER_ZARR_FORMATS.get(ngff_version(image), "omezarr04")
    with tempfile.TemporaryDirectory(prefix=".label-", dir=label.parent) as tmp:
        store = label
        if conversion.image_format(label) != conversion.ZARR or ngff_version(label) != ngff_version(image):
            store = conversion.convert(label, Path(tmp), conversion.ZARR, fmt)[0]
        # compare the axes other than c, leaving out singleton ones (a missing axis has size 1)
        image_axes = {axis: size for axis, size in _axis_sizes(image).items() if axis != "c" and size != 1}
        label_axes = _axis_sizes(store)
        channels = label_axes.pop("c", 1)
        label_axes = {axis: size for axis, size in label_axes.items() if size != 1}
        if channels != 1 or label_axes != image_axes:
            logger.warning("Label image %s (%s) does not fit image %s (%s): kept as a standalone label image "
                           "(an import of only the labels inside images skips it)",
                           label.name, label_axes, image.name, image_axes)
            return False
        name = conversion.image_stem(label)
        dest = image / "labels" / name
        if dest.exists():
            raise FileExistsError(f"{dest} already exists")
        _add_to_labels_group(image, name)
        shutil.move(str(store), str(dest))
        for extra in CONVERTER_EXTRAS:
            path = dest / extra
            shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
        mark_label_image(dest, source="../../")
        _match_image_scale(image, dest)
    if label.exists():
        shutil.rmtree(label) if label.is_dir() else label.unlink()
    logger.info("Label image %s -> %s/labels/%s", label.name, image.name, name)
    return True


def finalize_labels(folder: Path, sources: Iterable[Path], labels_only: bool = True,
                    zarr_format: str | None = None) -> list[Path]:
    """Write the label images in ``folder`` as the ``output_labels_only`` mode says (see the module).

    ``sources`` are the input images (original files or stores) the labels were made from.
    Returns the images now in ``folder``.
    """
    sources = list(sources)
    labels = conversion.find_images(folder)
    if labels_only:
        return [_standalone(label, _source_image(label, sources)) for label in labels]
    standalone, copies, labelled = [], {}, set()
    staging = Path(tempfile.mkdtemp(prefix=".images-", dir=folder))
    try:
        for label in labels:
            source = _source_image(label, sources)
            if source is not None and source not in copies:
                copies[source] = _image_copy(source, staging, zarr_format)
            image = copies.get(source)
            if image is None:
                logger.warning("No single input image found for label image %s: kept as a standalone label image "
                               "(an import of only the labels inside images skips it)", label.name)
            if image is None or not _into_image(label, image):
                standalone.append((label, source))
            else:
                labelled.add(image)
        # the label images left are standalone; rename them first, they may have an input image's name
        written = [_standalone(label, source) for label, source in standalone]
        for image in copies.values():
            if image not in labelled:
                continue  # an image copy without labels is not written: it would be imported as a new image
            dest = folder / image.name
            if dest.exists():
                raise FileExistsError(f"{dest} already exists: cannot write the image copy with its labels")
            shutil.move(str(image), str(dest))
            written.append(dest)
        return written
    finally:
        shutil.rmtree(staging, ignore_errors=True)


__all__ = ["OUTPUT_LABELS_ONLY", "RESERVED_PARAMS", "LABEL_NAME_HINTS", "is_label_output", "finalize_labels",
           "mark_label_image", "ngff_version"]
