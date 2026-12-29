"""Любой из этих модулей можно загрузить первым (Issue #1834): круг импортов виден только в новом процессе."""
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("module", ["echo_api.publishing.live", "echo_api.blog_sweep", "echo_api.publish_connection",
                                    "echo_api.tg_channel", "echo_api.publishing.crosspost", "echo_api.publish_pace",
                                    "echo_api.service_package"])
def test_module_loads_first(module):
    done = subprocess.run([sys.executable, "-c", "import " + module], cwd=APP, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
