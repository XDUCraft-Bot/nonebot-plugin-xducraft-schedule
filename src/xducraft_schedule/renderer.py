"""One lazily launched Chromium; no remote resources in rendered pages."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path

import httpx
from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateError
from nonebot.log import logger
from playwright.async_api import Error, async_playwright

_ROOT = Path(__file__).parent
_TEMPLATES = Environment(
    loader=FileSystemLoader(_ROOT / "templates"), autoescape=True, undefined=StrictUndefined
)
_FONTS = {"pixel": "unifont.otf", "round": "ChillRoundFRegular.ttf"}
_WIDTHS = {"week": 900, "info": 800, "day": 800, "help": 1080}
_lock = asyncio.Lock()
_slots = asyncio.Semaphore(2)
_runtime = None
_browser = None


async def close() -> None:
    global _runtime, _browser
    if _runtime is not None:
        runtime, _runtime, _browser = _runtime, None, None
        await runtime.stop()


async def _get_browser():
    global _runtime, _browser
    async with _lock:
        if _runtime is None:
            _runtime = await async_playwright().start()
        if _browser is None or not _browser.is_connected():
            _browser = await _runtime.chromium.launch(timeout=10000)
        return _browser


async def _avatars(rows: list[dict]) -> None:
    limit = asyncio.Semaphore(12)
    async with httpx.AsyncClient(timeout=2.5) as client:

        async def fetch(row):
            uid = int(row["user_id"])
            async with limit:
                try:
                    response = await client.get(
                        "https://q1.qlogo.cn/g", params={"b": "qq", "nk": uid, "s": 100}
                    )
                except httpx.HTTPError:
                    return
                if response.is_success and response.content.startswith((b"\xff\xd8", b"\x89PNG")):
                    mime = "jpeg" if response.content[0] == 255 else "png"
                    row["avatar"] = f"data:image/{mime};base64," + base64.b64encode(response.content).decode(
                        "ascii"
                    )

        await asyncio.gather(*(fetch(row) for row in rows))


async def _resources(route):
    url = route.request.url
    for font in _FONTS.values():
        if url == "https://schedule.invalid/" + font:
            await route.fulfill(path=_ROOT / "fonts" / font, headers={"Access-Control-Allow-Origin": "*"})
            return
    await route.abort()


async def render(kind: str, data: dict, font: str) -> bytes | None:
    async with _slots:
        try:
            browser = await _get_browser()
            rows = [data] if kind == "info" else data.get("members", [])
            for row in rows:
                row["avatar"] = ""
            if rows:
                try:
                    await asyncio.wait_for(_avatars(rows), timeout=4)
                except asyncio.TimeoutError:
                    pass  # Initials replace unavailable QQ avatars.
            source = _TEMPLATES.get_template(kind + ".html").render(
                **data,
                _fontInlineUrl="https://schedule.invalid/" + _FONTS[font],
                _fontFormat="opentype" if font == "pixel" else "truetype",
            )
            width = data["canvasWidth"] if kind == "group" else _WIDTHS[kind]
            page = await browser.new_page(viewport={"width": width, "height": 100}, java_script_enabled=False)
            try:
                page.set_default_timeout(10000)
                await page.route("**/*", _resources)
                await page.set_content(source)
                await page.evaluate("document.fonts.ready")
                if await page.evaluate("document.documentElement.scrollHeight") > 15000:
                    return None
                return await page.screenshot(full_page=True, animations="disabled")
            finally:
                await page.close()
        except (Error, OSError, TemplateError) as exc:
            logger.warning("课表图片生成失败（{}），使用文字回复", type(exc).__name__)
            return None
