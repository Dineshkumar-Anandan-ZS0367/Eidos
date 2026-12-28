from pathlib import Path

import yaml

SEED = Path(__file__).resolve().parents[2] / "config" / "seed" / "profiles.yaml"


def seed_memory_block() -> dict:
    data = yaml.safe_load(SEED.read_text())

    def find(o):
        if isinstance(o, dict):
            if "memory" in o and isinstance(o["memory"], dict) and "max_entry_chars" in o["memory"]:
                return o["memory"]
            for v in o.values():
                r = find(v)
                if r:
                    return r
        if isinstance(o, list):
            for v in o:
                r = find(v)
                if r:
                    return r
        return None

    return find(data)
