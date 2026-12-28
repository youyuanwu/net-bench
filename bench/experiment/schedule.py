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


def pair_orders(repeats: int) -> Iterator[tuple[int, str]]:
    """Keep each pair adjacent and balance the first arm within each load."""
    if type(repeats) is not int or repeats < 2 or repeats % 2:
        raise ValueError("ab requires an even --repeats count of at least 2 pairs")
    return ((repeat, "AB" if repeat % 2 else "BA") for repeat in range(1, repeats + 1))
