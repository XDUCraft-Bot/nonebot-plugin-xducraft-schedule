import json
from datetime import date, datetime, timedelta

import pytest

from xducraft_schedule.configuration import ScheduleConfig
from xducraft_schedule.importer import MAX_BYTES, import_ics, parse_upload
from xducraft_schedule.models import SHANGHAI, Move, Profile
from xducraft_schedule.privacy import group_view, permitted
from xducraft_schedule.queries import parse_query, personal_view
from xducraft_schedule.reschedule import Calendar, SwapRequired
from xducraft_schedule.views import text_view

NOW = datetime(2026, 9, 7, 8, 30, tzinfo=SHANGHAI)
DAY = NOW.date()
ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART;TZID=Asia/Shanghai:20260907T080000
DTEND;TZID=Asia/Shanghai:20260907T095000
RRULE:FREQ=WEEKLY;BYDAY=MO;UNTIL=20260922
SUMMARY:数学@A101
DESCRIPTION:课程名称：数学 - 老师：张老师,李老师
END:VEVENT
BEGIN:VEVENT
DTSTART:20260921T000000Z
DTEND:20260921T015000Z
RRULE:FREQ=WEEKLY;COUNT=2
SUMMARY:数学
LOCATION:A101
DESCRIPTION:课程名称：数学 - 老师：张老师,李老师
END:VEVENT
END:VCALENDAR"""


def profile(uid=10001):
    return Profile(
        user_id=uid, nickname="测试昵称", signature="个人签名", table=import_ics(ICS), imported_at=NOW
    )


def test_ics_split_timezone_dedup_exceptions():
    table = import_ics(ICS)
    assert table.semester_start == DAY
    (course,) = table.courses
    assert (course.name, course.teacher, course.location) == ("数学", "张老师,李老师", "A101")
    assert (course.weeks, course.start_time, course.end_time) == ([1, 2, 3, 4], "08:00", "09:50")
    table = import_ics(
        ICS.replace("BYDAY=MO;", "BYDAY=MO,WE;\n UNTIL=20260922\nEXDATE:20260914T080000\nX-IGNORE:")
    )
    assert {c.day: c.weeks for c in table.courses} == {1: [1, 3, 4], 3: [1, 2]}


@pytest.mark.parametrize("name,room", [("数学@A101", ""), ("数学 ＠ A101", "B202")])
def test_native_summary_room_is_private_in_all_public_views(name, room):
    native = {
        "semesterStart": "2026-09-07",
        "courses": [
            {"name": name, "location": room, "day": 1, "startTime": "8:00", "endTime": "09:00", "weeks": [1]}
        ],
    }
    user = profile()
    user.replace(parse_upload("native.json", json.dumps(native).encode()), NOW)
    config = ScheduleConfig()
    cal = Calendar(user, config)
    user.show_details = False
    private = text_view(*personal_view(cal, "我", "今日课表", NOW, True))
    assert (room or "A101") in private
    for query in ("今日课表", "本周课表"):
        _, data = personal_view(cal, "我", query, NOW, False)
        assert "数学" in str(data) and "A101" not in str(data) and "B202" not in str(data)
    for foreign in (False, True):
        user.show_details = foreign
        view = group_view(
            [user], {} if foreign else {10001: {}}, config, NOW, 1, global_view=foreign, superuser=False
        )
        assert "数学" in text_view("group", view)
        assert "A101" not in str(view) and "B202" not in str(view)


def test_native_json_rejects_bad_times_and_ignores_identity():
    native = {
        "userId": "99999",
        "show_details": True,
        "semesterStart": "2026-09-07",
        "tableName": "秋季",
        "courses": [{"name": "数学", "startTime": "8:00", "endTime": "09:00", "day": 1, "weeks": [1]}],
    }
    data = parse_upload("x.json", json.dumps(native).encode())
    assert data.table_name == "秋季" and data.courses[0].start_time == "08:00"
    assert "userId" not in data.model_dump()
    native["courses"][0]["endTime"] = "07:30"
    with pytest.raises(ValueError, match="课表我没看懂"):
        parse_upload("x.json", json.dumps(native).encode())
    with pytest.raises(ValueError, match="2 MiB"):
        parse_upload("x.ics", b"x" * (MAX_BYTES + 1))
    with pytest.raises(ValueError, match="课表我没看懂"):
        parse_upload("x.ics", b"BEGIN:VCALENDAR\nEND:VCALENDAR")


@pytest.mark.parametrize(
    "expression, expected, whole",
    [
        ("本周三", date(2026, 9, 9), False),
        ("下星期天", date(2026, 9, 20), False),
        ("第2周 星期一", date(2026, 9, 14), False),
        ("2 1", date(2026, 9, 14), False),
        ("九月十日", date(2026, 9, 10), False),
        ("1-3", date(2027, 1, 3), False),
        ("第3周课表", date(2026, 9, 21), True),
        ("下周", date(2026, 9, 14), True),
    ],
)
def test_queries(expression, expected, whole):
    assert parse_query(expression, Calendar(profile(), ScheduleConfig()), DAY) == (expected, whole)


def test_cross_week_school_move_swap_and_undo():
    user = profile()
    user.table.courses.append(user.table.courses[0].model_copy(update={"name": "语文", "day": 2}))
    config = ScheduleConfig(school_moves=[{"source": "2026-09-07", "target": "2026-09-19"}])
    cal = Calendar(user, config)
    target = date(2026, 9, 19)
    assert cal.courses(DAY) == [] and cal.courses(target)[0].name == "数学"
    other = DAY + timedelta(days=1)
    with pytest.raises(SwapRequired):
        cal.move(target, other)
    cal.move(target, other, confirmed=True)
    changed = Calendar(user, config)
    assert changed.courses(target)[0].name == "语文" and changed.courses(other)[0].name == "数学"
    changed.undo(other)
    assert Calendar(user, config).courses(target)[0].name == "数学"
    assert Calendar(user, ScheduleConfig()).courses(DAY)[0].name == "数学"


@pytest.mark.parametrize("outside", [DAY - timedelta(days=1), DAY + timedelta(weeks=4), date(2027, 3, 1)])
def test_out_of_term_moves_do_not_remove_lessons_or_extend_the_term(outside):
    user = profile()
    cal = Calendar(user, ScheduleConfig())
    for source, target in [(DAY, outside), (outside, DAY)]:
        with pytest.raises(ValueError, match="本学期"):
            cal.move(source, target, confirmed=True)
    assert not user.moves
    # Existing overrides can become invalid after an administrator corrects the start date.
    user.moves.append(Move(source=DAY, target=outside))
    restored = Calendar(user, ScheduleConfig())
    assert restored.courses(DAY) and not restored.courses(outside) and restored.end == cal.end
    if abs((outside - DAY).days) <= 182:
        config = ScheduleConfig(school_moves=[{"source": DAY, "target": outside}])
        calendar = Calendar(profile(), config)
        assert calendar.courses(DAY) and not calendar.courses(outside) and calendar.end == cal.end
    else:
        with pytest.raises(ValueError, match="同一学期"):
            ScheduleConfig(school_moves=[{"source": DAY, "target": outside}])


def test_school_move_applies_by_individual_term_including_last_sunday():
    last = DAY + timedelta(days=27)
    config = ScheduleConfig(school_moves=[{"source": DAY, "target": last}])
    full = Calendar(profile(), config)
    assert full.courses(last) and not full.courses(DAY)
    shorter = profile(10002)
    shorter.table.courses[0].weeks = [1, 2]
    short = Calendar(shorter, config)
    assert short.courses(DAY) and not short.courses(last)
    user = profile()
    Calendar(user, ScheduleConfig()).move(DAY, last)
    assert Calendar(user, ScheduleConfig()).courses(last)[0].name == "数学"


def test_skip_overlap_and_expiry_do_not_delete_classes():
    user = profile()
    config = ScheduleConfig()
    cal = Calendar(user, config)

    def card(now):
        return group_view([user], {10001: {}}, config, now, 10001, global_view=False, superuser=False)[
            "members"
        ][0]

    assert card(NOW)["remainingTime"] == "1 小时20 分钟"
    assert card(NOW - timedelta(hours=1))["status"] == "未开始"
    cal.skip(NOW - timedelta(hours=1))
    assert card(NOW)["status"] == "翘课中"
    assert card(NOW.replace(hour=9, minute=50))["status"] == "已结束"
    assert card(NOW + timedelta(days=7))["status"] == "上课中"
    user.table.courses.append(user.table.courses[0].model_copy(update={"name": "冲突课程"}))
    assert card(NOW + timedelta(days=7))["status"] == "分身中"
    assert card(NOW - timedelta(days=1))["status"] == "学期未开始"
    assert card(NOW + timedelta(days=30))["status"] == "学期结束"
    assert not group_view([user], {}, config, NOW + timedelta(days=60), 1, global_view=True, superuser=True)[
        "members"
    ]


@pytest.mark.parametrize(
    "mode, admin, member, blurred",
    [
        ("nonadmin", False, False, True),
        ("nonadmin", False, True, False),
        ("nonadmin", True, False, False),
        ("everyone", True, True, False),
        ("everyone", True, False, True),
        ("off", False, False, False),
    ],
)
def test_foreign_member_privacy(mode, admin, member, blurred):
    user = profile()
    view = group_view(
        [user],
        {10001: {}} if member else {},
        ScheduleConfig(global_schedule_privacy=mode),
        NOW,
        20001,
        global_view=True,
        superuser=admin,
    )
    (card,) = view["members"]
    assert card["blurNickname"] == card["blurAvatar"] == blurred
    text = text_view("group", view)
    assert ("测试昵称" in text) == ("A101" in text) == ("张老师" in text) == (not blurred)
    assert "数学" in text
    if blurred:
        assert "张老师" not in str(view) and "A101" not in str(view)
    user.show_details = False
    view = group_view(
        [user], {}, ScheduleConfig(global_schedule_privacy=mode), NOW, 1, global_view=True, superuser=admin
    )
    assert "张老师" not in str(view) and "A101" not in str(view)
    cal = Calendar(user, ScheduleConfig())
    assert "A101" in text_view(*personal_view(cal, "我", "今日", NOW, True))
    assert "A101" not in text_view(*personal_view(cal, "我", "本周", NOW, False))


@pytest.mark.parametrize("global_view", [True, False])
def test_remaining_classes_first_and_sort_options(global_view):
    users = [profile(i) for i in range(10001, 10009)]
    ended, free, upcoming, current, skipping, overlapping, future, past = users
    ended.table.courses[0].end_time = "08:25"
    free.table.courses[0].day = 2
    upcoming.table.courses[0].start_time = "08:31"
    current.table.courses[0].end_time = "08:45"
    skipping.table.courses[0].start_time = "07:30"
    skipping.skip_until = NOW + timedelta(minutes=80)
    overlapping.table.courses[0].start_time = "07:45"
    overlapping.table.courses.append(current.table.courses[0].model_copy(update={"end_time": "08:40"}))
    future.table.semester_start += timedelta(weeks=1)
    past.table.semester_start -= timedelta(weeks=4)
    members = {p.user_id: {} for p in users}

    def order(**options):
        data = group_view(
            users, members, ScheduleConfig(**options), NOW, 10001, global_view=global_view, superuser=False
        )
        return [card["user_id"] for card in data["members"]]

    assert order() == [10005, 10006, 10004, 10003, 10001, 10002, 10007, 10008]
    assert order(sort_mode="timeDistance") == [10006, 10004, 10005, 10003, 10001, 10002, 10007, 10008]
    assert order(sort_mode="userId") == list(range(10001, 10009))


def test_permissions_and_scoped_correction():
    for mode in ("superadmin", "superadmin_admin", "everyone"):
        assert permitted(mode, True, None)
        assert permitted(mode, False, "admin") == (mode != "superadmin")
        assert permitted(mode, False, "owner") == (mode != "superadmin")
        assert permitted(mode, False, "member") == (mode == "everyone")
    conf = ScheduleConfig(corrections=[{"qq": "10001", "original": DAY, "start": "2026-08-31"}])
    assert Calendar(profile(), conf).week(DAY) == 2
    assert Calendar(profile(10002), conf).week(DAY) == 1
