"""Help and non-image presentation. Never include a blurred field in plain text."""

from __future__ import annotations

from .configuration import ScheduleConfig


def help_view(config: ScheduleConfig) -> dict:
    who = {"superadmin": "仅超级用户", "superadmin_admin": "超级用户、群主和管理员", "everyone": "所有人"}[
        config.global_schedule_permission
    ]
    sections = {
        "群互动": [
            ("群友在上什么课", "/群课表"),
            ("@xxx在上什么课", "/课表 @某人 或 QQ 号"),
            ("所有人在上什么课", f"/全局课表 · {who}"),
        ],
        "我的课表": [
            ("今天有什么课", "/课表 · 明天/下周三"),
            ("这周有什么课", "/课表 本周 · 上周/下周"),
            ("/我的课表", "学期、周次与统计"),
        ],
        "调课与设置": [
            ("/调课 原日期 新日期", "默认今天，如 /调课 明天"),
            ("/撤销调课 日期", "留空撤销最近一次"),
            ("/翘课 · /取消翘课", "开/关翘课，下课自动恢复"),
            ("/课表隐私 开/关", "隐藏教师和教室"),
            ("/课表昵称 · /课表签名", "后接内容，留空重置"),
            ("/清除课表", "删除课程和调课记录"),
        ],
    }
    return {
        "title": "课程表帮助",
        "subTitle": "私信发 /导入课表",
        "groups": [
            {"group": group, "list": [{"title": t, "desc": d, "icon": i} for i, (t, d) in enumerate(rows, 1)]}
            for group, rows in sections.items()
        ],
    }


def _line(course: dict) -> str:
    details = " · ".join(filter(None, [course["teacher"], course["location"]]))
    label = f"{course['start_time']}-{course['end_time']} {course['name']}"
    if course.get("rescheduled"):
        label += f"（原 {course['original_date']}）"
    return f"{label} · {details}" if details else label


def text_view(kind: str, data: dict) -> str:
    if kind == "help":
        lines = [data["subTitle"]]
        for group in data["groups"]:
            lines.append(f"【{group['group']}】")
            lines.extend(f"{item['title']}  {item['desc']}" for item in group["list"])
        return "\n".join(lines)
    if kind == "info":
        return (
            f"{data['nickname']} · {data['tableName']}\n{data['semesterStart']} 开学 · {data['currentWeek']}\n"
            f"共 {data['totalCourses']} 门，本周 {data['thisWeekCourses']} 门\n导入时间：{data['updateTime']}"
        )
    if kind == "group":
        lines = [data["title"]]
        for card in data["members"]:
            name = "***" if card["blurNickname"] else card["nickname"]
            lines.append(f"{name}：{card['idleText'] or card['status']}")
            if card["currentCourse"]:
                lines.extend(_line(c) for c in card["overlapCourses"] or [card["currentCourse"]])
            if card["remainingTime"]:
                prefix = "距上课" if card["status"] == "未开始" else "距下课"
                lines.append(prefix + card["remainingTime"])
        return "\n".join(lines)
    lines = [f"{data['nickname']} · 第{data['week']}周"]
    for day in data["days"] if kind == "week" else [data]:
        lines.append(day["date"] + " " + day.get("label", day.get("weekday", "")))
        if day["courses"]:
            lines.extend(_line(c) for c in day["courses"])
        else:
            lines.append("没课" if kind == "week" else "这天没课，好好休息吧~")
    return "\n".join(lines)
