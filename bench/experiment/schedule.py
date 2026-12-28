"""Deterministic trial identities for ordinary collections and peak stages."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from model import BenchmarkPoint


@dataclass(frozen=True)
class Trial:
    """Position is relative to the selected stage, not the original discovery grid."""

    point: BenchmarkPoint
    position: int
    repeat: int
    prefix: str = ""


def repeated(points: Iterable[BenchmarkPoint], repeats: int, *, prefix: str = "") -> Iterator[Trial]:
    """Finish every repeat of one point before moving to the next."""
    for position, point in enumerate(points):
        for repeat in range(1, repeats + 1):
            yield Trial(point, position, repeat, prefix)
