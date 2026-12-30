"""Источник ценности темы: правило лежит в app/echo_api/topic_value.py (по нему же сервер считает, хватит ли фактов, #2080).
Здесь тот же модуль под прежним именем для `import topic_value`."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from echo_api import topic_value  # noqa: E402

sys.modules[__name__] = topic_value
