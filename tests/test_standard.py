from pathlib import Path

from mcp_dispatch.standard import run


def test_standard() -> None:
    """The package passes the static checks of the standard."""
    report = run(Path(__file__).parent.parent, measured=False)
    assert not report.breaches, "\n".join(b.text for b in report.breaches)
