"""Natural date queries and the daily, weekly and profile views."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from .models import Course, monday
from .reschedule import Calendar

WEEKDAYS = "一二三四五六日"
_UNCLEAR_DATE = "这个日期我没看懂诶，试试「下周三」吧~"
_NUMBERS = {str(i): i for i in range(1, 32)}
for _n in range(1, 32):
    _digits = "零一二三四五六七八九"
    _NUMBERS[
        ("" if _n < 20 else _digits[_n // 10])
        + ("十" if _n >= 10 else "")
        + (_digits[_n % 10] if _n % 10 else "")
    ] = _n


def _number(value: str) -> int:
    if value.isdecimal():
        return int(value)
    if value not in _NUMBERS:
        raise ValueError(_UNCLEAR_DATE)
    return _NUMBERS[value]


def parse_query(text: str, calendar: Calendar, today: date) -> tuple[date, bool]:
    """Return the queried day (Monday for a whole week), and the whole-week flag."""
    text = re.sub(r"\s+", " ", text.strip()).removesuffix("课表")
    if text in ("今日", "今天", "明日", "明天", "昨天"):
        return today + timedelta(days={"今": 0, "明": 1, "昨": -1}[text[0]]), False
    text = text.replace("星期", "周").replace("礼拜", "周").replace("周天", "周日")
    weekday = r"([一二三四五六日1-7])"
    relative = re.fullmatch(r"([上本这下]?)周\s*" + weekday + "?", text)
    absolute = re.fullmatch(r"第?([0-9一二三四五六七八九十]{1,3})周(?:\s*周?" + weekday + ")?", text)
    numeric = re.fullmatch(r"(\d{1,2}) " + weekday, text)
    if relative or absolute or numeric:
        if relative:
            start = monday(today) + timedelta(weeks={"上": -1, "下": 1}.get(relative[1], 0))
            day = relative[2]
        else:
            match = absolute or numeric
            start = calendar.start + timedelta(weeks=_number(match[1]) - 1)
            day = match[2]
        if not calendar.start <= start <= calendar.end:
            raise ValueError(f"这学期只能查第 1 到第 {calendar.week(calendar.end)} 周哦~")
        if not day:
            return start, True
        index = WEEKDAYS.index(day) if day in WEEKDAYS else int(day) - 1
        return start + timedelta(days=index), False
    match = re.fullmatch(
        r"(?:(\d{4})[-/.年])?([\d一二三四五六七八九十]{1,3})[-/.月]([\d一二三四五六七八九十]{1,3})[日号]?",
        text,
    )
    if not match:
        raise ValueError(_UNCLEAR_DATE)
    month, day = _number(match[2]), _number(match[3])
    start = calendar.start
    year = int(match[1]) if match[1] else start.year + int((month, day) < (start.month, start.day))
    try:
        return date(year, month, day), False
    except ValueError:
        raise ValueError("日历上没有这一天啦！") from None


def parse_day(text: str, calendar: Calendar, today: date) -> date:
    day, whole = parse_query(text, calendar, today)
    if whole:
        raise ValueError("想调哪一天的课呀？比如「下周三」~")
    return day


def course_view(course: Course, show_details: bool) -> dict:
    # None means redacted, not missing. Never pass the protected values to either renderer.
    return {
        "name": course.name,
        "start_time": course.start_time,
        "end_time": course.end_time,
        "teacher": course.teacher if show_details else None,
        "location": (course.location or "未知地点") if show_details else None,
    }


def personal_view(cal: Calendar, name: str, text: str, now: datetime, private: bool) -> tuple[str, dict]:
    today = now.date()
    profile = cal.profile
    common = {
        "nickname": name,
        "signature": profile.signature,
        "updateTime": profile.imported_at.strftime("%Y-%m-%d %H:%M"),
    }
    if text == "我的课表":
        current = cal.week(today)
        week = "尚未开学" if current < 1 else "学期结束" if today > cal.end else f"第{current}周"
        names = {c.name for i in range(7) for c in cal.courses(monday(today) + timedelta(days=i))}
        return "info", dict(
            **common,
            user_id=profile.user_id,
            tableName=cal.table.table_name,
            semesterStart=cal.start.isoformat(),
            currentWeek=week,
            totalCourses=len({c.name for c in cal.table.courses}),
            thisWeekCourses=len(names),
            tips="教师和教室：" + ("显示" if profile.show_details else "隐藏"),
        )
    target, whole = parse_query(text, cal, today)
    if target < cal.start or target > cal.end:
        if target == today:
            if today < cal.start:
                raise ValueError(f"还没开学呢，假期续费中~ {cal.start} 开学哦！")
            raise ValueError("这学期的课上完啦~ 有新课表了就私信发 /导入课表 吧！")
        raise ValueError(f"这天不在本学期哦~ 课表从 {cal.start} 到 {cal.end}。")

    def for_day(day):
        origin = cal.origin(day)
        return [
            {
                **course_view(c, private or profile.show_details),
                "rescheduled": day != origin,
                "original_date": origin.strftime("%m-%d"),
            }
            for c in cal.courses(day)
        ]

    common["week"] = cal.week(target)
    if whole:
        days = [
            {
                "label": "周" + WEEKDAYS[d.weekday()],
                "date": d.strftime("%m-%d"),
                "isToday": d == today,
                "courses": for_day(d),
            }
            for d in (target + timedelta(days=i) for i in range(7))
        ]
        return "week", dict(**common, dateRange=f"{target:%m-%d} 至 {days[-1]['date']}", days=days)
    courses = for_day(target)
    return "day", dict(
        **common,
        weekday=WEEKDAYS[target.weekday()],
        date=target.isoformat(),
        courses=courses,
        hasRescheduled=any(c["rescheduled"] for c in courses),
    )
