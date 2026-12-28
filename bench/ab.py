"""Run and replay balanced comparisons of local prebuilt endpoints."""

from dataclasses import replace
import os
from pathlib import Path
import re

import collect
import local
from archive import reader, sample_path, writer
from backends import BACKENDS, adapter
from experiment.execute import run_trial
from experiment.schedule import Trial, pair_orders
from host_probe import digest
from report import comparison, render


def validate_options(args):
    pair_orders(args.repeats)
    if args.compare_echo_diagnostics and args.workload != ["echo"]:
        raise ValueError("--compare-echo-diagnostics requires an echo-only workload")
    if args.compare_echo_diagnostics and not args.bin_b:
        args.bin_a = args.bin_a or collect.TARGET / "release"
        args.bin_b = args.bin_a
    elif not args.bin_a or not args.bin_b:
        raise ValueError("specify --bin-a and --bin-b together or use --compare-echo-diagnostics with one build")


def preview(args, count):
    print(f"A: {args.bin_a}, diagnostics={args.diagnostics or 'off'}")
    print(f"B: {args.bin_b}, diagnostics={'echo' if args.compare_echo_diagnostics else args.diagnostics or 'off'}")
    print(f"local: {count} points, {args.repeats} pairs per point (alternating AB/BA), "
          f"{count * args.repeats * 2} samples")


def binary_names(family):
    return (f"{family}-bench-server", f"{family}-bench-client")


def fingerprint(directory, names):
    hashes = {}
    for name in names:
        path = directory / name
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError(f"missing or non-executable benchmark binary: {path}")
        hashes[name] = digest(path)
    return hashes


def verified_launcher(directory, hosts, rust_log, hashes):
    launch = local.launcher(directory, hosts, rust_log)

    def measure(point, work):
        names = binary_names(adapter(point).family)
        expected = {name: hashes[name] for name in names}
        if fingerprint(directory, names) != expected:
            raise RuntimeError(f"binaries changed before launch: {directory}")
        counters = launch(point, work)
        if fingerprint(directory, names) != expected:
            raise RuntimeError(f"binaries changed during measurement: {directory}")
        return counters

    return measure


def execute(args, settings, points):
    hosts, points, excluded = collect.prepare(args, settings, points)
    for item in excluded:
        print(render.exclusion(item.archive()), flush=True)
    if not points:
        raise ValueError("all requested points excluded by hardware preflight")
    paths = {"A": args.bin_a.resolve(), "B": args.bin_b.resolve()}
    families = sorted({adapter(p).family for p in points})
    names = [name for family in families for name in binary_names(family)]
    hashes = {arm: fingerprint(path, names) for arm, path in paths.items()}
    plan = dict(schema_version=2, settings=dict(settings.archive(), comparison="ab",
                                                compare_echo_diagnostics=args.compare_echo_diagnostics),
                points=[p.archive() for p in points], exclusions=[e.archive() for e in excluded],
                binaries={arm: str(path) for arm, path in paths.items()},
                revisions={"controller": collect.revision(collect.ROOT)})
    directory = writer.start(args.output, args.resume, plan, dict(hosts, sha256=hashes))
    print(f"Collection: {directory}", flush=True)
    launchers = {arm: verified_launcher(path, hosts, settings.rust_log, hashes[arm]) for arm, path in paths.items()}

    def run(index, record):
        point = points[index]
        arm = record["arm"]
        if arm == "B" and args.compare_echo_diagnostics:
            point = replace(point, load=replace(point.load, diagnostics="echo"))
        trial = Trial(point, index, record["pair"], arm + "-")
        run_trial(trial, directory, launchers[arm], record, save_logs=settings.save_logs)

    generate(directory, plan, run)


def generate(directory: Path, plan: dict, run=None):
    """Only a completed prefix of the schedule can resume without changing pair order."""
    settings = plan["settings"]
    if (plan.get("schema_version") != 2 or settings["runner"] != "local" or not plan["points"]
            or type(settings.get("compare_echo_diagnostics")) is not bool):
        raise ValueError("invalid local A/B plan")
    hashes = reader.read_environment(directory).get("sha256")
    if not isinstance(hashes, dict) or any(not isinstance(hashes.get(arm), dict) for arm in "AB"):
        raise ValueError("missing A/B binary hashes")
    remaining = set((directory / "results").glob("*.json"))
    rows, pairs = [], []
    for index, point in enumerate(plan["points"]):
        if (point["backend"] not in BACKENDS or BACKENDS[point["backend"]].privileged
                or any(point[k] != settings[k] for k in ("threads", "warmup", "duration"))
                or point.get("target_rps") not in (settings.get("rates") or [None])
                or point.get("diagnostics") != plan["points"][0].get("diagnostics")):
            raise ValueError(f"inconsistent local A/B load at index {index}")
        if settings["compare_echo_diagnostics"] and (point["workload"] != "echo" or "diagnostics" in point):
            raise ValueError("diagnostics comparison requires an uninstrumented echo baseline")
        names = binary_names(BACKENDS[point["backend"]].family)
        identities = {arm: {name: hashes[arm].get(name) for name in names} for arm in "AB"}
        for identity in identities.values():
            if any(not isinstance(h, str) or not re.fullmatch("[0-9a-f]{64}", h) for h in identity.values()):
                raise ValueError(f"invalid A/B binary hashes for {point['flavor']}")
        samples = {"A": [], "B": []}
        for repeat, order in pair_orders(settings["repeats"]):
            for arm in order:
                record = dict(point, result_version=1, arm=arm, pair=repeat, pair_order=order,
                              point_index=index, sha256=identities[arm])
                if arm == "B" and settings["compare_echo_diagnostics"]:
                    record["diagnostics"] = "echo"
                path = sample_path(directory, index, repeat, arm + "-")
                if path in remaining:
                    remaining.remove(path)
                elif remaining:
                    raise ValueError(f"{path}: missing sample before later A/B results; cannot verify order")
                elif run:
                    run(index, record)
                samples[arm].append(reader.read_sample(path, record))
        row, detail = comparison.paired(point, samples)
        rows.append(row)
        pairs.extend(detail)
    if remaining:
        raise ValueError(f"unexpected A/B result: {min(remaining)}")
    render.paired(directory, plan, rows, pairs)
