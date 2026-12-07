from pathlib import Path


def test_agents_file_exists():
    project_root = Path(__file__).resolve().parents[1]
    assert (project_root / "AGENTS.md").is_file()
