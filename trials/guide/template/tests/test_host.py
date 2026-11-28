from mcp_dispatch.check import problems

from labkit.host import dispatch


def test_everything_an_assistant_reads_is_in_order():
    assert problems(dispatch()) == []
