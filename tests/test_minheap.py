import pytest
import yaml

from running.__main__ import setup_parser
from running.command import minheap


@pytest.mark.parametrize(
    "config_precision, flags, threshold, probes, expected",
    [
        (None, [], 13, [18, 10, 14, 12, 13], 13),
        (4, [], 13, [18, 10, 14], 14),
        (4, ["--precision", "8"], 13, [18, 10], 18),
        # The initial upper bound has not been tested. Keep looking for a pass.
        (64, [], 32, [18, 26, 30, 32], 32),
        (64, [], 34, [18, 26, 30, 32, 33], float("inf")),
    ],
)
def test_precision(
    tmp_path, monkeypatch, config_precision, flags, threshold, probes, expected
):
    config = {
        "maxheap": 34,
        "attempts": 1,
        "runtimes": {"jdk": {"type": "OpenJDK", "release": 17, "home": "."}},
        "suites": {
            "dacapo": {
                "type": "DaCapo",
                "release": "9.12",
                "path": "dacapo.jar",
                "timing_iteration": 1,
            }
        },
        "configs": ["jdk"],
        "benchmarks": {"dacapo": ["fop"]},
    }
    if config_precision is not None:
        config["precision"] = config_precision
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config))
    result = tmp_path / "result.yml"
    args = setup_parser().parse_args(["minheap", str(path), str(result), *flags])
    sizes = []

    def probe(suite, config, runtime, bm, size, *args):
        sizes.append(size)
        if size < threshold:
            return minheap.ContinueSearch.HeapTooSmall
        return minheap.ContinueSearch.HeapTooBig

    monkeypatch.setattr(minheap, "run_bm_with_retry", probe)
    minheap.run(vars(args))
    assert sizes == probes
    assert yaml.safe_load(result.read_text())["jdk"]["dacapo"]["fop"] == expected


@pytest.mark.parametrize("precision", [0, -2, 1.5, True, "4"])
def test_invalid_precision(tmp_path, precision):
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump({"precision": precision}))
    result = tmp_path / "result.yml"
    args = setup_parser().parse_args(["minheap", str(path), str(result)])
    with pytest.raises(SystemExit, match="precision"):
        minheap.run(vars(args))
    assert not result.exists()
