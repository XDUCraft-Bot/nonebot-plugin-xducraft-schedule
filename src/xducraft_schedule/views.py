"""Help and non-image presentation. Never include a blurred field in plain text."""

from __future__ import annotations

from .configuration import ScheduleConfig


def help_view(config: ScheduleConfig) -> dict:
    who = {"superadmin": "仅超级用户", "superadmin_admin": "超级用户、群主和管理员", "everyone": "所有人"}[
        config.global_schedule_permission
    ]
    sections = {
        "开始使用": [
            ("/导入课表", "发送 ICS 或 JSON 文件，按提示确认"),
            ("/今日课表", "查看今天；明天用 /明日课表"),
            ("/本周课表", "也支持上周、下周和第 N 周"),
            ("/课表查询 下周三", "也支持 10-1 或 5 2"),
            ("/我的课表", "查看个人课表与课程统计"),
        ],
        "群聊查询": [
            ("/群课表", "查看群友当前或下一节课"),
            ("@某人 在上什么课", "也可直接输入 QQ 号查询"),
            ("/全局课表", f"查看跨群课表 · {who}"),
            ("/翘课", "标记当前或下一节课"),
            ("/取消翘课", "取消翘课标记"),
            ("/课表隐私 隐藏", "隐藏教师和教室"),
        ],
        "调整与设置": [
            ("/调课 9-7 9-12", "移动整天课程，确认后生效"),
            ("/撤销调课 9-12", "撤回当天的调课"),
            ("/课表设置昵称 名字", "设置显示昵称"),
            ("/课表设置签名 内容", "设置个人签名"),
            ("/课表隐私 显示", "恢复教师和教室显示"),
            ("/清除课表", "删除课表与个人调课"),
        ],
    }
    return {
        "title": "课程表帮助",
        "subTitle": "常用指令",
        "groups": [
            {"group": group, "list": [{"title": t, "desc": d, "icon": i} for i, (t, d) in enumerate(rows, 1)]}
            for group, rows in sections.items()
        ],
        "visibilityTip": {
            "title": "可见范围",
            "desc": "群课表仅显示当前群；全局课表可能跨群显示，请注意隐私。",
        },
    }


def _line(course: dict) -> str:
    details = " · ".join(filter(None, [course["teacher"], course["location"]]))
    label = f"{course['start_time']}-{course['end_time']} {course['name']}"
    if course.get("rescheduled"):
        label += f"（原 {course['original_date']}）"
    return f"{label} · {details}" if details else label


def text_view(kind: str, data: dict) -> str:
    if kind == "help":
        return "\n".join(
            [f"{item['title']}：{item['desc']}" for group in data["groups"] for item in group["list"]]
            + [data["visibilityTip"]["desc"]]
        )
    if kind == "info":
        return (
            f"{data['nickname']} · {data['tableName']}\n{data['semesterStart']} 开学 · {data['currentWeek']}\n"
            f"共 {data['totalCourses']} 门，本周 {data['thisWeekCourses']} 门\n导入时间：{data['updateTime']}"
        )
    if kind == "group":
        lines = [data["title"]]
        for card in data["members"]:
            name = "***" if card["blurNickname"] else card["nickname"]
            lines.append(f"{name}：{card['status']}")
            if card["currentCourse"]:
                lines.extend(_line(c) for c in card["overlapCourses"] or [card["currentCourse"]])
            if card["remainingTime"]:
                prefix = "距上课" if card["status"] == "未开始" else "距下课"
                lines.append(prefix + card["remainingTime"])
        return "\n".join(lines)
    lines = [f"{data['nickname']} · 第{data['week']}周"]
    for day in data["days"] if kind == "week" else [data]:
        lines.append(day["date"] + " " + day.get("label", day.get("weekday", "")))
        lines.extend([_line(c) for c in day["courses"]] or ["无课程"])
    return "\n".join(lines)
