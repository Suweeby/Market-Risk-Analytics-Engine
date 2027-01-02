"""Are the programs in scripts/ harmless until somebody runs them on purpose?

Pytest imports every file called test_*.py, wherever it is. A script with such a name would then run in every test run.

Run from the project root:  python -m pytest tests/test_scripts.py
"""
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine


def test_a_test_run_without_a_folder_finds_only_the_tests():
    """No database listens on port 1, so a script that is imported by mistake fails here and can't change the real one."""
    nowhere = os.environ | {"DB_HOST": "127.0.0.1", "DB_PORT": "1"}
    run = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"], env=nowhere, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout[-1500:]
    found = {line.split("/")[0] for line in run.stdout.splitlines() if "::" in line}
    assert found == {"tests"}


@pytest.mark.parametrize("script", sorted(Path("scripts").glob("*.py")), ids=lambda path: path.stem)
def test_importing_a_script_does_not_open_the_database(script, monkeypatch):
    def refuse():
        pytest.fail(f"{script} opens the database as soon as it is imported")
    monkeypatch.setattr("src.db.get_engine", refuse)
    runpy.run_path(str(script), run_name="imported")


def test_the_connection_check_saves_nothing(cursor, monkeypatch, capsys):       # cursor: skips this test without a database
    from scripts import check_connection
    monkeypatch.setenv("PGOPTIONS", "-c search_path=pg_temp")       # its table goes to a temporary place, not between the real ones
    commits = []
    remember = commits.append
    event.listen(Engine, "commit", remember)
    try:
        check_connection.main()
    finally:
        event.remove(Engine, "commit", remember)
    assert commits == []
    out = capsys.readouterr().out
    assert "RELIANCE" in out and "Setup OK" in out
