# SPDX-License-Identifier: AGPL-3.0-only
import hashlib
import json
import time
from pathlib import Path
from .memory import Memory
from .search import answer
from .dev_cases import run_scenarios

ROOT = Path(__file__).resolve().parents[1] / "eval"
CASES = ("add_search", "simple_morphemic")


def run(mode):
    start = time.perf_counter()
    files, rows = {}, []

    def read(path):
        data = path.read_bytes()
        files[str(path.relative_to(ROOT))] = hashlib.sha256(data).hexdigest()
        return data.decode()

    for case in CASES:
        spec = json.loads(read(ROOT / "tests" / (case + ".json")))
        memory = Memory(":memory:", case)
        try:
            initial = spec["avaliable_retrival"]["sources"]
            for i, turn in enumerate(spec["userQuery"], 1):
                added = (initial if i == 1 else []) + turn.get("addsources", [])
                for name in added:
                    if Path(name).name != name:
                        raise ValueError(name)
                    memory.put(name, read(ROOT / "Sources" / name))
                result = answer(memory, turn["message"], mode)
                rows.append(dict(case=case, step=i, added=added,
                                 question=turn["message"], **result))
        finally:
            memory.close()
    # six synthetic dev chains, played in this run's mode only; the dev
    # progon over both modes lives in knit.dev_cases.run_scenarios()
    scenarios = [entry for entry in run_scenarios() if entry["mode"] == mode]
    return dict(mode=mode, model=None, prompt=None, seed=None, temperature=None,
                provider_cost_usd=0,
                elapsed_ms=round((time.perf_counter() - start) * 1000, 3),
                sha256=files, turns=rows, scenarios=scenarios)
