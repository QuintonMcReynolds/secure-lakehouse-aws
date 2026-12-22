"""Packages the Lambda and Glue code as zips. Fixed timestamps keep the hashes repeatable."""

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def build(package: str) -> Path:
    out = ROOT / "dist" / f"{package}.zip"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for file in sorted((ROOT / "src" / package).rglob("*.py")):
            info = zipfile.ZipInfo(str(file.relative_to(ROOT / "src")), (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, file.read_bytes())
    return out


if __name__ == "__main__":
    for name in ("guardrails", "lakehouse"):
        print(build(name).relative_to(ROOT))
