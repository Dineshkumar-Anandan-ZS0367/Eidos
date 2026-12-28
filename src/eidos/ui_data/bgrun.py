"""Tiny wrapper used by eidos.ui_data.jobs: run a command, then record its exit code in the job's .json.

    python -m eidos.ui_data.bgrun --meta /path/job.json -- <command ...>
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path


def main(argv: list[str]) -> int:
    if "--" not in argv or argv[:1] != ["--meta"]:
        print("usage: bgrun --meta FILE -- CMD ...", file=sys.stderr)
        return 2
    meta_path = Path(argv[1])
    cmd = argv[argv.index("--") + 1:]
    try:
        code = subprocess.call(cmd)
    except KeyboardInterrupt:
        code = -2
    except OSError as e:
        print(f"could not start: {e}", flush=True)
        code = 127
    try:
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    except ValueError:
        meta = {}
    meta.update({"exit_code": code, "finished_at": datetime.now().isoformat(timespec="seconds")})
    tmp = Path(str(meta_path) + ".tmp")
    tmp.write_text(json.dumps(meta, indent=1))
    tmp.replace(meta_path)
    print(f"[finished with exit code {code}]", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
