import pytest
import yaml

from running.__main__ import setup_parser
from running.command import minheap
from running.command.minheap import ContinueSearch


@pytest.mark.parametrize(
    "config_precision, cli_args, minimum, probes, expected",
    [
        (None, [], 13, [18, 10, 14, 12, 13], 13),
        (None, ["--precision", "3"], 13, [18, 10, 14, 12], 14),
        (8, [], 13, [18, 10], 18),
        (8, ["--precision", "4"], 13, [18, 10, 14], 14),
        # An untested maxheap is not evidence that the benchmark can pass.
        (8, [], 32, [18, 26, 30, 32], 32),
        (64, [], 13, [18], 18),
        (64, [], 34, [18, 26, 30, 32, 33], float("inf")),
    ],
)
def test_precision(
    tmp_path, monkeypatch, config_precision, cli_args, minimum, probes, expected
):
    config = tmp_path / "config.yml"
    result = tmp_path / "result.yml"
    config.write_text(
        """\
maxheap: 34
attempts: 1
configs: [jdk]
runtimes:
  jdk: {type: OpenJDK, release: 17, home: .}
suites:
  dacapo: {type: DaCapo, release: '2006', path: dacapo.jar, timing_iteration: 1}
benchmarks:
  dacapo: [fop]
"""
        + (f"precision: {config_precision}\n" if config_precision is not None else "")
    )
    sizes = []

    def run_benchmark(suite, config, runtime, bm, heapsize, *args):
        sizes.append(heapsize)
        if heapsize < minimum:
            return ContinueSearch.HeapTooSmall
        return ContinueSearch.HeapTooBig

    monkeypatch.setattr(minheap, "run_bm_with_retry", run_benchmark)
    args = setup_parser().parse_args(["minheap", str(config), str(result), *cli_args])
    minheap.run(vars(args))

    assert sizes == probes
    assert yaml.safe_load(result.read_text()) == {"jdk": {"dacapo": {"fop": expected}}}


@pytest.mark.parametrize(
    "value, cli_args",
    [("0", []), ("-1", []), ("1.5", []), ("true", []), ("8", ["--precision", "0"])],
)
def test_invalid_precision(tmp_path, value, cli_args):
    config = tmp_path / "config.yml"
    result = tmp_path / "result.yml"
    config.write_text(f"configs: []\nprecision: {value}\n")
    args = setup_parser().parse_args(["minheap", str(config), str(result), *cli_args])
    with pytest.raises(SystemExit, match="precision"):
        minheap.run(vars(args))
    assert not result.exists()
