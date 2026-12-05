"""Real Mini App render/actions keep settled bills out of send controls and delivery failures."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_bill_sending_ui_and_stale_balances():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to exercise Mini App bill sending")
    subprocess.run([node, str(Path(__file__).with_name("miniapp_bill_sending.cjs"))], check=True, timeout=5)
