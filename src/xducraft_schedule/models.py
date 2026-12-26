"""Persisted per-QQ data. Uploaded files can only supply Timetable fields."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
    model_validator,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
Week = Annotated[StrictInt, Field(ge=1, le=53)]


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def split_course_name(name: str) -> tuple[str, str]:
    """Upstream native exports can retain the ICS summary as 课程名@教室."""
    title, _, room = name.replace("＠", "@").partition("@")
    return title.strip(), room.strip()


class Course(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=160)
    teacher: str = Field(default="", max_length=200)
    location: str = Field(default="", max_length=160)
    day: StrictInt = Field(ge=1, le=7)
    start_time: str = Field(validation_alias=AliasChoices("start_time", "startTime"))
    end_time: str = Field(validation_alias=AliasChoices("end_time", "endTime"))
    weeks: list[Week] = Field(min_length=1, max_length=53)

    @model_validator(mode="before")
    @classmethod
    def separate_location(cls, data):
        if (
            isinstance(data, dict)
            and isinstance(name := data.get("name"), str)
            and ("@" in name or "＠" in name)
        ):
            title, room = split_course_name(name)
            return {**data, "name": title, "location": data.get("location") or room}
        return data

    @field_validator("start_time", "end_time")
    @classmethod
    def clock(cls, value: str) -> str:
        if not re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", value, re.ASCII):
            raise ValueError("课程时间格式应为 HH:MM")
        return value.zfill(5)

    @model_validator(mode="after")
    def validate_course(self):
        if self.end_time <= self.start_time:
            raise ValueError("下课时间必须晚于上课时间")
        self.weeks = sorted(set(self.weeks))
        return self


class Timetable(BaseModel):
    table_name: str = Field(
        default="课程表", max_length=100, validation_alias=AliasChoices("table_name", "tableName")
    )
    semester_start: date = Field(validation_alias=AliasChoices("semester_start", "semesterStart"))
    courses: list[Course] = Field(min_length=1, max_length=512)

    @field_validator("semester_start")
    @classmethod
    def valid_start(cls, value: date) -> date:
        if not 2000 <= value.year <= 2100:
            raise ValueError("学期日期超出范围")
        return monday(value)

    @model_validator(mode="after")
    def order(self):
        self.courses.sort(key=lambda c: (c.start_time, c.end_time, c.name))
        return self


class Move(BaseModel):
    source: date
    target: date


class Profile(BaseModel):
    user_id: int = Field(gt=0)
    nickname: str = Field(default="", max_length=20)
    signature: str = Field(default="", max_length=30)
    show_details: bool = True
    table: Timetable | None = None
    imported_at: datetime | None = None
    moves: list[Move] = Field(default_factory=list)
    skip_until: datetime | None = None

    def replace(self, table: Timetable | None, now: datetime) -> None:
        self.table = table
        self.imported_at = now if table else None
        self.moves.clear()
        self.skip_until = None
