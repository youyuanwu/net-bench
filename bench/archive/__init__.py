"""Shared archive layout for collection, resume and offline replay."""

from pathlib import Path


def sample_path(directory: Path, index: int, repeat: int, prefix: str = "") -> Path:
    return directory / "results" / f"{prefix}{index:05d}-{repeat}.json"
