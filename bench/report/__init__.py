"""Public report entry points shared by the CLI and offline experiments."""

from archive.reader import private_mana, read_sample
from archive.validation import METRICS
from . import comparison, render
from .aggregate import LOAD, fd_metrics, median_row, rate_status, summarize
from .comparison import comparison_input
from .render import exclusion, infrastructure, workload_label


def generate(directory, plan=None):
    plan, rows = summarize(directory, plan=plan)
    render.summary(directory, plan, rows)


def compare(directory, baseline):
    plan, previous, rows = comparison.compare(directory, baseline)
    render.comparison(directory, baseline, plan, previous, rows)
