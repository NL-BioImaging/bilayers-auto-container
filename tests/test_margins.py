"""Result checks within margins (result quality, not identity), and the plain-TIFF helper."""
import numpy as np
import pytest
import tifffile

from bilayers_auto.compare import compare_images, compare_outputs
from bilayers_auto.conversion import plain_tiffs


def _labels(n, size=128):
    image = np.zeros((size, size), dtype=np.uint16)
    for index in range(n):
        y, x = divmod(index, 10)
        image[2 + 12 * y:10 + 12 * y, 2 + 12 * x:10 + 12 * x] = index + 1
    return image


def test_object_counts_within_a_margin():
    expected = _labels(60)
    one_missing = expected.copy()
    one_missing[one_missing == 60] = 0
    ok, detail = compare_images(one_missing, expected)
    assert ok and "± 3" in detail  # 59 of 60: within 5 %
    far = expected.copy()
    far[far > 50] = 0
    assert not compare_images(far, expected)[0]  # 50 of 60: outside
    assert not compare_images(one_missing, expected, count_rtol=0)[0]  # exact when asked


def test_png_compared_within_tolerance(tmp_path):
    from PIL import Image

    out, expected = tmp_path / "out", tmp_path / "expected"
    out.mkdir(), expected.mkdir()
    image = np.tile(np.arange(256, dtype=np.uint8), (16, 1))
    Image.fromarray(image).save(expected / "overlay.png")
    shifted = image.copy()
    shifted[0, 0] = 1  # one pixel off by 1 of 255: not identical, within rtol 1e-2
    Image.fromarray(shifted).save(out / "overlay.png")
    assert not compare_outputs(out, expected)[0].ok  # default rtol 1e-3: 1/255 is outside
    assert compare_outputs(out, expected, rtol=1e-2)[0].ok


@pytest.mark.parametrize("channels_last", [False, True])
def test_plain_tiffs(tmp_path, channels_last):
    source, dest = tmp_path / "in", tmp_path / "plain"
    source.mkdir()
    data = np.arange(3 * 8 * 9, dtype=np.uint16).reshape(1, 3, 1, 8, 9)  # TCZYX, as converted from OME-Zarr
    tifffile.imwrite(source / "a.ome.tif", data, metadata={"axes": "TCZYX"})
    tifffile.imwrite(source / "b.tif", np.zeros((1, 1, 1, 8, 9), dtype=np.uint16), metadata={"axes": "TCZYX"})
    (source / "notes.txt").write_text("x")
    plain_tiffs(source, dest, channels_last=channels_last)
    a = tifffile.imread(dest / "a.tif")
    assert a.shape == ((8, 9, 3) if channels_last else (3, 8, 9))
    assert np.array_equal(a, np.moveaxis(data[0, :, 0], 0, -1) if channels_last else data[0, :, 0])
    assert tifffile.imread(dest / "b.tif").shape == (8, 9)
    assert (dest / "notes.txt").read_text() == "x"


def test_colour_png_on_white_is_compared_by_intensities(tmp_path):
    """Grey pixels have equal R, G, B: a colour chart must not be taken for a label image."""
    from PIL import Image

    out, expected = tmp_path / "out", tmp_path / "expected"
    out.mkdir(), expected.mkdir()

    def chart(rising):
        image = np.full((64, 64, 3), 255, dtype=np.uint8)
        for x in range(64):
            image[63 - x if rising else x, x] = (200, 30, 30)
        return image

    Image.fromarray(chart(False)).save(expected / "chart.png")
    Image.fromarray(chart(True)).save(out / "chart.png")
    result = compare_outputs(out, expected)[0]
    assert not result.ok and "intensities" in result.detail
    Image.fromarray(chart(False)).save(out / "chart.png")
    assert compare_outputs(out, expected)[0].ok


def test_tab_separated_txt_tables_compared_within_tolerance(tmp_path):
    """CellProfiler exports tables as tab-separated .txt: compared as tables, not byte for byte."""
    out, expected = tmp_path / "out", tmp_path / "expected"
    out.mkdir(), expected.mkdir()
    (expected / "Nuclei.txt").write_text("ImageNumber\tArea\n1\t100.0\n2\t200.0\n")
    (out / "Nuclei.txt").write_text("ImageNumber\tArea\n1\t100.00001\n2\t200.0\n")
    result = compare_outputs(out, expected)[0]
    assert result.ok and "table" in result.detail
    (out / "Nuclei.txt").write_text("ImageNumber\tArea\n1\t150.0\n2\t200.0\n")
    assert not compare_outputs(out, expected)[0].ok
    (expected / "notes.txt").write_text("free text\n")  # no tabs: still compared byte for byte
    (out / "notes.txt").write_text("free text\n")
    assert all(result.ok for result in compare_outputs(out, expected) if result.expected.name == "notes.txt")


def test_command_prints_forward_slashes(config_path, capsys):
    """bilayers-auto command on Windows prints the container's /data/in, not \\data\\in."""
    from bilayers_auto.cli import main
    from bilayers_auto.spec import BilayersSpec

    spec = BilayersSpec(config_path)
    tag = next(item["cli_tag"] for item in spec.parsed["inputs"].values() if item.get("cli_tag"))
    assert main(["command", str(config_path), "--", f"{tag}=/data/in"]) == 0
    printed = capsys.readouterr().out
    assert "/data/in" in printed and "\\data" not in printed
