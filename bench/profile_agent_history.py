"""Run once with the installed Dashboard's environment and Python 3.11+.

python3 -IB bench/profile_agent_history.py AgentOne,AgentTwo
"""
import cProfile
import os
from pathlib import Path
import pstats
import sys
import time


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Expected a comma-separated list of agent names")
    names = [name.strip() for name in sys.argv[1].split(",") if name.strip()]
    if not names:
        raise SystemExit("No names supplied")
    sys.dont_write_bytecode = True
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"
    root = Path.home() / ".agentstack"
    installed = root / "dashboard" / "server.py"
    if not installed.is_file():
        raise SystemExit("Installed dashboard/server.py not found")
    sys.path[:0] = [str(root), str(installed.parent)]
    from dashboard import server

    if not installed.samefile(server.__file__):
        raise SystemExit("Unexpected dashboard module")
    if not server._project_key() or not server.DB_PATH:
        raise SystemExit("Run in the installed Dashboard's project environment")
    profiler = cProfile.Profile()
    start = time.perf_counter()
    try:
        result = profiler.runcall(server.agent_history_payload, names=names, hours=None,
                                  include_pane_states=True)
    finally:
        print(f"Elapsed {time.perf_counter() - start:.3f} s")
        pstats.Stats(profiler).strip_dirs().sort_stats("cumulative").print_stats(15)
    if not result.get("ok"):
        raise SystemExit(result.get("error", "History lookup failed"))
    print(f"Agents {len(result.get('names', [result.get('name')]))}/{len(names)}, "
          f"events {len(result['events'])}")


if __name__ == "__main__":
    main()
