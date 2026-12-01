"""実環境の計測（フェーズ7）。

    uv run --env-file .env python scripts/probe.py [--resources a,b] [--pages 20]

結果は`docs/probe-results.md`に書く。中身は`coupa_record_tracking_loader.probe`にある。
"""

import sys

from coupa_record_tracking_loader.probe import main

if __name__ == "__main__":
    sys.exit(main())
