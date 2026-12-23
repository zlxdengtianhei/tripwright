import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_all_version_fields_agree():
    versions = runpy.run_path(str(ROOT / "scripts/check_version.py"))["versions"]()
    assert len(set(versions.values())) == 1, versions


def test_readme_carries_the_registry_ownership_marker():
    assert "<!-- mcp-name: io.github.zlxdengtianhei/tripwright -->" in (ROOT / "README.md").read_text(encoding="utf-8")
