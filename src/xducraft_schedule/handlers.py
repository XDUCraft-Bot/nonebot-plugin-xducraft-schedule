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
from .uploads import READ_FAILED, receive_file
from .views import help_view, text_view

Event = MessageEvent | GroupUploadNoticeEvent
Session = tuple[int, str]
_IMPORT_MINUTES = 5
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
    "课表昵称": "课表设置昵称",
    "课表签名": "课表设置签名",
}
_WITH_ARGS = {"课表查询", "调课", "撤销调课", "课表隐私", "课表设置昵称", "课表设置签名"}


@dataclass
class Pending:
    action: str
    timer: asyncio.TimerHandle
    move: tuple[date, date] | None = None
    imported_at: datetime | None = None


_pending: dict[Session, Pending] = {}
_reminders: set[asyncio.Task[None]] = set()
# Downloads may overlap across chats, but all sessions write to the same QQ profile.
_imports: dict[int, object] = {}


def _cancel(key: Session) -> None:
    pending = _pending.pop(key, None)
    if pending:
        pending.timer.cancel()


def _wait_swap(key: Session, move: tuple[date, date], imported_at: datetime | None) -> None:
    _cancel(key)
    timer = asyncio.get_running_loop().call_later(120, _pending.pop, key, None)
    _pending[key] = Pending("确认交换", timer, move, imported_at)


def _wait_import(bot: Bot, event: Event, key: Session, action: str = "上传") -> None:
    async def remind() -> None:
        if key in _pending or not enabled(event):
            return
        missing = "等到确认" if action == "确认导入" else "收到课表"
        text = f"{_IMPORT_MINUTES} 分钟没{missing}，这次导入先取消啦~\n准备好再发 /导入课表 吧！"
        try:
            await bot.send(event, MessageSegment.text(text), at_sender=True)
        except (ActionFailed, ApiNotAvailable, NetworkError, asyncio.TimeoutError) as exc:
            logger.warning("课表导入超时提醒发送失败：{}", type(exc).__name__)

    def expire() -> None:
        # Stop accepting files immediately, even if sending the reminder takes time.
        del _pending[key]
        task = asyncio.create_task(remind())
        _reminders.add(task)
        task.add_done_callback(_reminders.discard)

    _cancel(key)
    timer = asyncio.get_running_loop().call_later(_IMPORT_MINUTES * 60, expire)
    _pending[key] = Pending(action, timer)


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
            and (text in ("在上什么课", "查询在上什么课", "群课表") or (prefix and text == "课表"))
        ):
            return "查成员", ats[0]
        return None
    if pending:
        if text in ("取消", "否"):
            return "取消", pending.action
        if text in ("确认", "是") and pending.action in ("确认导入", "确认交换"):
            return pending.action, ""
    if text in ("群友在上什么课", "所有人在上什么课"):
        return ("群课表" if text.startswith("群友") else "全局课表"), ""
    target = re.fullmatch(r"(?:@?(\d{5,12})\s*在上什么课|(?:群课表|查询在上什么课)\s+(\d{5,12}))", text)
    if target:
        return "查成员", target[1] or target[2]
    natural = re.fullmatch(r"(.+?)(?:有(?:什么|哪些|啥)课)", text)
    if natural:
        return "课表查询", natural[1].strip()
    if prefix is None:
        return None
    if re.fullmatch(r"(?:cls|schedule)\s*help|课表\s*(?:帮助|菜单|help)", text, re.IGNORECASE):
        return "课表帮助", ""
    privacy = re.fullmatch(r"(?:课表)?隐私\s*[:：]?\s*(开(?:启)?|关(?:闭)?|显(?:示)?|隐(?:藏)?)?", text)
    if privacy:
        return "课表隐私", privacy[1] or ""
    if re.fullmatch(r"课表\s*(?:导入|上传)", text):
        return "导入课表", ""
    if text == "课表":
        return "课表", ""
    if text == "课表查询":
        return "今日课表", ""
    if text.startswith("课表查询"):
        return "课表查询", text[4:].strip()
    if text.startswith("课表") and (text[2:3].isspace() or re.match(r"[今明昨上下本这周第0-9]", text[2:])):
        arg = text[2:].strip()
        if re.fullmatch(r"[0-9]{5,12}", arg):
            return "查成员", arg
        return "课表查询", arg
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
        raise ValueError("这个要去群里问我哦~")
    if aggregate and not permitted(
        config.global_schedule_permission, superuser, event.sender.role if in_group else None
    ):
        raise ValueError("你还没有全局课表的查看权限哦~")
    members = {}
    if in_group:
        try:
            rows = await bot.get_group_member_list(group_id=event.group_id, no_cache=True)
            members = {int(row["user_id"]): row for row in rows or []}
        except (ActionFailed, ApiNotAvailable, NetworkError, asyncio.TimeoutError):
            if not aggregate:
                raise ValueError("没拿到群成员名单，等会儿再问我吧~") from None
    if command == "查成员":
        target = int(arg)
        if target not in members:
            raise ValueError("群里没找到这个人诶，是不是跑错群啦？")
        profile = store.load(target)
        profiles = [profile] if profile.table else []
    else:
        profiles = await asyncio.to_thread(store.participants, None if aggregate else members)
    view = group_view(
        profiles, members, config, now, event.user_id, global_view=aggregate, superuser=superuser
    )
    if not view["members"]:
        if command == "查成员":
            raise ValueError("这位群友已经结课啦~" if profiles else "这位群友还没交课表呢~")
        if profiles:
            raise ValueError("大家这学期的课都上完啦~")
        raise ValueError("还没找到大家的课表诶~ 私信发 /导入课表 吧！")
    await _card(bot, event, "group", view, config, now)


async def _import(bot: Bot, event: Event, key: Session, command: str) -> str:
    if command == "导入课表" and isinstance(event, GroupMessageEvent):
        _wait_import(bot, event, key, "确认导入")
        return f"群文件大家都能看到哦~ 确定要在这里导入吗？\n{_IMPORT_MINUTES} 分钟内回复「确认」或「取消」"
    if command != "上传":
        _wait_import(bot, event, key)
        guide = (
            "" if isinstance(event, GroupMessageEvent) else "打开 XDYou → 日程表 → 右上角 ⋮ → 生成日历文件\n"
        )
        return guide + f"{_IMPORT_MINUTES} 分钟内把课表文件发给我就好啦~ 回复「取消」退出。"
    _cancel(key)  # Snowluma can deliver both a file segment and a group upload notice.
    uid = event.user_id
    token = _imports[uid] = object()
    try:
        table = await asyncio.wait_for(receive_file(bot, event), timeout=20)
    except (
        ActionFailed,
        ApiNotAvailable,
        NetworkError,
        httpx.HTTPError,
        OSError,
        asyncio.TimeoutError,
    ) as exc:
        logger.warning("课表附件读取失败：{}", type(exc).__name__)
        error = READ_FAILED
    except ValueError as exc:
        error = str(exc)
    else:
        error = ""
    finally:
        current = _imports.get(uid) is token
        if current:
            del _imports[uid]
    # No await between the ownership check and the atomic replacement.
    if not current or not enabled(event):
        return ""
    if error:
        if key in _pending:
            return ""
        _wait_import(bot, event, key)
        return f"{error}，{_IMPORT_MINUTES} 分钟内直接重发一份试试吧~"
    user = store.load(uid)
    user.replace(table, _now())
    store.save(user)
    count = len({c.name for c in table.courses})
    return f"已导入 {count} 门课啦~ 发 /课表 看看今天上什么吧！"


async def _handle(bot: Bot, event: Event, command: str, arg: str) -> None:
    key = (event.self_id, event.get_session_id())
    if command == "取消":
        _cancel(key)
        return await _respond(bot, event, "好吧，那就不调啦~" if arg == "确认交换" else "好哒，不导啦~")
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
    if command == "课表":
        if not user.table:
            return await _card(bot, event, "help", help_view(config), config, now)
        command = "今日课表"
    if command == "清除课表":
        _cancel(key)
        _imports.pop(event.user_id, None)
        user.replace(None, now)
        reply = "课表清掉啦~ 昵称、签名和隐私设置都还留着哦。"
    elif command == "课表隐私":
        if arg in ("开启", "开", "隐藏", "隐"):
            user.show_details = False
        elif arg in ("关闭", "关", "显示", "显"):
            user.show_details = True
        else:
            if user.show_details:
                reply = "群里能看到老师和教室哦~ 想藏起来就发 /课表隐私 开启"
            else:
                reply = "老师和教室都藏好啦~ 想恢复就发 /课表隐私 关闭"
            return await _respond(bot, event, reply)
        reply = (
            "群里又能看到老师和教室啦~"
            if user.show_details
            else "帮你把老师和教室藏好啦~ 你自己私聊查课照常能看哦。"
        )
    elif command in ("课表设置昵称", "课表设置签名"):
        label = command[-2:]
        limit = 20 if label == "昵称" else 30
        if "\n" in arg or "\r" in arg:
            raise ValueError(f"{label}只能写一行哦，去掉换行再发吧~")
        if len(arg) > limit:
            raise ValueError(f"写不下啦，{label}最多 {limit} 字哦~")
        if label == "昵称":
            user.nickname = arg
            reply = f"好哒，以后就叫你『{arg}』啦~" if arg else "昵称换回默认的啦~"
        else:
            user.signature = arg
            reply = "新签名挂上啦~" if arg else "签名擦掉啦~"
    else:
        cal = Calendar(user, config)
        if command == "翘课":
            reply = cal.skip(now)
        elif command == "取消翘课":
            reply = cal.cancel_skip(now)
        elif command == "调课":
            parts = arg.split()
            if len(parts) == 1:
                parts.insert(0, "今天")
            if len(parts) != 2:
                raise ValueError("想把今天的课挪到明天？试试 /调课 明天")
            source, target = (parse_day(p, cal, now.date()) for p in parts)
            try:
                cal.move(source, target)
            except SwapRequired as exc:
                _wait_swap(key, (source, target), user.imported_at)
                return await _respond(bot, event, str(exc))
            reply = f"挪好啦~ {source:%m-%d} 的课调到 {target:%m-%d} 啦！"
        elif command == "确认交换":
            pending = _pending.get(key)
            _cancel(key)
            if not pending or not pending.move or pending.imported_at != user.imported_at:
                raise ValueError("课表刚换过哦，麻烦再发一次 /调课 吧~")
            source, target = pending.move
            cal.move(source, target, confirmed=True)
            reply = f"换好啦~ {source:%m-%d} 和 {target:%m-%d} 的课对调了！"
        elif command == "撤销调课":
            if not user.moves:
                raise ValueError("你还没调过课呢~")
            day = parse_day(arg, cal, now.date()) if arg else user.moves[-1].target
            cal.undo(day)
            reply = f"{day:%m-%d} 的调课已撤销，换回来啦~"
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
        await _respond(bot, event, "课表这边出了点小状况，麻烦叫管理员来看看吧~")
    except ValueError as exc:
        await _respond(bot, event, str(exc))
