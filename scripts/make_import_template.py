"""
Write the onboarding Excel template (3.12) that new customers fill in: docs/onboarding/BeaconTwin-data-template.xlsx
and the copy the web app offers for download (web/public/downloads/). Re-run after changing core/import_workbook.py.

    py scripts/make_import_template.py
"""

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.import_workbook import build_template  # noqa: E402

NAME = "BeaconTwin-data-template.xlsx"
TARGETS = (ROOT / "docs" / "onboarding" / NAME, ROOT / "web" / "public" / "downloads" / NAME)


def main() -> int:
    first = build_template(TARGETS[0])

    for target in TARGETS[1:]:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(first, target)

    for target in TARGETS:
        print(f"Wrote {target.relative_to(ROOT)}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
