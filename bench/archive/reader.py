"""Read collection inputs without building binaries or contacting hosts."""

import json
from pathlib import Path

from . import sample_path, validation


def read_plan(directory: Path) -> dict:
    return json.loads((directory / "plan.json").read_text())


def read_environment(directory: Path) -> dict:
    return json.loads((directory / "environment.json").read_text())


def read_sample(path: Path, point: dict, *, archived=True) -> dict:
    data = json.loads(path.read_text())
    validation.sample(path, data, point, archived=archived)
    return data


def read_repeats(directory: Path, point: dict, index: int, repeats: int, *, first=1, prefix="") -> list[dict]:
    return [read_sample(sample_path(directory, index, repeat, prefix), point)
            for repeat in range(first, repeats + 1)]


def check_selection(path: Path, expected: list[int], message: str):
    saved = json.loads(path.read_text())
    if saved != expected or any(type(i) is not int for i in saved):
        raise ValueError(f"{path}: {message}")


def private_mana(plan):
    # Older archives recorded an explicit flag instead of resolved provider metadata.
    return plan["settings"].get("mana_rearm_fix", False) or any("mana_provider" in p for p in plan["points"])
