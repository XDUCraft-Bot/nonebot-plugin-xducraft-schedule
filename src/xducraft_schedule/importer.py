"""ICS and upstream native JSON. No user identity or settings come from files."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .models import SHANGHAI, Course, Timetable, monday, split_course_name

MAX_BYTES = 2 * 1024 * 1024
TOO_LARGE = "文件太大啦，最多只能收 2 MiB"
UNSUPPORTED_FILE = "我只认识 ICS 和 JSON 文件哦"
_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


def _time(field: tuple[str, str]) -> datetime:
    params, stamp = field
    match = re.search(r';TZID="?([^;"]+)', params, re.IGNORECASE)
    zone = timezone.utc if stamp.endswith("Z") else ZoneInfo(match[1]) if match else SHANGHAI
    stamp = stamp.removesuffix("Z")
    if not re.fullmatch(r"\d{8}T\d{4}(?:\d{2})?", stamp):
        raise ValueError("缺少课程时间")
    dt = datetime.strptime(stamp, "%Y%m%dT%H%M%S" if len(stamp) == 15 else "%Y%m%dT%H%M")
    return dt.replace(tzinfo=zone).astimezone(SHANGHAI)


def _dates(start: datetime, rule: str):
    if not rule:
        yield start.date()
        return
    options = dict(part.split("=", 1) for part in rule.upper().split(";") if part)
    if options.pop("FREQ", "") != "WEEKLY":
        raise ValueError("仅支持按周重复的课程")
    interval = int(options.pop("INTERVAL", "1"))
    count = int(options.pop("COUNT", "371"))
    end = options.pop("UNTIL", "")
    if end and len(end) == 8:
        until = datetime.strptime(end, "%Y%m%d").date()
    elif end:
        instant = _time(("", end))
        until = instant.date() - timedelta(days=int(instant.time() < start.time()))
    else:
        until = start.date() + timedelta(days=370)
    days = options.pop("BYDAY", _WEEKDAYS[start.weekday()]).split(",")
    if (
        interval not in range(1, 54)
        or not 0 < count <= 371
        or len(days) > 7
        or options.pop("WKST", "MO") != "MO"
        or options
        or (until - start.date()).days > 371
    ):
        raise ValueError("无效的课程周期")
    weekdays = sorted({_WEEKDAYS.index(d) for d in days})
    first = monday(start.date())
    for week in range(0, 54, interval):
        for weekday in weekdays:
            day = first + timedelta(days=week * 7 + weekday)
            if day > until or not count:
                return
            if day >= start.date():
                yield day
                count -= 1


def _unescape(text: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m[1].lower() == "n" else m[1], text).strip()


def _events(text: str):
    # Unfold before interpreting attributes; ignore timezone definitions and alarms.
    lines = re.sub(r"\r?\n[ \t]", "", text).strip().splitlines()
    if not lines or lines[0].upper() != "BEGIN:VCALENDAR" or lines[-1].upper() != "END:VCALENDAR":
        raise ValueError("不是完整的日历")
    event = None
    for line in lines:
        key, _, value = line.partition(":")
        name = key.partition(";")[0].upper()
        if line.upper() == "BEGIN:VEVENT":
            event = {}
        elif line.upper() == "END:VEVENT" and event is not None:
            yield event
            event = None
        elif event is not None and name in (
            "DTSTART",
            "DTEND",
            "SUMMARY",
            "LOCATION",
            "DESCRIPTION",
            "RRULE",
            "EXDATE",
            "RDATE",
            "STATUS",
        ):
            event.setdefault(name, []).append((key, value.strip()))
    if event is not None:
        raise ValueError("日历不完整")


def import_ics(text: str) -> Timetable:
    merged: dict[tuple, set[date]] = {}
    total = 0
    for index, fields in enumerate(_events(text)):
        if index >= 2048:
            raise ValueError("课表事件过多")

        def value(field, event=fields):
            return event[field][0][1] if field in event else ""

        if value("STATUS").upper() == "CANCELLED" or "T" not in value("DTSTART"):
            continue
        start, finish = _time(fields["DTSTART"][0]), _time(fields["DTEND"][0])
        if finish.date() != start.date() or finish <= start:
            raise ValueError("课程时间不合法")
        title, room = split_course_name(_unescape(value("SUMMARY")))
        location = _unescape(value("LOCATION")) or room
        description = _unescape(value("DESCRIPTION"))
        match = re.search(r"(?:老师|教师)\s*[:：]\s*([^\n]*)", description)
        teacher = match[1].strip() if match else ""
        dates = set(_dates(start, value("RRULE")))
        for key, add in [("RDATE", True), ("EXDATE", False)]:
            for params, stamps in fields.get(key, []):
                for stamp in stamps.split(","):
                    when = (
                        _time((params, stamp)).date()
                        if "T" in stamp
                        else datetime.strptime(stamp, "%Y%m%d").date()
                    )
                    (dates.add if add else dates.discard)(when)
        total += len(dates)
        if total > 8192:
            raise ValueError("课程数量过多")
        times = start.strftime("%H:%M"), finish.strftime("%H:%M")
        for day in dates:
            key = (title, teacher, location, day.isoweekday(), *times)
            merged.setdefault(key, set()).add(day)
    if not merged:
        raise ValueError("未找到课程")
    first = monday(min(min(days) for days in merged.values()))
    courses = [
        Course(
            name=name,
            teacher=teacher,
            location=room,
            day=weekday,
            start_time=start,
            end_time=end,
            weeks=[(d - first).days // 7 + 1 for d in days],
        )
        for (name, teacher, room, weekday, start, end), days in merged.items()
    ]
    return Timetable(table_name="ICS 课程表", semester_start=first, courses=courses)


def parse_upload(name: str, content: bytes) -> Timetable:
    if len(content) > MAX_BYTES:
        raise ValueError(TOO_LARGE)
    try:
        text = content.decode("utf-8-sig")
        if name.lower().endswith(".json"):
            return Timetable.model_validate_json(text)
        if name.lower().endswith(".ics"):
            return import_ics(text)
    except (ValueError, KeyError, OverflowError) as exc:
        raise ValueError("这份课表我没看懂诶") from exc
    raise ValueError(UNSUPPORTED_FILE)
