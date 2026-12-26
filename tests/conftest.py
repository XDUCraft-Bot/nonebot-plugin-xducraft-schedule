import os
from pathlib import Path
from tempfile import TemporaryDirectory

import nonebot
import pytest

_temp = TemporaryDirectory(prefix="schedule-tests-")
_root = Path(_temp.name)
os.environ["XDUCRAFT_DATA_DIR"] = str(_root)
os.environ["XDUCRAFT_CONFIG_DB"] = str(_root / "test.sqlite3")
nonebot.init(
    driver="~fastapi",
    _env_file=(_root / "unused.env",),
    log_level="WARNING",
    superusers={"10001"},
    command_start={"/"},
    web_admin_enabled=False,
)
assert nonebot.load_plugin("xducraft_schedule") is not None


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    from xducraft_bot.shared.config_store import close_databases

    from xducraft_schedule import handlers
    from xducraft_schedule.storage import ScheduleStore

    monkeypatch.setenv("XDUCRAFT_CONFIG_DB", str(tmp_path / "settings.sqlite3"))
    monkeypatch.setattr(handlers, "store", ScheduleStore(tmp_path / "users"))
    yield
    for key in list(handlers._pending):
        handlers._cancel(key)
    close_databases()


def pytest_sessionfinish(session, exitstatus):
    from xducraft_bot.shared.config_store import close_databases

    close_databases()
    _temp.cleanup()
