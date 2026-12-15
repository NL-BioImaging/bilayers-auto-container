import json
import sys
from pathlib import Path

import yaml

from bilayers_auto import BilayersSpec, run, validate_config
from bilayers_auto.biaflows import bilayers_from_descriptor, biaflows_tool, descriptor_from_bilayers
from conftest import DATA, slurm_argv

DESCRIPTOR = json.loads((DATA / "biaflows_descriptor.json").read_text())


def write_config(tmp_path, config) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    return path


def test_bilayers_from_descriptor_is_valid(tmp_path):
    path = write_config(tmp_path, bilayers_from_descriptor(DESCRIPTOR))
    assert validate_config(path) == []
    spec = BilayersSpec(path)
    assert list(spec.parameters) == ["nuclei_diameter_range", "size_smoothing_filter"]
    assert spec.parameters["size_smoothing_filter"]["type"] == "integer"
    assert spec.parsed["docker_image"]["name"] == "w_nucleisegmentation-cellprofiler"


def test_descriptor_round_trip(config_path):
    descriptor = descriptor_from_bilayers(BilayersSpec(config_path))
    assert descriptor["schema-version"] == "cytomine-0.1"
    assert [param["id"] for param in descriptor["inputs"]] == ["threshold_method", "min_diameter", "max_diameter"]
    assert descriptor["inputs"][0]["value-choices"] == ["otsu", "li"]


def test_descriptor_leaves_out_reserved_parameters(config_path):
    """output_labels_only is handled by bilayers_auto: a BIAFLOWS wrapper would refuse it."""
    spec = BilayersSpec(config_path)
    spec.parsed["parameters"]["output_labels_only"] = {"name": "output_labels_only", "type": "checkbox",
                                                       "default": True, "cli_tag": "--output_labels_only"}
    assert "output_labels_only" not in [param["id"] for param in descriptor_from_bilayers(spec)["inputs"]]


def test_descriptor_json_with_tabs_is_read(tmp_path):
    """BIAFLOWS descriptors are often indented with tabs, which YAML refuses."""
    from bilayers_auto.cli import _read_mapping

    path = tmp_path / "descriptor.json"
    path.write_text('{\n\t"name": "x",\n\t"inputs": []\n}', encoding="utf-8")
    assert _read_mapping(str(path)) == {"name": "x", "inputs": []}


def test_biaflows_tool_gets_biaflows_arguments(tmp_path, tiff_folder):
    """A BIAFLOWS wrapper behind a bilayers spec, called by the Slurm client as a bilayers workflow."""
    path = write_config(tmp_path, bilayers_from_descriptor(DESCRIPTOR))
    record = tmp_path / "argv.json"
    fake_wrapper = tmp_path / "wrapper.py"
    fake_wrapper.write_text(
        "import json, os, sys, pathlib\n"
        "descriptor = json.loads(pathlib.Path(sys.argv[sys.argv.index('--descriptor') + 1]).read_text())\n"
        f"pathlib.Path({str(record)!r}).write_text(json.dumps([sys.argv[1:], descriptor, os.environ['HOME']]))\n"
        "out = pathlib.Path(sys.argv[sys.argv.index('--outfolder') + 1])\n"
        "(out / 'result.txt').write_text('done')\n"
    )
    data = tmp_path / "job"
    (data / "data").mkdir(parents=True)
    tiff_folder.rename(data / "data" / "in")
    argv = slurm_argv(path, data, size_smoothing_filter=3)
    assert run(argv, spec=path, tool=biaflows_tool([sys.executable, str(fake_wrapper)]), ro_crate=False) == 0
    received, descriptor, home = json.loads(record.read_text())
    # the descriptor BiaflowsJob types the parameters with, written from the spec, and HOME in the work folder
    assert received[0] == "--descriptor" and received[1].endswith("biaflows-descriptor.json")
    assert [param["id"] for param in descriptor["inputs"]] == ["nuclei_diameter_range", "size_smoothing_filter"]
    assert "bilayers-work-" in home
    received = received[2:]
    assert received[:2] == ["--infolder", str(data / "data" / "in")]
    assert received[2:4] == ["--outfolder", str(data / "data" / "out")]
    assert received[6:] == ["--local", "-nmc", "--nuclei_diameter_range", "15,4000", "--size_smoothing_filter", "3"]
    assert (data / "data" / "out" / "result.txt").read_text() == "done"
