import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
EXAMPLE = (ROOT / ".env.example").read_text()


def run_setup(folder: Path) -> dict[str, str]:
    subprocess.run([sys.executable, ROOT / "scripts/setup_env.py", folder], check=True)
    lines = (folder / ".env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))


def test_example_has_only_empty_values():
    assignments = [line for line in EXAMPLE.splitlines() if line and not line.startswith("#")]
    assert assignments and all(re.fullmatch(r"[A-Z0-9_]+=", line) for line in assignments)


def test_generates_distinct_private_secrets(tmp_path):
    (tmp_path / ".env.example").write_text(EXAMPLE)
    values = list(run_setup(tmp_path).values())
    assert all(len(value) == 48 for value in values)
    assert len(set(values)) == len(values)
    assert (tmp_path / ".env").stat().st_mode & 0o077 == 0


def test_keeps_existing_values_and_adds_new_names(tmp_path):
    (tmp_path / ".env.example").write_text("OLD=\nNEW=\n")
    (tmp_path / ".env").write_text("OLD=mine\nEXTRA=kept")
    values = run_setup(tmp_path)
    assert values["OLD"] == "mine"
    assert values["EXTRA"] == "kept"
    assert len(values["NEW"]) == 48
