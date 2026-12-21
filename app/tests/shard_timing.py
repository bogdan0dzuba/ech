"""Сбор длительности фаз на управляющем процессе pytest-xdist."""
import json
import os
from collections import defaultdict
from pathlib import Path


class ShardTimings:
    def __init__(self, path):
        self.path = Path(path)
        self.phases = defaultdict(lambda: {"setup": 0.0, "call": 0.0, "teardown": 0.0})

    def pytest_runtest_logreport(self, report):
        if report.when in ("setup", "call", "teardown"):
            self.phases[report.nodeid.split("::", 1)[0]][report.when] += report.duration

    def pytest_sessionfinish(self, session, exitstatus):
        if exitstatus:
            return
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if set(self.phases) != set(data["files"]):
            raise RuntimeError("В отчете времени отсутствуют файлы или есть лишние")
        data["file_phases_seconds"] = {
            f: {phase: round(value, 6) for phase, value in phases.items()}
            for f, phases in sorted(self.phases.items())
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)
