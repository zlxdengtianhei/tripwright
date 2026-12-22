"""Fail unless pyproject.toml, tripwright.__version__ and server.json agree (and match the tag, when given)."""
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def versions(root: Path = ROOT) -> dict[str, str]:
    server = json.loads((root / "server.json").read_text(encoding="utf-8"))
    return {
        "pyproject.toml": tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"],
        "__version__": re.search(r'__version__ = "([^"]+)"', (root / "src/tripwright/__init__.py").read_text(encoding="utf-8"))[1],
        "server.json": server["version"],
        "server.json package": server["packages"][0]["version"],
    }


if __name__ == "__main__":
    found = versions()
    if len(sys.argv) > 1:
        found["tag"] = sys.argv[1].removeprefix("v")
    if len(set(found.values())) != 1:
        sys.exit(f"versions differ: {found}")
    print(found["pyproject.toml"])
