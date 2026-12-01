#!/usr/bin/env python3
"""Compare the turn-outcome JSONL kernel in isolated Python processes."""
from argparse import ArgumentParser
import json
import os
from pathlib import Path
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time


COMPLETED = b'{"type":"event_msg","payload":{"type":"turn_complete","completed_at":1790010000}}\n'
START = b'{"type":"event_msg","payload":{"type":"turn_started"}}\n'
APPEND = START + b'{"type":"event_msg","payload":{"type":"error"}}\n'
EDGE_LINES = (
    b'\n{"unclosed":\n[1,"two"]\n42\nnull\n',
    '{"日本語":"こんにちは 🦀", "line":"a\\nb", "duplicate":1, "duplicate":2}\n'.encode(),
    b'{"surrogate":"\\ud800","opaque":"\\uffff","bad_utf8":"\xff"}\n',
    b'{"fraction":-0.0,"negative":-9223372036854775809,"positive":18446744073709551616}\n',
    b'{"exponent":1e999,"nan":NaN,"tiny":5e-324,"float":1.0000000000000002}\n',
    b'{"$serde_json::private::Number":"42"}\n',
    b'{"\\u0024serde_json::private::Number":"42"}\r\n',
    '{"left":1}\u2028{"right":2}\x85{"next":3}\x1e{"last":4}\n'.encode(),
    b'{"value":' + b'[' * 150 + b'0' + b']' * 150 + b'}\n',
    b'{"value":' + b'9' * 4301 + b'}\n',
)
DECODER = json.JSONDecoder().decode


def optimized_rows(data):
    rows = []
    for line in data.splitlines():
        try:
            value = DECODER(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def write_rollout(path, row_count, edge=False):
    with path.open("wb") as stream:
        stream.write(START)
        for i in range(row_count):
            if i % 7 == 0:
                row = {"type": "event_msg", "payload": {"type": "token_count", "count": i, "ratio": 1 / 3}}
            else:
                row = {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                       "content": [{"type": "output_text", "text": f"合成レコード {i} 🔬 " + "sample " * 16}]}}
            stream.write((json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
        if edge:
            stream.writelines(EDGE_LINES)
        stream.write(COMPLETED)


def fixtures(root):
    small, long, edge, appended = (root / f"{name}.jsonl" for name in ("small", "long", "edge", "appended"))
    write_rollout(small, 32)
    write_rollout(long, 120_000)
    write_rollout(edge, 32, edge=True)
    shutil.copyfile(long, appended)
    with appended.open("ab") as stream:
        stream.write(APPEND)
    return {"small": [small], "long-tail": [long], "edge": [edge], "incremental": [long, appended]}


def parser_for(engine, current):
    if engine == "python":
        return current
    if engine == "python-decoder":
        return optimized_rows
    from orrery_jsonl_poc import rows
    return rows


def rss_mib(usage):
    return usage.ru_maxrss / (2**20 if sys.platform == "darwin" else 1024)


def workload(backend, paths):
    backend._cached.cache_clear()
    return [backend.observe("codex-cli", str(path), now=1790010100) for path in paths]


def worker(backend, engine, paths, loops):
    backend._rows = parser_for(engine, backend._rows)
    wall, cpu = time.perf_counter(), time.process_time()
    for _ in range(loops):
        outcomes = workload(backend, paths)
    return {"wall_ms": 1000 * (time.perf_counter() - wall) / loops,
            "cpu_ms": 1000 * (time.process_time() - cpu) / loops,
            "rss_mib": rss_mib(resource.getrusage(resource.RUSAGE_SELF)), "outcomes": outcomes}


def sample(source, engine, paths, loops):
    args = [sys.executable, __file__, "--source", str(source), "--engine", engine, "--loops", str(loops),
            *map(str, paths)]
    with tempfile.TemporaryFile() as output:
        wall = time.perf_counter()
        process = subprocess.Popen(args, stdout=output)
        _, status, usage = os.wait4(process.pid, 0)
        elapsed = time.perf_counter() - wall
        process.returncode = os.waitstatus_to_exitcode(status)
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, args)
        output.seek(0)
        result = json.load(output)
    if loops == 1:
        result.update(wall_ms=elapsed * 1000, cpu_ms=(usage.ru_utime + usage.ru_stime) * 1000,
                      rss_mib=rss_mib(usage))
    return result


def verify(backend, cases, engines):
    original = backend._rows
    outcomes = {}
    footprint = {}
    for name, paths in cases.items():
        backend._rows = original
        expected = workload(backend, paths)
        outcomes[name] = expected
        footprint[name] = [path.stat().st_size for path in paths]
        for path in paths:
            before = backend._tail_rows(str(path))
            for engine in engines[1:]:
                backend._rows = parser_for(engine, original)
                after = backend._tail_rows(str(path))
                # Byte-for-byte JSON also checks dict insertion order, NaN and -0.0.
                if json.dumps(before) != json.dumps(after):
                    raise ValueError(f"row parity failed for {name} / {engine}")
                backend._rows = original
        for engine in engines[1:]:
            backend._rows = parser_for(engine, original)
            if workload(backend, paths) != expected:
                raise ValueError(f"outcome parity failed for {name} / {engine}")
        backend._rows = original
    initial = cases["incremental"][0]
    live = initial.with_name("live.jsonl")
    for engine in engines:
        backend._rows = parser_for(engine, original)
        shutil.copyfile(initial, live)
        before, = workload(backend, [live])
        with live.open("ab") as stream:
            stream.write(APPEND)
        after = backend.observe("codex-cli", str(live), now=1790010100)
        if before == after or [before, after] != outcomes["incremental"]:
            raise ValueError(f"append/cache invalidation failed for {engine}")
    backend._rows = original
    return outcomes, footprint


def compare(backend, source, enabled_rust, samples, loops, verify_only):
    engines = ["python", "python-decoder"] + (["rust"] if enabled_rust else [])
    with tempfile.TemporaryDirectory(prefix="jsonl739-") as root:
        cases = fixtures(Path(root))
        outcomes, sizes = verify(backend, cases, engines)
        if verify_only:
            print(json.dumps({"verified": list(cases), "engines": engines}))
            return
        for name, paths in cases.items():
            for mode, iterations in (("steady", loops), ("cold process", 1)):
                results = {engine: [] for engine in engines}
                for index in range(samples):
                    for offset in range(len(engines)):
                        engine = engines[(index + offset) % len(engines)]
                        value = sample(source, engine, paths, iterations)
                        if value["outcomes"] != outcomes[name]:
                            raise ValueError(f"worker outcome differed for {name} / {engine}")
                        results[engine].append(value)
                for engine, runs in results.items():
                    print(json.dumps({"case": name, "mode": mode, "engine": engine, "file_bytes": sizes[name],
                                      **{key: statistics.median(r[key] for r in runs)
                                         for key in ("wall_ms", "cpu_ms", "rss_mib")}}), flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--rust", action="store_true", help="compare the independently installed fork PoC")
    parser.add_argument("--verify-only", action="store_true", help="check complete row and outcome parity")
    parser.add_argument("--samples", type=int, default=7)
    parser.add_argument("--loops", type=int, default=30)
    parser.add_argument("--engine", choices=("python", "python-decoder", "rust"), help="internal worker")
    parser.add_argument("paths", type=Path, nargs="*")
    args = parser.parse_args()
    if args.samples < 1 or args.loops < 1 or (not args.engine and args.loops == 1):
        parser.error("samples must be positive and steady-state loops must be at least two")
    source = args.source.resolve()
    sys.path.insert(0, str(source))
    from dashboard import turn_outcome
    if args.engine:
        print(json.dumps(worker(turn_outcome, args.engine, args.paths, args.loops)))
    else:
        compare(turn_outcome, source, args.rust, args.samples, args.loops, args.verify_only)
