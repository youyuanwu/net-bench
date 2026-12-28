"""Execute a trial stream in order, stopping at the first invalid or failed sample."""

from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path

from archive import reader, sample_path, writer
from model import BenchmarkPoint
from report import workload_label
from .schedule import Trial


def run_trials(trials: Iterable[Trial], directory: Path, measure: Callable[[BenchmarkPoint, Path], dict | None],
               *, save_logs: bool):
    for trial in trials:
        run_trial(trial, directory, measure, trial.point.archive(), save_logs=save_logs)


def run_trial(trial: Trial, directory: Path, measure: Callable[[BenchmarkPoint, Path], dict | None],
              record: dict, *, save_logs: bool):
    point = trial.point
    dest = sample_path(directory, trial.position, trial.repeat, trial.prefix)
    if dest.exists():
        reader.read_sample(dest, record)
        return
    load = point.load
    rate = f", target {load.target_rps} req/s" if load.target_rps is not None else ""
    workers = f"{load.threads} worker(s), " if trial.prefix else ""
    print(f"{dest.stem}: {point.flavor.name} {workload_label(record)} {load.payload} B, {workers}"
          f"{load.connections} connections, depth {load.in_flight}{rate}", flush=True)
    writer.capture(dest, record, partial(measure, point), save_logs=save_logs)
