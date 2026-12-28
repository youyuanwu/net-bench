"""Create or resume collections and publish only validated results."""

import json
import subprocess
import tempfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import mana_counters
from . import validation
from .reader import read_environment, read_plan, read_sample


def save(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def start(output: Path, resume: Path | None, plan: dict, hosts: dict) -> Path:
    if resume:
        directory = resume.resolve()
        if read_environment(directory) != hosts or read_plan(directory) != plan:
            raise ValueError("plan, revisions, binaries or environment changed; start a new collection")
    else:
        directory = output.resolve() / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        (directory / "results").mkdir(parents=True)
        save(directory / "environment.json", hosts)
        save(directory / "plan.json", plan)
    return directory


def capture(destination: Path, record: dict, measure: Callable[[Path], dict | None], *, save_logs: bool):
    """Stage one attempt on the archive filesystem, then publish it by rename."""
    directory = destination.parent.parent
    name = destination.stem
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        work = Path(tmp)
        try:
            counters = measure(work)
            raw = work / "bench-client.json"
            data = read_sample(raw, record, archived=False)
            if counters:
                data["rxe"] = counters
            if "mana_counters" in record:
                data["mana_snapshots"] = mana_counters.read(work)
            sample = {**data, **record}
            validation.observations(raw, sample, record)
            save(raw, sample)
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            failed = directory / "failures" / f"{name}-{work.name}"
            failed.mkdir(parents=True)
            for artifact in work.iterdir():
                artifact.replace(failed / artifact.name)
            raise RuntimeError(f"{name}: {exc}; see {failed}") from exc
        raw.replace(destination)
        if save_logs:
            logs = directory / "logs" / name
            logs.mkdir(parents=True, exist_ok=True)
            for log in work.glob("*.log"):
                log.replace(logs / log.name)
