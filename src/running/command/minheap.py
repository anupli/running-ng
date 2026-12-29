import logging
import os
import tempfile
from collections import defaultdict
from enum import Enum
from pathlib import Path
from typing import Any, BinaryIO

import yaml

from running.benchmark import Benchmark, SubprocessrExit
from running.command.runbms import (
    get_filename,
    get_log_epilogue,
    get_log_prologue,
    getid,
)
from running.config import Configuration
from running.runtime import NativeExecutable, Runtime
from running.suite import BenchmarkSuite, is_dry_run
from running.util import config_str_encode, parse_config_str

configuration: Configuration


def setup_parser(subparsers):
    f = subparsers.add_parser("minheap")
    f.set_defaults(which="minheap")
    f.add_argument("CONFIG", type=Path)
    f.add_argument("RESULT", type=Path)
    f.add_argument("-a", "--attempts", type=int)
    f.add_argument(
        "--precision",
        type=int,
        metavar="MB",
        help="Stop once a passing heap is found and the search interval is at "
        "most MB wide (default: 1)",
    )
    f.add_argument("--log-dir", type=Path)
    f.add_argument("-p", "--id-prefix")


class ContinueSearch(Enum):
    Abort = 1
    HeapTooBig = 2
    HeapTooSmall = 3


def run_bm_with_retry(
    suite: BenchmarkSuite,
    config: str,
    runtime: Runtime,
    bm_with_heapsize: Benchmark,
    heapsize: int,
    minheap_dir: Path,
    log_dir: Path | None,
    attempts: int,
) -> ContinueSearch:
    def log(s):
        return print(s, end="", flush=True)

    log(" ")
    for _ in range(attempts):
        fd: BinaryIO | None = None
        if log_dir is not None and not is_dry_run():
            log_path = log_dir / get_filename(bm_with_heapsize, None, heapsize, config)
            fd = log_path.open("ab")
            prologue = get_log_prologue(runtime, bm_with_heapsize)
            fd.write(prologue.encode("ascii"))
        try:
            output, companion_output, subprocess_exit = bm_with_heapsize.run(
                runtime, cwd=minheap_dir
            )
            if fd:
                fd.write(output)
                if companion_output:
                    fd.write(b"*****\n")
                    fd.write(companion_output)
                epilogue = get_log_epilogue(runtime, bm_with_heapsize)
                fd.write(epilogue.encode("ascii"))
        finally:
            if fd:
                fd.close()
        if runtime.is_oom(output):
            # if OOM is detected, we exit the loop regardless the exit statussour
            log("x ")
            return ContinueSearch.HeapTooSmall
        if subprocess_exit is SubprocessrExit.Normal:
            if suite.is_passed(output):
                log("o ")
                return ContinueSearch.HeapTooBig
        elif subprocess_exit is SubprocessrExit.Timeout:
            # A timeout is likely due to heap being too small
            # and many GCs scheduled back to back
            log("t ")
            return ContinueSearch.HeapTooSmall
        # If not the above scenario, we treat this invocation
        # as a crash or some kind of erroneous state
        log(".")
        continue
    # No successful invocation in the above attempts, but none OOMed either
    # Probably too many crashes, abort the binary search for this benchmark
    log(" ")
    return ContinueSearch.Abort


def minheap_one_bm(
    suite: BenchmarkSuite,
    config: str,
    runtime: Runtime,
    bm: Benchmark,
    heap: int,
    minheap_dir: Path,
    log_dir: Path | None,
    attempts: int,
    precision: int = 1,
) -> float:
    lo = 2
    hi = heap
    minh = float("inf")
    while hi - lo > 1:
        # The initial upper bound is untested. Only stop early once a heap passes.
        if minh != float("inf") and hi - lo <= precision:
            break
        mid = (lo + hi) // 2
        heapsize = runtime.get_heapsize_modifiers(mid)
        size_str = f"{mid}M"
        print(size_str, end="", flush=True)
        bm_with_heapsize = bm.attach_modifiers(heapsize)
        result = run_bm_with_retry(
            suite,
            config,
            runtime,
            bm_with_heapsize,
            mid,
            minheap_dir,
            log_dir,
            attempts,
        )
        if result is ContinueSearch.Abort:
            return float("inf")
        elif result is ContinueSearch.HeapTooBig:
            minh = mid
            hi = mid
        elif result is ContinueSearch.HeapTooSmall:
            lo = mid
        else:
            raise ValueError("Unhandled ContinueSearch variant")
    return minh


def run_with_persistence(
    result: dict[str, Any],
    minheap_dir: Path,
    log_dir: Path | None,
    result_file: Path | None,
    attempts: int,
    precision: int = 1,
):
    suites = configuration.get("suites")
    maxheap = configuration.get("maxheap")
    for c in configuration.get("configs"):
        c_encoded = config_str_encode(c)
        if c_encoded not in result:
            result[c_encoded] = {}
        runtime, mods = parse_config_str(configuration, c)
        print(f"{c_encoded} ")
        if isinstance(runtime, NativeExecutable):
            logging.warning("Minheap measurement not supported for NativeExecutable")
            continue
        for suite_name, bms in configuration.get("benchmarks").items():
            if suite_name not in result[c_encoded]:
                result[c_encoded][suite_name] = {}
            suite = suites[suite_name]
            for b in bms:
                # skip a benchmark if we have measured it
                if b.name in result[c_encoded][suite_name]:
                    continue
                print(f"\t {b.suite_name}-{b.name} ", end="")
                mod_b = b.attach_modifiers(mods)
                mod_b = mod_b.attach_modifiers(
                    b.get_runtime_specific_modifiers(runtime)
                )
                minheap = minheap_one_bm(
                    suite,
                    c,
                    runtime,
                    mod_b,
                    maxheap,
                    minheap_dir,
                    log_dir,
                    attempts,
                    precision,
                )
                print(f"minheap {minheap}")
                result[c_encoded][suite_name][b.name] = minheap
                if result_file:
                    with result_file.open("w") as fd:
                        yaml.dump(result, fd)


def print_best(result: dict[str, dict[str, dict[str, float]]]):
    minheap: defaultdict[str, defaultdict[str, float]]
    minheap = defaultdict(lambda: defaultdict(lambda: float("inf")))
    minheap_config: defaultdict[str, defaultdict[str, str]]
    minheap_config = defaultdict(lambda: defaultdict(lambda: "ALL_FAILED"))
    for config, suites in result.items():
        for suite, benchmark_heap_sizes in suites.items():
            for benchmark, heap_size in benchmark_heap_sizes.items():
                if heap_size < minheap[suite][benchmark]:
                    minheap[suite][benchmark] = heap_size
                    minheap_config[suite][benchmark] = config

    config_best_count: defaultdict[str, int]
    config_best_count = defaultdict(int)
    for suite, benchmark_configs in minheap_config.items():
        for benchmark, best_config in benchmark_configs.items():
            config_best_count[best_config] += 1

    if config_best_count.items():
        config, count = max(config_best_count.items(), key=lambda x: x[1])
        print(f"{config} obtained the most number of smallest minheap sizes: {count}")
        print("Minheap configuration to be copied to runbms config files")
        print(yaml.dump(result[config]))


def run(args):
    if args.get("which") != "minheap":
        return False
    global configuration
    configuration = Configuration.from_file(Path(os.getcwd()), args.get("CONFIG"))
    precision = args.get("precision")
    if precision is None:
        precision = configuration.get("precision")
    if precision is None:
        precision = 1
    if type(precision) is not int or precision < 1:
        raise SystemExit("minheap: precision must be a positive integer in MB")
    result_file = args.get("RESULT")
    if result_file.exists():
        with result_file.open() as fd:
            result = yaml.safe_load(fd)
            if result is None:
                result = {}
    else:
        result = {}
    attempts = configuration.get("attempts")
    if args.get("attempts"):
        attempts = args.get("attempts")
    log_dir: Path | None = None
    log_dir_base = args.get("log_dir")
    if log_dir_base is not None:
        prefix = args.get("id_prefix")
        run_id = getid()
        if prefix:
            run_id = f"{prefix}-{run_id}"
        print(f"Run id: {run_id}")
        run_log_dir = log_dir_base / run_id
        log_dir = run_log_dir
        if not is_dry_run():
            run_log_dir.mkdir(parents=True, exist_ok=True)
            with (run_log_dir / "minheap_args.yml").open("w") as fd:
                yaml.dump(args, fd)
            with (run_log_dir / "minheap.yml").open("w") as fd:
                configuration.save_to_file(fd)
    configuration.resolve_class()
    with tempfile.TemporaryDirectory(prefix="minheap-") as minheap_dir:
        logging.info(f"Temporary directory: {minheap_dir}")
        if is_dry_run():
            run_with_persistence(
                result, Path(minheap_dir), None, None, attempts, precision
            )
        else:
            run_with_persistence(
                result, Path(minheap_dir), log_dir, result_file, attempts, precision
            )
    print_best(result)
    return True
