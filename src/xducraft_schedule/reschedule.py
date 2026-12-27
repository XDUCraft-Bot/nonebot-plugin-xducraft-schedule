"""Resolve personal -> school -> original dates without rewriting recurring courses."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from .configuration import ScheduleConfig
from .models import Course, Move, Profile


class SwapRequired(ValueError):
    pass


class Calendar:
    def __init__(self, profile: Profile, config: ScheduleConfig):
        table = profile.table
        if not table:
            raise ValueError("还没有课表。发 /导入课表 添加。")
        self.profile = profile
        self.table = table
        self.start = next(
            (
                c.start
                for c in config.corrections
                if c.qq == str(profile.user_id) and c.original == table.semester_start
            ),
            table.semester_start,
        )
        self.school: dict[date, date] = {}
        self.personal: dict[date, date] = {}
        # Only the original timetable defines the term, never an override.
        self.end = self.start + timedelta(days=max(c.weeks[-1] for c in table.courses) * 7 - 1)
        for move in config.school_moves:
            if self._within_term(move.source, move.target) and self.original(move.source):
                self.school[move.target] = move.source
                self.school[move.source] = move.target
        for move in profile.moves:
            if self._within_term(move.source, move.target):
                self.personal[move.target] = move.source
                self.personal[move.source] = move.target

    def _within_term(self, source: date, target: date) -> bool:
        return self.start <= source <= self.end and self.start <= target <= self.end

    def week(self, day: date) -> int:
        return (day - self.start).days // 7 + 1

    def original(self, day: date) -> list[Course]:
        week = self.week(day)
        return [c for c in self.table.courses if c.day == day.isoweekday() and week in c.weeks]

    def origin(self, day: date) -> date:
        day = self.personal.get(day, day)
        return self.school.get(day, day)

    def courses(self, day: date) -> list[Course]:
        return self.original(self.origin(day))

    def move(self, source: date, target: date, *, confirmed: bool = False) -> None:
        if source == target:
            raise ValueError("两个日期相同")
        if not self._within_term(source, target):
            raise ValueError(f"调课日期须在本学期内：{self.start} 至 {self.end}")
        if source in self.personal or target in self.personal:
            raise ValueError("日期已有调课，请先撤销")
        if not self.courses(source):
            raise ValueError("原日期没有课程")
        if not confirmed and self.courses(target):
            raise SwapRequired(f"互换 {source:%m-%d} 和 {target:%m-%d} 的课？回“确认”或“取消”。")
        self.profile.moves.append(Move(source=source, target=target))
        self.profile.skip_until = None

    def undo(self, day: date) -> None:
        for move in self.profile.moves:
            if day in (move.source, move.target):
                self.profile.moves.remove(move)
                self.profile.skip_until = None
                return
        raise ValueError("当天没有个人调课记录")

    def skip(self, now: datetime) -> str:
        if self.skipping(now):
            raise ValueError("已开启翘课模式")
        clock = now.strftime("%H:%M")
        target = next((c for c in self.courses(now.date()) if c.end_time > clock), None)
        if not target:
            raise ValueError("今天没有剩余课程")
        self.profile.skip_until = datetime.combine(
            now.date(), time.fromisoformat(target.end_time), now.tzinfo
        )
        return f"已开启翘课模式，{target.end_time} 自动取消"

    def skipping(self, now: datetime) -> bool:
        return self.profile.skip_until is not None and now < self.profile.skip_until
