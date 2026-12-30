# SPDX-License-Identifier: MIT
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'plugins/just-build-it/scripts'))
from session_policy import controls, record_path


@pytest.fixture
def pin_session(tmp_path, monkeypatch):
    home = tmp_path.parent / (tmp_path.name + '-home')
    for key in ('USERPROFILE', 'HOME'):
        monkeypatch.setenv(key, str(home))

    def pin():
        record = record_path(tmp_path)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps(controls(tmp_path)), encoding='utf-8')

    return pin
