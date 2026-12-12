"""stockmatch: stock reconciliation between 1C, Ozon, Wildberries and physical counts."""

from .models import Line, Result, Source, Status, StockRow
from .readers import read_source
from .reconcile import Options, reconcile
from .tables import InputError

__version__ = "1.1.2"

__all__ = ["InputError", "Line", "Options", "Result", "Source", "Status", "StockRow",
           "read_source", "reconcile", "run_files", "__version__"]


def run_files(onec, ozon=None, wb=None, count=None, options: Options | None = None) -> Result:
    """Read the given files and reconcile them. Paths may be str or Path."""
    channels = {}
    for source, path in ((Source.OZON, ozon), (Source.WB, wb), (Source.COUNT, count)):
        if path:
            channels[source] = read_source(path, source)
    return reconcile(read_source(onec, Source.ONEC), channels, options)
