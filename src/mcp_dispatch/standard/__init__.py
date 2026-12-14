"""Checks for Python distributions. Candidate code runs only during measurement."""

from pathlib import Path
from tempfile import TemporaryDirectory

from . import _static
from ._diff import PROSE_FILES
from ._records import Breach, Report

__all__ = ["PROSE_FILES", "Breach", "Report", "run"]


def run(
    root: str | Path,
    base: str | None = None,
    measured: bool = True,
    *,
    wheel: Path | None = None,
) -> Report:
    """Check a snapshot against a development base and the last ancestral release.

    Static mode reads project files as data. Measurement executes tests in a
    temporary installation. The invoking worker must confine untrusted jobs.
    """
    if not measured and wheel is not None:
        raise ValueError("Use measured=True with a wheel.")
    path = Path(root).resolve()
    data = _static.compare(path, base)
    observed = None
    if measured:
        if data.head.snapshot.tracked is None:
            raise ValueError("Choose a Git working tree for measurement.")
        from ._controller import collect

        with TemporaryDirectory(prefix="dispatch-") as directory:
            observed = collect(data, Path(directory).resolve(), wheel)
    return _static.report(data, _static.identifier(), observed)
