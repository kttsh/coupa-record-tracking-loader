"""Terraformのplanを検査してから適用する。bronze_trackingの外は変えない。

    uv run python scripts/terraform_guard.py plan dev
    uv run python scripts/terraform_guard.py apply prd

中身は`coupa_record_tracking_loader.tf_guard`にある。
"""

import sys

from coupa_record_tracking_loader.tf_guard import main

if __name__ == "__main__":
    sys.exit(main())
