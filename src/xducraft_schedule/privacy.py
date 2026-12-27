"""Build the same filtered list for PNG and text responses."""

from __future__ import annotations

from datetime import datetime

from .configuration import ScheduleConfig
from .models import Profile
from .queries import WEEKDAYS, course_view
from .reschedule import Calendar

STATUS_COLORS = {
    "上课中": "#B13333",
    "分身中": "#D81B60",
    "翘课中": "#DB6F2D",
    "未开始": "#3949AB",
    "已结束": "#379151",
    "无课程": "#7F7F7F",
    "学期未开始": "#9575CD",
    "学期结束": "#6C757D",
}
_STATUS_ORDER = {s: i for i, s in enumerate(STATUS_COLORS)}


def permitted(mode: str, superuser: bool, role: str | None) -> bool:
    return superuser or mode == "everyone" or (mode == "superadmin_admin" and role in ("owner", "admin"))


def _minutes(clock: str) -> int:
    return int(clock[:2]) * 60 + int(clock[3:])


def _duration(minutes: int) -> str:
    hours, minutes = divmod(minutes, 60)
    return (f"{hours} 小时" if hours else "") + (f"{minutes} 分钟" if minutes else "")


def _dots(states: list[str]) -> dict:
    past = states.count("finished")
    left = min(max(0, past - 2), max(0, len(states) - 8))
    return {
        "total": len(states),
        "hiddenPast": left,
        "visible": states[left : left + 8],
        "hiddenFuture": max(0, len(states) - left - 8),
    }


def _label(rows, key):
    if rows and rows[0][key] is None:
        return None
    labels = [c[key] for c in rows if c[key]]
    return " / ".join(labels[:2]) + (f" +{len(labels) - 2}" if len(labels) > 2 else "")


def member_card(cal: Calendar, name: str, now: datetime, actor: int, blur: bool, border: str) -> dict:
    user = cal.profile
    day = now.date()
    clock = now.strftime("%H:%M")
    courses = cal.courses(day)
    active = [c for c in courses if c.start_time <= clock < c.end_time]
    upcoming = next((c for c in courses if c.start_time > clock), None)
    skip = cal.skipping(now)
    progress = remaining = None
    idle_text = ""
    distance = 1440
    if active:
        status = "翘课中" if skip else "分身中" if len(active) > 1 else "上课中"
        end = min(_minutes(c.end_time) for c in active)
        distance = end - _minutes(clock)
        remaining = _duration(distance)
        if status == "上课中":
            progress = 1 - (distance - now.second / 60) / (end - _minutes(active[0].start_time))
    elif upcoming:
        status = "未开始"
        distance = _minutes(upcoming.start_time) - _minutes(clock)
        remaining = _duration(distance)
    elif courses:
        status = "已结束"
        idle_text = "今天的课上完啦，好好休息吧~"
        distance = _minutes(clock) - max(_minutes(c.end_time) for c in courses)
    elif day < cal.start:
        status = "学期未开始"
        idle_text = f"假期续费中~ {cal.start:%m-%d} 开学"
    elif day > cal.end:
        status = "学期结束"
        idle_text = "这学期的课上完啦~"
    else:
        status = "无课程"
        idle_text = "今天没课，安心躺平~"
    dots = [
        "finished"
        if c.end_time <= clock
        else "upcoming"
        if c.start_time > clock
        else "skipped"
        if skip
        else "ongoing"
        for c in courses
    ]
    selected = active or ([upcoming] if upcoming else [])
    rows = [course_view(c, user.show_details and not blur) for c in selected]
    color = STATUS_COLORS[status]
    if border == "progress" and progress is None:
        border = "solid"
    return {
        "user_id": user.user_id,
        "nickname": name,
        "signature": "" if blur else user.signature,
        "status": status,
        "statusColor": color,
        "statusColorSoft": f"color-mix(in srgb, {color} 55%, white)",
        "isSelf": actor == user.user_id,
        "skipStatus": skip,
        "avatarBorderMode": border,
        "avatarProgress": progress,
        "ringStrong": color,
        "ringSoft": f"color-mix(in srgb, {color} 25%, white)",
        "blurAvatar": blur,
        "blurNickname": blur,
        "idleText": idle_text,
        "hasSemesterStart": True,
        "currentWeek": cal.week(day),
        "currentCourse": rows[0] if rows else None,
        "overlapCourses": rows if len(rows) > 1 else [],
        "courseLabel": _label(rows, "name"),
        "teacherLabel": _label(rows, "teacher"),
        "locationLabel": _label(rows, "location"),
        "overlapTimeRange": {"startTime": rows[0]["start_time"], "endTime": max(c["end_time"] for c in rows)}
        if len(rows) > 1
        else None,
        "remainingTime": remaining,
        "courseDots": _dots(dots),
        "distance": distance,
    }


def group_view(
    profiles: list[Profile],
    members: dict[int, dict],
    config: ScheduleConfig,
    now: datetime,
    actor: int,
    *,
    global_view: bool,
    superuser: bool,
) -> dict:
    privacy = config.global_schedule_privacy
    mask = global_view and (privacy == "everyone" or (privacy == "nonadmin" and not superuser))
    cards = []
    for user in profiles:
        if not global_view and user.user_id not in members:
            continue
        cal = Calendar(user, config)
        if config.hide_ended_days and (now.date() - cal.end).days > config.hide_ended_days:
            continue
        member = members.get(user.user_id, {})
        name = user.nickname or member.get("card") or member.get("nickname") or f"用户{user.user_id}"
        cards.append(
            member_card(
                cal, name, now, actor, mask and user.user_id not in members, config.avatar_border_mode
            )
        )

    def order(card):
        status = _STATUS_ORDER[card["status"]]
        uid = card["user_id"]
        if config.sort_mode == "courseStatus":
            course = card["currentCourse"]
            if course:
                return 0, course["start_time"]
            return 1, status, uid
        if config.sort_mode == "timeDistance":
            return (0 if status < 3 else 1 if status == 3 else 2), card["distance"], status, uid
        return (uid,)

    cards.sort(key=order)
    count = len(cards)
    columns = config.schedule_columns
    cols = int(columns) if columns != "auto" else 2 if count <= 14 else 3 if count <= 30 else 4
    statuses = {card["status"] for card in cards}
    dots = {dot for card in cards for dot in card["courseDots"]["visible"]}
    dot_labels = {"finished": "已上完", "ongoing": "正在上", "upcoming": "未上", "skipped": "已翘课"}
    return {
        "members": cards,
        "title": "全局课表" if global_view else "群友在上什么课?",
        "legend": [(s, color) for s, color in STATUS_COLORS.items() if s in statuses],
        "dotLegend": [(key, label) for key, label in dot_labels.items() if key in dots],
        "omittedPast": any(c["courseDots"]["hiddenPast"] for c in cards),
        "omittedFuture": any(c["courseDots"]["hiddenFuture"] for c in cards),
        "weekday": WEEKDAYS[now.weekday()],
        "columns": cols,
        "canvasWidth": 1080 + (cols - 2) * 518,
        "totalMembers": count,
        "studyingCount": sum(c["status"] in ("上课中", "分身中") for c in cards),
        "skippingCount": sum(c["status"] == "翘课中" for c in cards),
    }
