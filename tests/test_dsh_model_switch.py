"""Run the dsh adapter's model switch tests with the repository's Python suite."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_dsh_adapter_applies_a_model_switch_once():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node required for the native dsh adapter')
    result = subprocess.run([node, '--test', str(Path(__file__).with_suffix('.mjs'))],
                            text=True, capture_output=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
