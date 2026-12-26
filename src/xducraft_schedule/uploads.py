"""Only consume attachments in a pending import, never paths or URLs typed by users."""

from __future__ import annotations

import asyncio
import base64
from ipaddress import ip_address
from pathlib import Path

import httpx
from nonebot.adapters.onebot.v11 import Bot, GroupUploadNoticeEvent, MessageEvent
from nonebot.adapters.onebot.v11.exception import ActionFailed, ApiNotAvailable

from .importer import MAX_BYTES, parse_upload
from .models import Timetable


def _read_file(path: str) -> bytes:
    with Path(path).open("rb") as stream:
        return stream.read(MAX_BYTES + 1)


async def _download(url: str) -> bytes:
    # Only the protocol endpoint can supply the download URL. QQ also issues literal CDN IPs.
    link = httpx.URL(url)
    try:
        trusted = ip_address(link.host).is_global
    except ValueError:
        trusted = link.host.endswith((".qq.com", ".qpic.cn", ".qqmail.com", ".qq.com.cn"))
    if not trusted or link.scheme not in ("http", "https") or link.port not in (None, 80, 443):
        raise ValueError("无法使用该下载地址，请重新发送文件")
    async with (
        httpx.AsyncClient(timeout=10, trust_env=False) as client,
        client.stream("GET", link) as response,
    ):
        response.raise_for_status()
        content = bytearray()
        async for block in response.aiter_bytes(65536):
            if len(content) + len(block) > MAX_BYTES:
                raise ValueError("课表文件不能超过 2 MiB")
            content.extend(block)
        return bytes(content)


async def receive_file(bot: Bot, event: MessageEvent | GroupUploadNoticeEvent) -> Timetable:
    if isinstance(event, GroupUploadNoticeEvent):
        file = event.file
        name, file_id, size = file.name, file.id, file.size
    else:
        data = next(seg.data for seg in event.get_message() if seg.type == "file")
        name = str(data.get("name") or data.get("file") or data.get("file_name") or "")
        file_id = data.get("file_id") or data.get("id")
        size = int(data.get("file_size") or data.get("size") or 0)
    if not file_id or not name.lower().endswith((".ics", ".json")):
        raise ValueError("请发送 .ics 或原生 .json 课表文件")
    if size > MAX_BYTES:
        raise ValueError("课表文件不能超过 2 MiB")
    if isinstance(event, GroupUploadNoticeEvent):
        try:
            info = await bot.get_group_file_url(
                group_id=event.group_id, file_id=file_id, busid=event.file.busid
            )
        except (ActionFailed, ApiNotAvailable):
            info = {}
    else:
        info = {}
    if not info.get("url"):
        info = await bot.get_file(file_id=file_id)
    if info.get("base64"):
        if len(info["base64"]) > 4 * ((MAX_BYTES + 2) // 3):
            raise ValueError("课表文件不能超过 2 MiB")
        content = base64.b64decode(info["base64"], validate=True)
    elif info.get("file") and Path(info["file"]).is_absolute() and Path(info["file"]).is_file():
        content = await asyncio.to_thread(_read_file, info["file"])
    elif info.get("url"):
        content = await _download(info["url"])
    else:
        raise ValueError("协议端未返回文件，请重新发送")
    return await asyncio.to_thread(parse_upload, name, content)
