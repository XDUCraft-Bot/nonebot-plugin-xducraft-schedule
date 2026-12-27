"""Opt-in local preview: the source file never enters the package or repository."""

import base64
import os
import struct
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Adapter, Bot, MessageSegment
from nonebot.message import handle_event
from test_commands import event
from test_schedule_core import NOW, profile
from xducraft_bot.shared import feature_gate
from xducraft_bot.shared.configuration import set_plugin_enabled, update_config

from xducraft_schedule import handlers, renderer
from xducraft_schedule.configuration import ScheduleConfig
from xducraft_schedule.models import SHANGHAI
from xducraft_schedule.privacy import group_view
from xducraft_schedule.queries import personal_view
from xducraft_schedule.reschedule import Calendar
from xducraft_schedule.views import text_view


def test_group_card_auto_layout_and_masked_output():
    users = [profile(10001 + i) for i in range(31)]
    users[0].nickname = "<test> & 甲"
    config = ScheduleConfig(schedule_columns="auto")
    for size, width in [(1, 1080), (14, 1080), (15, 1598), (31, 2116)]:
        view = group_view(users[:size], {}, config, NOW, 10002, global_view=True, superuser=False)
        assert view["canvasWidth"] == width
        assert "<test>" not in text_view("group", view)
        for row in view["members"]:
            row["avatar"] = ""
        html = renderer._TEMPLATES.get_template("group.html").render(
            **view, currentTime="08:30", updateTime="09-07", _fontInlineUrl="", _fontFormat="opentype"
        )
        assert "&lt;test&gt; &amp; 甲" in html and "<test>" not in html
        assert 'class="name-blur"' in html and html.count('class="detail-blur"') == size * 2
        assert "张老师" not in html and "A101" not in html and "***" not in html


@pytest.mark.parametrize("query", ["今日课表", "本周课表"])
def test_personal_privacy_masks_fields_only_in_public(query):
    user = profile()
    user.show_details = False
    cal = Calendar(user, ScheduleConfig())
    for private in (False, True):
        kind, data = personal_view(cal, "测试", query, NOW, private)
        html = renderer._TEMPLATES.get_template(kind + ".html").render(
            **data, _fontInlineUrl="", _fontFormat="opentype"
        )
        assert ("张老师" in html) == ("A101" in html) == private
        assert html.count('class="detail-blur"') == (0 if private else 2)
        assert "***" not in html


@pytest.mark.parametrize("foreign", [False, True])
def test_overlap_masks_both_teachers_and_rooms(foreign):
    user = profile()
    user.show_details = foreign
    user.table.courses.append(
        user.table.courses[0].model_copy(update={"name": "实验", "teacher": "王老师", "location": "B202"})
    )
    view = group_view(
        [user], {} if foreign else {10001: {}}, ScheduleConfig(), NOW, 1, global_view=foreign, superuser=False
    )
    (card,) = view["members"]
    card["avatar"] = ""
    html = renderer._TEMPLATES.get_template("group.html").render(
        **view, currentTime="08:30", updateTime="09-07", _fontInlineUrl="", _fontFormat="opentype"
    )
    assert html.count('class="detail-blur"') == 2 and "***" not in html
    for output in (html, text_view("group", view)):
        assert "数学" in output and "实验" in output
        assert all(secret not in output for secret in ("A101", "B202", "张老师", "王老师"))


def test_legend_only_describes_visible_cards_and_dots():
    student = profile()
    second = profile(10002)
    second.table.courses[0].day = 2
    members = {10001: {}, 10002: {}}

    def footer(users, when=NOW):
        view = group_view(users, members, ScheduleConfig(), when, 0, global_view=False, superuser=False)
        for row in view["members"]:
            row["avatar"] = ""
        html = renderer._TEMPLATES.get_template("group.html").render(
            **view, currentTime="08:30", updateTime="09-07", _fontInlineUrl="", _fontFormat="opentype"
        )
        return html.split('<div class="footer">')[1]

    single = footer([student])
    assert 'class="legend-item"' not in single and "正在上" in single
    assert "今日课程" not in footer([second])
    mixed = footer([student, second])
    assert "上课中" in mixed and "无课程" in mixed and "分身中" not in mixed
    assert "省略" not in mixed and "未上" not in mixed
    student.table.courses *= 10
    assert "+N" in footer([student], NOW.replace(hour=7))
    assert "×N" in footer([student], NOW.replace(hour=12))


@pytest.mark.skipif(
    "SCHEDULE_TEST_ICS" not in os.environ, reason="Set SCHEDULE_TEST_ICS to a local XDU export"
)
async def test_real_upload_preview(tmp_path, monkeypatch):
    source = Path(os.environ["SCHEDULE_TEST_ICS"])
    root = Path(os.environ.get("SCHEDULE_PREVIEW_DIR", tmp_path))
    root.mkdir(exist_ok=True, parents=True)
    adapter = MagicMock(spec=Adapter)
    adapter.get_name.return_value = "OneBot V11"
    adapter.config = nonebot.get_driver().config
    bot = Bot(adapter, "12345")
    monkeypatch.setattr(Bot, "send", AsyncMock())
    monkeypatch.setattr(Bot, "get_file", AsyncMock(return_value={"file": str(source)}), raising=False)
    members = [{"user_id": 10001 + i, "card": f"群友 {i + 1}"} for i in range(8)]
    monkeypatch.setattr(Bot, "get_group_member_list", AsyncMock(return_value=members), raising=False)
    monkeypatch.setattr(renderer, "_avatars", AsyncMock())  # no network access or real QQ account
    now = datetime(2026, 9, 8, 9, 15, tzinfo=SHANGHAI)
    monkeypatch.setattr(handlers, "_now", lambda: now)
    set_plugin_enabled("schedule", True)
    feature_gate.set_enabled("schedule", 100, True)
    await handle_event(bot, event("/导入课表", gid=None))
    await handle_event(
        bot, event(MessageSegment("file", {"file_id": "uploaded", "file": source.name}), gid=None)
    )
    original = handlers.store.load(10001)
    assert original.table and original.table.semester_start.isoformat() == "2026-09-07"
    assert len(original.table.courses) == 43 and len({c.name for c in original.table.courses}) == 26
    assert all("@" not in c.name and "老师：" not in c.teacher for c in original.table.courses)
    original.nickname = "本地测试"
    original.signature = "今天的课上完了吗？"
    handlers.store.save(original)
    for i in range(1, 32):
        user = original.model_copy(deep=True)
        user.user_id += i
        user.nickname = ""
        if i == 1:
            user.table.courses.append(
                user.table.courses[0].model_copy(update={"day": 2, "weeks": [1], "name": "重叠测试课"})
            )
        if i == 2:
            user.skip_until = now + timedelta(minutes=50)
            user.show_details = False
        if i == 3:
            user.table.courses = [c for c in user.table.courses if c.start_time > "10:00"]
        if i == 4:
            user.table.courses = [c for c in user.table.courses if c.day != 2]
        if i == 5:
            user.table.semester_start += timedelta(days=7)
        if i == 6:
            user.table.semester_start -= timedelta(weeks=18)
        if i == 7:
            user.nickname = "很长的昵称" * 4
        handlers.store.save(user)

    async def capture(cmd, filename, expected_width):
        bot.send.reset_mock()
        await handle_event(bot, event(cmd))
        image = bot.send.call_args.args[-1]
        assert image.type == "image", f"{cmd} did not render"
        png = base64.b64decode(image.data["file"].removeprefix("base64://"))
        width, height = struct.unpack(">II", png[16:24])
        assert width == expected_width and height > 200
        (root / f"{filename}.png").write_bytes(png)

    try:
        await capture("/今日课表", "day", 800)
        await capture("/课表 周日", "day-off", 800)
        await handle_event(bot, event("/调课 周日"))
        await capture("/课表 周日", "rescheduled", 800)
        await handle_event(bot, event("/撤销调课"))
        await capture("/本周课表", "week", 900)
        await capture("/我的课表", "info", 800)
        await capture("/课表帮助", "help", 1080)
        await capture("群友在上什么课", "group", 1080)
        await capture("10001在上什么课", "single", 1080)
        await capture("10005在上什么课", "empty", 1080)
        now = now.replace(hour=22)
        await capture("10001在上什么课", "finished", 1080)
        now = now.replace(hour=9)
        await update_config(
            "schedule", {"global_schedule_privacy": "everyone", "schedule_columns": "auto", "font": "round"}
        )
        await capture("/全局课表", "global", 2116)
        await handle_event(bot, event("/课表隐私 开启"))
        await capture("/课表查询 1 2", "hidden", 800)
        await capture("/本周课表", "hidden-week", 900)
        await handle_event(bot, event("/清除课表"))
        assert not handlers.store.load(10001).table
    finally:
        await renderer.close()
