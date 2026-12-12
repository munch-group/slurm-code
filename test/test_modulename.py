"""Tests for slurm_code.modulename.

Replace these with tests of your own functions. Each public function should
have at least one test: /review-apply only commits changes when the tests
pass, so untested code gets no protection from it.
"""
import pytest

from slurm_code import functionname
from slurm_code.modulename import scriptname


@pytest.mark.parametrize(
    "x, y, expected",
    [(1, 1, 2), (2, 4, 6), (-3, 3, 0), (0, 0, 0)],
)
def test_functionname(x: int, y: int, expected: int) -> None:
    assert functionname(x, y) == expected


def test_functionname_defaults() -> None:
    assert functionname() == 2


def test_scriptname_prints_greeting(capsys: pytest.CaptureFixture[str]) -> None:
    scriptname()
    assert capsys.readouterr().out == "Hello, world!\n"
