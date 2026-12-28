"""The test runs of generated projects end on a hang instead of reaching the job's timeout.

A hung test of a generated project used to hold the pull request gate until GitHub cancelled the
job, and a cancelled job keeps no log (#162). Every pytest run of tests/test_generated.py takes
the options of ``PYTEST``: a test that runs longer than ``HANG_SECONDS`` has the stack of every
thread dumped and ends the run, so the check fails and names where it hung.
"""

import ast
import subprocess
import sys
import time
from pathlib import Path

from test_generated import HANG_SECONDS, PYTEST

ROOT = Path(__file__).resolve().parent.parent


def _hang_options(seconds: float) -> list[str]:
    return [
        option.replace(str(HANG_SECONDS), str(seconds)) for option in PYTEST[PYTEST.index("-o") :]
    ]


def test_every_pytest_run_of_a_generated_project_takes_the_hang_options() -> None:
    """No list in tests/test_generated.py starts a pytest run of its own."""
    tree = ast.parse((ROOT / "tests" / "test_generated.py").read_text(encoding="utf-8"))
    runs = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.List)
        and [ast.literal_eval(item) for item in node.elts[:3] if isinstance(item, ast.Constant)]
        == ["uv", "run", "pytest"]
    ]
    assert len(runs) == 1, "a pytest run without the hang options"
    assert (
        f"faulthandler_timeout={HANG_SECONDS}" in PYTEST
        and "faulthandler_exit_on_timeout=true" in PYTEST
    )


def test_a_hung_test_ends_the_run_with_its_stack(tmp_path: Path) -> None:
    (tmp_path / "test_hang.py").write_text(
        "import time\n\n\ndef test_hangs():\n    time.sleep(60)\n", encoding="utf-8"
    )
    started = time.monotonic()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            *_hang_options(1),
            "test_hang.py",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=50,
    )
    assert result.returncode != 0
    assert time.monotonic() - started < 30, "the run ended at the hang, not at the end of the test"
    assert "Timeout" in result.stderr and "test_hangs" in result.stderr
