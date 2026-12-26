"""Help and non-image presentation. Never include a blurred field in plain text."""

from __future__ import annotations

from .configuration import ScheduleConfig


def help_view(config: ScheduleConfig) -> dict:
    who = {"superadmin": "仅超级用户", "superadmin_admin": "超级用户、群主和管理员", "everyone": "所有人"}[
        config.global_schedule_permission
    ]
    sections = {
        "群友动态": [
            ("/群课表", "也可以问“群友在上什么课”"),
            ("@某人 在上什么课", "可用本群成员的 QQ 号"),
            ("/全局课表", f"跨群查询 · {who}"),
            ("/翘课", "标记当前或下一节课"),
            ("/取消翘课", "下课后也会自动取消"),
            ("/课表隐私 隐藏", "同时隐藏教师和教室"),
        ],
        "我的课程": [
            ("/今日课表", "明天用 /明日课表"),
            ("/本周课表", "也支持上周、下周、第 N 周"),
            ("/课表查询 下周三", "也支持 10-1 或 5 2"),
            ("/我的课表", "查看学期与课程统计"),
            ("/调课 9-7 9-12", "整天移动，有课时确认互换"),
            ("/撤销调课 9-12", "还原当天的个人调课"),
        ],
        "课表管理": [
            ("/导入课表", "发送 ICS 或原生 JSON 文件"),
            ("/清除课表", "删除课程和个人调课记录"),
            ("/课表隐私", "查看当前设置"),
            ("/课表设置昵称 名字", "不填名字恢复默认"),
            ("/课表设置签名 内容", "不填内容清空签名"),
            ("/课表隐私 显示", "恢复教师和教室显示"),
        ],
    }
    return {
        "title": "课程表帮助",
        "subTitle": "XDUCraft",
        "groups": [
            {"group": group, "list": [{"title": t, "desc": d, "icon": i} for i, (t, d) in enumerate(rows, 1)]}
            for group, rows in sections.items()
        ],
        "visibilityTip": {
            "title": "可见范围",
            "desc": "课表按 QQ 号共享，群友能看到上课状态，全局查询可跨群查看。建议私聊导入。",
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
