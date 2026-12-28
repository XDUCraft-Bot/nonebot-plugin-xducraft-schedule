import asyncio
import base64
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import (
    Adapter,
    Bot,
    GroupMessageEvent,
    GroupUploadNoticeEvent,
    Message,
    MessageSegment,
    PrivateMessageEvent,
)
from nonebot.message import handle_event
from test_schedule_core import ICS, NOW, profile
from xducraft_bot.shared import feature_gate
from xducraft_bot.shared.configuration import set_plugin_enabled, update_config

from xducraft_schedule import handlers, renderer, reschedule


def event(text, uid=10001, gid=100):
    data = {
        "time": 1,
        "self_id": 12345,
        "post_type": "message",
        "message_id": 1,
        "user_id": uid,
        "message": Message(text),
        "raw_message": str(text),
        "font": 0,
        "sender": {"nickname": "甲", "role": "member"},
    }
    if gid:
        return GroupMessageEvent(**data, message_type="group", group_id=gid, sub_type="normal")
    return PrivateMessageEvent(**data, message_type="private", sub_type="friend")


@pytest.fixture
def bot(monkeypatch):
    adapter = MagicMock(spec=Adapter)
    adapter.get_name.return_value = "OneBot V11"
    adapter.config = nonebot.get_driver().config
    bot = Bot(adapter, "12345")
    monkeypatch.setattr(Bot, "send", AsyncMock())
    monkeypatch.setattr(handlers, "_now", lambda: NOW)
    monkeypatch.setattr(renderer, "render", AsyncMock(return_value=None))
    return bot


async def test_group_private_upload_isolation_and_privacy(bot, monkeypatch):
    async def send(message, **kw):
        bot.send.reset_mock()
        await handle_event(bot, event(message, **kw))
        return bot.send.call_args.args[-1].data["text"] if bot.send.called else ""

    assert not await send("/导入课表")
    set_plugin_enabled("schedule", True)
    assert not await send("/导入课表")
    feature_gate.set_enabled("schedule", 100, True)
    assert "确认" in await send("#导入课表")
    assert "5 分钟" in await send("确认")
    receipt = {"base64": base64.b64encode(ICS.encode()).decode()}
    monkeypatch.setattr(Bot, "get_group_file_url", AsyncMock(return_value={}), raising=False)
    monkeypatch.setattr(Bot, "get_file", AsyncMock(return_value=receipt), raising=False)
    notice = GroupUploadNoticeEvent(
        self_id=12345,
        time=1,
        post_type="notice",
        notice_type="group_upload",
        user_id=10001,
        group_id=100,
        file={"name": "input.ics", "id": "file-id", "size": len(ICS.encode()), "busid": 0},
    )
    await handle_event(bot, notice.model_copy(update={"user_id": 10002}))
    assert not bot.get_file.called
    await handle_event(bot, notice)
    assert "已导入 1 门" in bot.send.call_args.args[-1].data["text"]
    assert not await send("/今日课表", gid=200)
    assert "数学" in await send("/第1周课表")
    assert "张老师" in await send("/课表查询 1 1")
    assert "藏好" in await send("/课表隐私 隐藏")
    assert "张老师" not in await send("/今日课表")
    assert "张老师" in await send("/今日课表", gid=None)
    monkeypatch.setattr(
        Bot,
        "get_group_member_list",
        AsyncMock(return_value=[{"user_id": 10001, "card": "群名片"}]),
        raising=False,
    )
    assert "群名片" in await send("群友在上什么课", uid=10002)
    assert "上课中" in await send(MessageSegment.at(10001) + " 在上什么课", uid=10002)
    assert "上课中" in await send("10001在上什么课", uid=10002)
    assert "没找到" in await send("10002在上什么课")
    assert "没有全局" in await send("/全局课表", uid=10002)
    assert "上课中" in await send("/全局课表", gid=None)
    await update_config("schedule", {"global_schedule_permission": "everyone"})
    assert "***" in await send("/全局课表", gid=None, uid=10002)
    assert "自动取消" in await send("/翘课")
    assert "翘课中" in await send("/群课表")
    assert "取消" in await send("/取消翘课")
    assert "确认" in await send("/调课 9-7 9-14")
    exchanged = await send("确认")
    assert "对调" in exchanged and "09-07" in exchanged and "09-14" in exchanged
    assert "撤销" in await send("/撤销调课 9-14")
    moved = await send("/调课 9-7 9-9")
    assert "09-07" in moved and "09-09" in moved
    assert "没课" in await send("/今日课表")
    assert "5 分钟" in await send("/导入课表", gid=None)
    segment = MessageSegment("file", {"file_id": "qq", "file": "new.ics"})
    assert not await send(segment, gid=None, uid=10002)
    assert "已导入" in await send(segment, gid=None)
    assert "数学" in await send("/今日课表") and "张老师" not in await send("/今日课表")
    assert "清掉" in await send("/清除课表")
    assert "/导入课表" in await send("/群课表")
    assert not await send("无关消息")
    assert not await send(segment)


@pytest.fixture
async def advance(monkeypatch):
    loop = asyncio.get_running_loop()
    now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)

    async def tick(seconds):
        nonlocal now
        now += seconds
        # Let due timers run, followed by their asynchronous sends.
        done = loop.create_future()
        loop.call_soon(done.set_result, None)
        await done
        await asyncio.sleep(0)

    return tick


@pytest.mark.parametrize("stage", ["private", "confirm", "group", "retry"])
async def test_import_expires_in_original_chat_and_ignores_late_files(bot, monkeypatch, advance, stage):
    set_plugin_enabled("schedule", True)
    feature_gate.set_enabled("schedule", 100, True)
    gid = None if stage == "private" else 100
    user = profile()
    handlers.store.save(user)
    receive = AsyncMock(side_effect=ValueError("课表无效"))
    monkeypatch.setattr(handlers, "receive_file", receive)
    upload = MessageSegment("file", {"file_id": "file", "file": "table.ics"})

    await handle_event(bot, event("/导入课表", gid=gid))
    if stage in ("group", "retry"):
        await advance(299)
        await handle_event(bot, event("确认"))
    if stage == "retry":
        await advance(299)
        await handle_event(bot, event(upload))
        assert "重发" in bot.send.call_args.args[-1].data["text"]
        receive.reset_mock()
    assert "5 分钟" in bot.send.call_args.args[-1].data["text"]
    bot.send.reset_mock()

    await advance(299)
    bot.send.assert_not_called()
    await advance(1)
    bot.send.assert_awaited_once()
    target, message = bot.send.call_args.args
    assert target.user_id == user.user_id and getattr(target, "group_id", None) == gid
    if gid:
        assert bot.send.call_args.kwargs["at_sender"]
    text = message.data["text"]
    assert "5 分钟" in text and "取消" in text and "/导入课表" in text
    assert ("没等到确认" if stage == "confirm" else "没收到课表") in text

    await handle_event(bot, event("确认", gid=gid))
    await handle_event(bot, event(upload, gid=gid))
    await advance(300)
    receive.assert_not_called()
    bot.send.assert_awaited_once()
    assert handlers.store.load(user.user_id) == user


@pytest.mark.parametrize(
    "action,reply",
    [
        ("取消", "不导"),
        (MessageSegment("file", {"file_id": "file", "file": "table.ics"}), "已导入"),
        ("/调课 下周一", "确认"),
        (None, None),
    ],
)
async def test_import_reminder_is_silent_after_other_actions(bot, monkeypatch, advance, action, reply):
    set_plugin_enabled("schedule", True)
    handlers.store.save(profile())
    monkeypatch.setattr(handlers, "receive_file", AsyncMock(return_value=profile().table))
    await handle_event(bot, event("/导入课表", gid=None))
    await advance(299)
    if action is None:
        set_plugin_enabled("schedule", False)
    else:
        await handle_event(bot, event(action, gid=None))
        assert reply in bot.send.call_args.args[-1].data["text"]
    bot.send.reset_mock()
    await advance(120)
    await handle_event(bot, event("确认", gid=None))
    bot.send.assert_not_called()


async def test_group_file_url_and_failed_replacement_keep_owner_and_settings(bot, monkeypatch):
    import httpx

    from xducraft_schedule import uploads

    async def send(msg):
        bot.send.reset_mock()
        await handle_event(bot, event(msg))
        return bot.send.call_args.args[-1].data["text"]

    set_plugin_enabled("schedule", True)
    feature_gate.set_enabled("schedule", 100, True)
    await send("/课表隐私 隐藏")
    await send("/课表设置昵称 甲")
    await send("/课表设置签名 测试签名")
    await send("/导入课表")
    await send("确认")
    notice = GroupUploadNoticeEvent(
        self_id=12345,
        time=1,
        post_type="notice",
        notice_type="group_upload",
        user_id=10001,
        group_id=100,
        file={"name": "table.json", "id": "json", "size": 256, "busid": 1},
    )
    native = {
        "userId": 10002,
        "show_details": True,
        "semesterStart": "2026-09-07",
        "courses": [{"name": "测试", "day": 1, "startTime": "8:00", "endTime": "10:00", "weeks": [1]}],
    }
    url = "https://file.qq.com/sample"
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=native))
    monkeypatch.setattr(uploads.httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw))
    monkeypatch.setattr(Bot, "get_group_file_url", AsyncMock(return_value={"url": url}), raising=False)
    await handle_event(bot, notice)
    user = handlers.store.load(10001)
    assert user.table.courses[0].name == "测试" and not handlers.store.load(10002).table
    assert not user.show_details and user.nickname == "甲" and user.signature == "测试签名"
    assert "确认" in await send("/导入课表")
    await send("确认")
    bot.get_group_file_url.return_value = {"url": "http://127.0.0.1/file"}
    await handle_event(bot, notice)
    assert "打不开" in bot.send.call_args.args[-1].data["text"]
    assert handlers.store.load(10001) == user
    assert "确认" in await send("/导入课表")
    assert "不导" in await send("取消")
    assert handlers.store.load(10001) == user


@pytest.mark.parametrize("action", ["clear", "new_first", "old_first", "new_failed"])
async def test_stale_upload_never_restores_or_overwrites_a_later_action(bot, monkeypatch, action):
    set_plugin_enabled("schedule", True)
    feature_gate.set_enabled("schedule", 100, True)
    handlers.store.save(profile())
    started = {name: asyncio.Event() for name in ("old", "new")}
    finished = {name: asyncio.Event() for name in started}

    async def read_file(bot, event):
        name = event.message[0].data["file_id"]
        started[name].set()
        await finished[name].wait()
        if name == "new" and action == "new_failed":
            raise ValueError("文件无效")
        return profile().table.model_copy(update={"table_name": name})

    monkeypatch.setattr(handlers, "receive_file", read_file)

    async def begin(name, gid):
        await handle_event(bot, event("/导入课表", gid=gid))
        if gid:
            await handle_event(bot, event("确认", gid=gid))
        upload = MessageSegment("file", {"file_id": name, "file": name + ".ics"})
        task = asyncio.create_task(handle_event(bot, event(upload, gid=gid)))
        await asyncio.wait_for(started[name].wait(), 3)
        return task

    old = await begin("old", None)
    if action == "clear":
        await handle_event(bot, event("/清除课表"))
        finished["old"].set()
        await old
        assert handlers.store.load(10001).table is None
    else:
        new = await begin("new", 100)
        if action == "old_first":
            finished["old"].set()
            await old
            assert handlers.store.load(10001).table == profile().table
        finished["new"].set()
        await new
        finished["old"].set()
        await old
        expected = profile().table.table_name if action == "new_failed" else "new"
        assert handlers.store.load(10001).table.table_name == expected
    successes = [str(c.args[-1]) for c in bot.send.call_args_list if "已导入" in str(c.args[-1])]
    assert len(successes) == (1 if action in ("old_first", "new_first") else 0)


async def test_image_sent_as_onebot_segment(bot):
    set_plugin_enabled("schedule", True)
    renderer.render.return_value = b"example image"
    await handle_event(bot, event("/课表帮助", gid=None))
    image = bot.send.call_args.args[-1]
    assert image.type == "image" and image.data["file"].startswith("base64://")


@pytest.mark.parametrize(
    "cmd", ["/课表", "/课表菜单", "#课表帮助", "/课表 帮助", "#课程表帮助", "#schedule help", "#clshelp"]
)
async def test_help_is_discoverable_before_import(bot, cmd):
    set_plugin_enabled("schedule", True)
    await handle_event(bot, event(cmd, gid=None))
    result = bot.send.call_args.args[-1].data["text"]
    assert "/导入课表" in result and "/群课表" in result
    assert "群友在上什么课" in result and "@xxx在上什么课" in result
    assert result.index("群互动") < result.index("我的课表")
    assert "今天有什么课" in result and "今天有什么课？" not in result
    assert "发送 /课表帮助" not in result
    assert result.count("/课表隐私") == 1 and "/课表隐私 开/关" in result
    assert "仅超级用户" in result


async def test_shortcuts_and_natural_queries(bot, monkeypatch):
    set_plugin_enabled("schedule", True)
    feature_gate.set_enabled("schedule", 100, True)
    handlers.store.save(profile())
    monkeypatch.setattr(
        Bot, "get_group_member_list", AsyncMock(return_value=[{"user_id": 10001}]), raising=False
    )

    async def ask(text):
        bot.send.reset_mock()
        await handle_event(bot, event(text))
        return bot.send.call_args.args[-1].data["text"] if bot.send.called else ""

    for text in ("课表", "隐私 隐", "明天", MessageSegment.at(10001), "帮忙看下课表"):
        assert not await ask(text)
    for text in ("/课表", "/课表 9-7", "/课表 1 1", "#课表下周一", "#课表查询下周一"):
        assert "数学" in await ask(text)
    assert "数学" in await ask("今天有什么课")
    assert "没课" in await ask("明天有什么课")
    assert "数学" in await ask("这周有什么课")
    assert "没课" in await ask("/课表 明天")
    assert "数学" in await ask("/课表 本周")
    assert "上课中" in await ask("/课表 10001")
    assert "上课中" in await ask(MessageSegment.at(10001) + " /课表")
    assert "上课中" in await ask(MessageSegment.text("/课表 ") + MessageSegment.at(10001))
    assert "没找到" in await ask("/课表 10002")
    assert "藏好" in await ask("/隐私 隐")
    assert "张老师" not in await ask("/课表")
    assert "/课表隐私 关闭" in await ask("/隐私")
    await ask("/课表隐私：显示")
    assert "张老师" in await ask("/课表")
    await ask("/课表隐私隐藏")
    assert "张老师" not in await ask("/课表")
    await ask("/隐私 显")
    assert "张老师" in await ask("/课表")
    await ask("/课表昵称 小白")
    await ask("/课表签名 有空上线")
    assert "小白" in await ask("/课表") and handlers.store.load(10001).signature == "有空上线"
    assert "09-08" in await ask("/调课 明天")
    assert "数学" in await ask("/课表 明天")
    assert "撤销" in await ask("/撤销调课")
    assert "数学" in await ask("/课表")
    assert "确认" in await ask("/调课 下周一")
    assert "不调" in await ask("取消")
    assert not handlers.store.load(10001).moves


@pytest.mark.parametrize(
    "enable,disable",
    [("/课表隐私 开启", "/课表隐私 关闭"), ("#课表隐私：开启", "#课表隐私关闭"), ("/隐私开", "/隐私关")],
)
async def test_privacy_switch_hides_details_only_in_public(bot, enable, disable):
    set_plugin_enabled("schedule", True)
    feature_gate.set_enabled("schedule", 100, True)
    handlers.store.save(profile())

    async def ask(cmd, gid=100):
        bot.send.reset_mock()
        await handle_event(bot, event(cmd, gid=gid))
        return bot.send.call_args.args[-1].data["text"]

    assert "藏好" in await ask(enable)
    assert "/课表隐私 关闭" in await ask("/课表隐私")
    public = await ask("/课表")
    assert "数学" in public and "张老师" not in public and "A101" not in public
    assert "张老师" in await ask("/课表", gid=None)
    assert "又能看到" in await ask(disable)
    assert "/课表隐私 开启" in await ask("/课表隐私")
    public = await ask("/课表")
    assert "张老师" in public and "A101" in public


@pytest.mark.parametrize("gid", [None, 100])
async def test_retry_upload_without_restarting_or_crossing_chats(bot, monkeypatch, gid):
    set_plugin_enabled("schedule", True)
    feature_gate.set_enabled("schedule", 100, True)
    feature_gate.set_enabled("schedule", 200, True)
    receive = AsyncMock(side_effect=[TimeoutError(), ValueError("课表无效"), profile().table])
    monkeypatch.setattr(handlers, "receive_file", receive)
    upload = MessageSegment("file", {"file_id": "retry", "file": "input.ics"})

    async def send(text):
        bot.send.reset_mock()
        await handle_event(bot, event(text, gid=gid))
        return bot.send.call_args.args[-1].data["text"] if bot.send.called else ""

    prompt = await send("/导入课表")
    if gid:
        assert "大家都能看到" in prompt and "确认" in prompt and "取消" in prompt
        assert not await send(upload)
        prompt = await send("确认")
    else:
        assert "XDYou" in prompt and "⋮" in prompt and "生成日历文件" in prompt
    assert "2 MiB" not in prompt and "跨群" not in prompt
    error = await send(upload)
    assert "重发" in error and "私聊" not in error
    await handle_event(bot, event(upload, gid=200))
    assert "重发" in await send(upload)
    assert "已导入" in await send(upload)
    assert handlers.store.load(10001).table == profile().table
    assert not await send(upload)


@pytest.mark.parametrize("hour,upcoming", [(7, True), (8, False)])
async def test_skip_reply_keeps_status_and_expiry_across_quips(bot, monkeypatch, hour, upcoming):
    set_plugin_enabled("schedule", True)
    feature_gate.set_enabled("schedule", 100, True)
    user = profile()
    user.show_details = False
    handlers.store.save(user)
    monkeypatch.setattr(handlers, "_now", lambda: NOW.replace(hour=hour, minute=0))

    async def send(cmd):
        bot.send.reset_mock()
        await handle_event(bot, event(cmd))
        return bot.send.call_args.args[-1].data["text"]

    replies = []
    for index in (0, -1):
        monkeypatch.setattr(reschedule, "choice", lambda pool, i=index: pool[i])
        enabled = await send("/翘课")
        deadline = handlers.store.load(10001).skip_until
        assert deadline == NOW.replace(hour=9, minute=50)
        repeated = await send("/翘课")
        assert "自动取消" not in repeated and handlers.store.load(10001).skip_until == deadline
        cancelled = await send("/取消翘课")
        assert handlers.store.load(10001).skip_until is None
        idle = await send("/取消翘课")
        assert "已取消翘课模式" not in idle
        replies.append((enabled, cancelled, repeated, idle))

    for enabled, cancelled, repeated, idle in replies:
        status, quip = enabled.splitlines()
        assert ("下一节课" in status) == upcoming
        assert "开启翘课模式" in status and "09:50 自动取消" in status and quip
        assert cancelled.startswith("已取消翘课模式~\n")
        assert all(
            secret not in enabled + cancelled + repeated + idle for secret in ("数学", "张老师", "A101")
        )
    for first, last in zip(*replies):
        assert first != last
    for first, last in zip(replies[0][:2], replies[1][:2]):
        assert first.splitlines()[0] == last.splitlines()[0]


@pytest.mark.parametrize(
    "when,hint",
    [
        (NOW - timedelta(days=1), "开学"),
        (NOW + timedelta(days=1), "没课"),
        (NOW.replace(hour=9, minute=50), "下课"),
        (NOW + timedelta(weeks=4), "结课"),
    ],
)
async def test_skip_rejections_follow_calendar_and_never_start_skipping(bot, monkeypatch, when, hint):
    set_plugin_enabled("schedule", True)
    handlers.store.save(profile())
    monkeypatch.setattr(handlers, "_now", lambda: when)
    monkeypatch.setattr(reschedule, "choice", lambda pool: pool[0])
    await handle_event(bot, event("/翘课", gid=None))
    result = bot.send.call_args.args[-1].data["text"]
    assert hint in result and "自动取消" not in result
    assert handlers.store.load(10001).skip_until is None


async def test_skip_uses_rescheduled_day_and_expires_before_next_lesson(bot, monkeypatch):
    set_plugin_enabled("schedule", True)
    user = profile()
    user.table.courses.append(
        user.table.courses[0].model_copy(update={"start_time": "14:00", "end_time": "15:35"})
    )
    handlers.store.save(user)
    now = NOW
    monkeypatch.setattr(handlers, "_now", lambda: now)

    async def send(cmd):
        bot.send.reset_mock()
        await handle_event(bot, event(cmd, gid=None))
        return bot.send.call_args.args[-1].data["text"]

    await send("/调课 明天")
    assert "自动取消" not in await send("/翘课")
    now += timedelta(days=1)
    assert "09:50 自动取消" in await send("/翘课")
    now = now.replace(hour=9, minute=50)
    assert "已取消翘课模式" not in await send("/取消翘课")
    upcoming = await send("/翘课")
    assert "下一节课" in upcoming and "15:35 自动取消" in upcoming
    assert handlers.store.load(10001).skip_until == now.replace(hour=15, minute=35)


async def test_private_file_segment_url_is_imported(bot, monkeypatch):
    from xducraft_schedule import uploads

    set_plugin_enabled("schedule", True)
    payload = ICS.encode()
    monkeypatch.setattr(uploads, "_download", AsyncMock(return_value=payload))
    await handle_event(bot, event("/导入课表", gid=None))
    await handle_event(
        bot,
        event(
            MessageSegment(
                "file",
                {
                    "file": "classtable.ics",
                    "url": "http://snowluma.local/file/123",
                    "file_size": len(payload),
                },
            ),
            gid=None,
        ),
    )
    assert "已导入" in bot.send.call_args.args[-1].data["text"]
    assert handlers.store.load(10001).table is not None
