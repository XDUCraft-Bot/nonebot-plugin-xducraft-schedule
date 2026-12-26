"""Route only schedule commands and explicitly requested attachments."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import date, datetime

import httpx
from nonebot import get_driver, on_message, on_notice
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    GroupUploadNoticeEvent,
    MessageEvent,
    MessageSegment,
)
from nonebot.adapters.onebot.v11.exception import (
    ActionFailed,
    ApiNotAvailable,
    NetworkError,
)
from nonebot.log import logger
from nonebot.permission import SUPERUSER
from nonebot.rule import Rule
from nonebot.typing import T_State
from pydantic import ValidationError
from xducraft_bot.shared import feature_gate
from xducraft_bot.shared.configuration import get_config, is_plugin_enabled

from . import renderer
from .configuration import PLUGIN_ID, ScheduleConfig
from .models import SHANGHAI
from .privacy import group_view, permitted
from .queries import parse_day, personal_view
from .reschedule import Calendar, SwapRequired
from .storage import store
from .uploads import receive_file
from .views import help_view, text_view

Event = MessageEvent | GroupUploadNoticeEvent
Session = tuple[int, str]
_PREFIXES = tuple(sorted(set(get_driver().config.command_start) | {"#", "/"}, key=len, reverse=True))
_SIMPLE = {
    "导入课表",
    "清除课表",
    "课表帮助",
    "今日课表",
    "明日课表",
    "我的课表",
    "本周课表",
    "这周课表",
    "上周课表",
    "下周课表",
    "群课表",
    "全局课表",
    "翘课",
    "取消翘课",
}
_ALIASES = {
    "课程表": "群课表",
    "群友课表": "群课表",
    "clstb": "群课表",
    "所有人课表": "全局课表",
    "今天课表": "今日课表",
    "明天课表": "明日课表",
    "课程表帮助": "课表帮助",
}
_WITH_ARGS = {"课表查询", "调课", "撤销调课", "课表隐私", "课表设置昵称", "课表设置签名"}


@dataclass
class Pending:
    action: str
    timer: asyncio.TimerHandle
    move: tuple[date, date] | None = None
    imported_at: datetime | None = None


_pending: dict[Session, Pending] = {}
# Downloads may overlap across chats, but all sessions write to the same QQ profile.
_imports: dict[int, object] = {}


def _cancel(key: Session) -> None:
    pending = _pending.pop(key, None)
    if pending:
        pending.timer.cancel()


def _wait(key: Session, action: str, move=None, imported_at=None) -> None:
    _cancel(key)
    timer = asyncio.get_running_loop().call_later(120, _pending.pop, key, None)
    _pending[key] = Pending(action, timer, move, imported_at)


def _now() -> datetime:
    return datetime.now(SHANGHAI)


def enabled(event: Event) -> bool:
    if isinstance(event, (GroupMessageEvent, GroupUploadNoticeEvent)):
        return feature_gate.is_enabled(PLUGIN_ID, event.group_id)
    return is_plugin_enabled(PLUGIN_ID)


def _parse(event: Event, pending: Pending | None) -> tuple[str, str] | None:
    if isinstance(event, GroupUploadNoticeEvent) or any(seg.type == "file" for seg in event.message):
        return ("上传", "") if pending and pending.action == "上传" else None
    if any(s.type not in ("text", "at") for s in event.message):
        return None
    text = event.get_plaintext().strip()
    prefix = next((p for p in _PREFIXES if text.startswith(p)), None)
    if prefix:
        text = text[len(prefix) :].strip()
    text = text.rstrip("?？").strip()
    ats = [str(seg.data.get("qq")) for seg in event.message if seg.type == "at"]
    if ats:
        if (
            len(ats) == 1
            and re.fullmatch(r"[0-9]{5,12}", ats[0])
            and text in ("在上什么课", "查询在上什么课", "群课表")
        ):
            return "查成员", ats[0]
        return None
    if pending:
        if text in ("取消", "否"):
            return "取消", ""
        if text in ("确认", "是") and pending.action in ("确认导入", "确认交换"):
            return pending.action, ""
    if text in ("群友在上什么课", "所有人在上什么课"):
        return ("群课表" if text.startswith("群友") else "全局课表"), ""
    target = re.fullmatch(r"(?:@?(\d{5,12})\s*在上什么课|(?:群课表|查询在上什么课)\s+(\d{5,12}))", text)
    if target:
        return "查成员", target[1] or target[2]
    if prefix is None:
        return None
    privacy = re.fullmatch(r"课表隐私\s*[:：]?\s*(显示|隐藏)", text)
    if privacy:
        return "课表隐私", privacy[1]
    parts = text.split(maxsplit=1)
    if not parts:
        return None
    cmd = _ALIASES.get(parts[0], parts[0])
    if cmd in _WITH_ARGS or len(parts) == 1 and (cmd in _SIMPLE or re.fullmatch(r"第\d{1,2}周课表", cmd)):
        return cmd, parts[1] if len(parts) > 1 else ""
    return None


async def _match(event: Event, state: T_State) -> bool:
    key = (event.self_id, event.get_session_id())
    command = _parse(event, _pending.get(key))
    if not command:
        return False
    if not enabled(event):
        _cancel(key)
        return False
    state["schedule_command"] = command
    return True


async def _respond(bot: Bot, event: Event, message: str | bytes) -> None:
    if not enabled(event):
        return
    if isinstance(message, bytes):
        await bot.send(event, MessageSegment.image(message))
    else:
        for i in range(0, len(message), 3000):
            await bot.send(event, MessageSegment.text(message[i : i + 3000]))


async def _card(
    bot: Bot, event: Event, kind: str, payload: dict, config: ScheduleConfig, now: datetime
) -> None:
    payload["currentTime"] = now.strftime("%H:%M" if kind == "group" else "%Y-%m-%d %H:%M")
    payload.setdefault("updateTime", now.strftime("%Y-%m-%d %H:%M"))
    png = await renderer.render(kind, payload, config.font)
    await _respond(bot, event, png or text_view(kind, payload))


async def _group(
    bot: Bot, event: MessageEvent, command: str, arg: str, config: ScheduleConfig, now: datetime
) -> None:
    aggregate = command == "全局课表"
    in_group = isinstance(event, GroupMessageEvent)
    superuser = aggregate and await SUPERUSER(bot, event)
    if not aggregate and not in_group:
        raise ValueError("请在群里使用")
    if aggregate and not permitted(
        config.global_schedule_permission, superuser, event.sender.role if in_group else None
    ):
        raise ValueError("没有全局课表查询权限")
    members = {}
    if in_group:
        try:
            rows = await bot.get_group_member_list(group_id=event.group_id, no_cache=True)
            members = {int(row["user_id"]): row for row in rows or []}
        except (ActionFailed, ApiNotAvailable, NetworkError, asyncio.TimeoutError):
            if not aggregate:
                raise ValueError("暂时拿不到群成员列表，请稍后再试") from None
    if command == "查成员":
        target = int(arg)
        if target not in members:
            raise ValueError("未找到本群成员")
        profile = store.load(target)
        profiles = [profile] if profile.table else []
    else:
        profiles = await asyncio.to_thread(store.participants, None if aggregate else members)
    view = group_view(
        profiles, members, config, now, event.user_id, global_view=aggregate, superuser=superuser
    )
    if not view["members"]:
        raise ValueError("该成员暂无课表" if command == "查成员" else "暂无课表")
    await _card(bot, event, "group", view, config, now)


async def _import(bot: Bot, event: Event, key: Session, command: str) -> str:
    if command == "导入课表" and isinstance(event, GroupMessageEvent):
        _wait(key, "确认导入")
        return "回复“确认”在群里发送课表，或“取消”。建议私聊导入。"
    if command != "上传":
        _wait(key, "上传")
        return "请在两分钟内发送 ICS 或 JSON 文件（最大 2 MiB），发送“取消”退出。"
    _cancel(key)  # Snowluma can deliver both a file segment and a group upload notice.
    uid = event.user_id
    token = _imports[uid] = object()
    try:
        table = await asyncio.wait_for(receive_file(bot, event), timeout=20)
    except (ActionFailed, ApiNotAvailable, NetworkError, httpx.HTTPError, OSError, asyncio.TimeoutError):
        return "读取文件失败，请重新导入，或改用私聊。" if _imports.get(uid) is token else ""
    except ValueError as exc:
        return f"{exc}，请重新导入。" if _imports.get(uid) is token else ""
    finally:
        current = _imports.get(uid) is token
        if current:
            del _imports[uid]
    # No await between the ownership check and the atomic replacement.
    if not current or not enabled(event):
        return ""
    user = store.load(uid)
    user.replace(table, _now())
    store.save(user)
    count = len({c.name for c in table.courses})
    details = "显示" if user.show_details else "隐藏"
    return (
        f"已导入 {count} 门课，第一周从 {table.semester_start} 开始。\n"
        f"教师和教室已{details}，发 /课表隐私 可修改。"
    )


async def _handle(bot: Bot, event: Event, command: str, arg: str) -> None:
    key = (event.self_id, event.get_session_id())
    if command == "取消":
        _cancel(key)
        return await _respond(bot, event, "已取消")
    if command in ("导入课表", "确认导入", "上传"):
        if command != "导入课表" and key not in _pending:
            return
        return await _respond(bot, event, await _import(bot, event, key, command))
    config = get_config(PLUGIN_ID)
    now = _now()
    if command == "课表帮助":
        return await _card(bot, event, "help", help_view(config), config, now)
    if command in ("群课表", "全局课表", "查成员"):
        return await _group(bot, event, command, arg, config, now)
    user = store.load(event.user_id)
    if command == "清除课表":
        _cancel(key)
        _imports.pop(event.user_id, None)
        user.replace(None, now)
        reply = "课表已清除。"
    elif command == "课表隐私":
        if arg not in ("显示", "隐藏"):
            current = "显示" if user.show_details else "隐藏"
            return await _respond(
                bot, event, f"教师和教室当前{current}。\n发 /课表隐私 隐藏 或 /课表隐私 显示 切换"
            )
        user.show_details = arg == "显示"
        reply = f"教师和教室已{arg}。"
    elif command in ("课表设置昵称", "课表设置签名"):
        label = command[-2:]
        limit = 20 if label == "昵称" else 30
        if len(arg) > limit or "\n" in arg:
            raise ValueError(f"{label}限一行，最多 {limit} 字")
        if label == "昵称":
            user.nickname = arg
        else:
            user.signature = arg
        reply = label + ("已更新" if arg else "已重置")
    else:
        cal = Calendar(user, config)
        if command == "翘课":
            reply = cal.skip(now)
        elif command == "取消翘课":
            reply = "已取消翘课" if cal.skipping(now) else "当前没有开启翘课模式"
            user.skip_until = None
        elif command == "调课":
            parts = arg.split()
            if len(parts) != 2:
                raise ValueError("请按这个格式发送：/调课 9-7 9-12")
            source, target = (parse_day(p, cal, now.date()) for p in parts)
            try:
                cal.move(source, target)
            except SwapRequired as exc:
                _wait(key, "确认交换", (source, target), user.imported_at)
                return await _respond(bot, event, str(exc))
            reply = f"已将 {source:%m-%d} 的课调至 {target:%m-%d}"
        elif command == "确认交换":
            pending = _pending.get(key)
            _cancel(key)
            if not pending or not pending.move or pending.imported_at != user.imported_at:
                raise ValueError("课表已更新，请重新调课")
            cal.move(*pending.move, confirmed=True)
            reply = "已交换两天课程"
        elif command == "撤销调课":
            cal.undo(parse_day(arg, cal, now.date()))
            reply = "已撤销调课"
        else:
            name = user.nickname or event.sender.card or event.sender.nickname or str(user.user_id)
            query = arg if command == "课表查询" else command
            kind, view = personal_view(cal, name, query, now, not isinstance(event, GroupMessageEvent))
            return await _card(bot, event, kind, view, config, now)
    store.save(user)
    await _respond(bot, event, reply)


message = on_message(rule=Rule(_match), priority=4, block=True)
upload = on_notice(rule=Rule(_match), priority=4, block=False)


@message.handle()
@upload.handle()
async def dispatch(bot: Bot, event: Event, state: T_State) -> None:
    try:
        await _handle(bot, event, *state["schedule_command"])
    except (OSError, ValidationError) as exc:
        logger.warning("课表数据读写失败：{}", type(exc).__name__)
        await _respond(bot, event, "课表数据暂不可用，请联系管理员。")
    except ValueError as exc:
        await _respond(bot, event, str(exc))
