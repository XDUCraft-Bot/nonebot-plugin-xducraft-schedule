"""One atomic profile per QQ account, separate from Core configuration."""

from __future__ import annotations

from pathlib import Path

from nonebot.log import logger
from pydantic import ValidationError
from xducraft_bot.shared.data_paths import plugin_data_dir

from .models import Profile


class ScheduleStore:
    def __init__(self, directory: Path):
        self.directory = directory

    def load(self, uid: int) -> Profile:
        try:
            content = (self.directory / f"{int(uid)}.json").read_bytes()
        except FileNotFoundError:
            return Profile(user_id=uid)
        return Profile.model_validate_json(content)

    def save(self, profile: Profile) -> None:
        path = self.directory / f"{profile.user_id}.json"
        if not profile.table and not profile.nickname and not profile.signature and profile.show_details:
            path.unlink(missing_ok=True)
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        try:
            temporary.write_text(profile.model_dump_json(), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def participants(self, members: dict[int, dict] | None) -> list[Profile]:
        result = []
        for path in self.directory.glob("*.json"):
            if not path.stem.isdecimal():
                continue
            uid = int(path.stem)
            if members is not None and uid not in members:
                continue
            try:
                profile = self.load(uid)
            except (OSError, ValidationError):
                logger.warning("课表：跳过无法读取的个人资料 {}", uid)
                continue
            if profile.table and profile.user_id == uid:
                result.append(profile)
        return result


store = ScheduleStore(plugin_data_dir("schedule", Path(__file__).parent / "data"))
