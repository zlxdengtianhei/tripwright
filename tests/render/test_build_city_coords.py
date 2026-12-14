"""Regression tests for scripts/build_city_coords.py (OpenTravelData city coordinates builder)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "build_city_coords.py"


def _write_synthetic_optd(path: Path, *, alt_name_bytes: int) -> None:
    headers = ["iata_code", "location_type", "date_until", "latitude", "longitude", "page_rank", "alt_name_section"]
    huge_alt = "x" * alt_name_bytes
    rows = [
        # Two active city rows for PAR: higher page_rank (0.61) must win over lower (0.10).
        ["PAR", "C", "", "48.85341", "2.34880", "0.61", huge_alt],
        ["PAR", "C", "", "48.00000", "2.00000", "0.10", "small"],
        # Active city row for VIE with another oversized alt_name_section.
        ["VIE", "CA", "", "48.20849", "16.37208", "0.35", huge_alt],
        # Retired row (non-empty date_until) must be skipped.
        ["LON", "C", "2020-01-01", "51.50740", "-0.12780", "0.90", "retired"],
        # Airport-only row (no 'C' in location_type) must be skipped.
        ["CDG", "A", "", "49.00970", "2.54790", "0.50", "airport-only"],
        # City with non-numeric coordinates must be skipped cleanly.
        ["LIS", "C", "", "bad", "bad", "0.20", "invalid-coords"],
    ]
    lines = ["^".join(headers)] + ["^".join(row) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_build_city_coords_handles_fields_over_default_csv_limit(tmp_path):
    """OpenTravelData's alt_name_section exceeds Python's 131,072-byte CSV field limit; running the script in a fresh
    subprocess fails if csv.field_size_limit(sys.maxsize) is removed."""
    optd = tmp_path / "optd_por_public.csv"
    out = tmp_path / "city_coords.tsv"
    _write_synthetic_optd(optd, alt_name_bytes=200_000)

    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--optd", str(optd), "--out", str(out), "--read", "2027-01-15"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    text = out.read_text(encoding="utf-8")
    assert "OpenTravelData" in text and "CC BY 4.0" in text and "Read 2027-01-15." in text
    data_lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    assert data_lines == [
        "PAR\t48.853\t2.349",
        "VIE\t48.208\t16.372",
    ]
