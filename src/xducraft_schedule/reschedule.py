"""Resolve personal -> school -> original dates without rewriting recurring courses."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from random import choice

from .configuration import ScheduleConfig
from .models import Course, Move, Profile

_BEFORE_TERM = (
    "还没开学呢，就惦记着翘课啦？",
    "开学都还早着呢，怎么就惦记着翘课啦~",
    "还在放假呢，这么着急回去翘课嘛？",
    "还没开学就来预约翘课啦？",
)
_AFTER_TERM = (
    "都结课啦，不用翘也能躺平了~",
    "老师都放假了，放过老师吧~",
    "都放假啦，你不会想翘下学期的课吧？",
    "都放假啦，你还想翘什么呀~",
)
_DAY_OFF = (
    "今天都没课，怎么翘啊~好好休息吧~",
    "翻了两遍课表，愣是没找到你要翘的课诶。",
    "有没有一种可能，你今天本来就不用上课？",
    "今天没课呀~ 不如回被窝里再睡一会儿？",
    "咦？你的课呢？被你偷偷吃掉了嘛？",
    "今天没有课可以给你翘啦 (｡•́︿•̀｡)",
    "蹲了半天也没找到你今天的课诶……",
    "你的课比你先翘了诶~",
    "虚空翘课也是翘课嘛？(｡•́︿•̀｡)",
)
_FINISHED = (
    "都下课啦，怎么才想起来翘课呀~",
    "来晚啦，最后一节课都下了~",
    "现在才翘？你是来补签的嘛？",
    "你居然坚持到最后一节下课才想起来翘课。",
    "下课铃都响完啦，笨蛋~",
    "下课铃都响了才来找我，哼！",
)
_ALREADY_SKIPPING = (
    "你不是已经翘了吗？",
    "翘了又翘，负负得正，要去上课了哦~",
    "已经在翘啦，再翘就飞起来了。",
    "一节课只能翘一次，贪心鬼~",
    "好啦好啦，已经帮你翘上啦~",
    "翘课不可以叠加的啦！再点也没用哦~",
)
_NOT_SKIPPING = (
    "诶？你还没翘呢~",
    "你连课都没翘，取消什么呀？",
    "诶？还没翘就反悔啦？",
    "好学生就不必来取消翘课啦~",
)
_SKIPPING_NOW = (
    "又少了一位认真听讲的群友……",
    "好好好，又去拯救世界了是吧~",
    "你最好是真的有事哦 (￢_￢)",
    "人虽然不在教室，心也不在。",
    "下课记得回来哦~",
)
_SKIPPING_NEXT = (
    "还没上课就想着翘啦？",
    "上课铃还没响，你倒是挺准时的~",
    "提前来占个空座位嘛？",
    "连翘课都提前预习好了呀~",
    "老师还没来，你倒是先跑了！",
)
_BACK_TO_CLASS = (
    "呜呜，终于想起来要好好学习了嘛！",
    "我就知道你还是爱学习的~",
    "诶嘿，果然还是舍不得老师吧~",
    "刚刚发生了什么？我什么都不知道哦~",
    "乖啦乖啦，快去上课吧~",
)


class SwapRequired(ValueError):
    pass


class Calendar:
    def __init__(self, profile: Profile, config: ScheduleConfig):
        table = profile.table
        if not table:
            raise ValueError("你还没有课表哦，私信发 /导入课表 吧~")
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
            raise ValueError("这不是同一天嘛，不用调啦~")
        if not self._within_term(source, target):
            raise ValueError(f"只能在本学期内调课哦~ {self.start} 至 {self.end}")
        if source in self.personal or target in self.personal:
            busy = source if source in self.personal else target
            raise ValueError(f"{busy:%m-%d} 已经调过课啦，先发 /撤销调课 {busy:%m-%d} 吧~")
        if not self.courses(source):
            raise ValueError(f"{source:%m-%d} 本来就没课呀，拿什么调嘛~")
        if not confirmed and self.courses(target):
            raise SwapRequired(
                f"{target:%m-%d} 也有课诶，要和 {source:%m-%d} 对调吗？\n回复「确认」或「取消」"
            )
        self.profile.moves.append(Move(source=source, target=target))
        self.profile.skip_until = None

    def undo(self, day: date) -> None:
        for move in self.profile.moves:
            if day in (move.source, move.target):
                self.profile.moves.remove(move)
                self.profile.skip_until = None
                return
        raise ValueError(f"{day:%m-%d} 没调过课哦，不用撤销啦~")

    def skip(self, now: datetime) -> str:
        if self.skipping(now):
            raise ValueError(choice(_ALREADY_SKIPPING))
        day = now.date()
        if day < self.start:
            raise ValueError(choice(_BEFORE_TERM))
        if day > self.end:
            raise ValueError(choice(_AFTER_TERM))
        courses = self.courses(day)
        if not courses:
            raise ValueError(choice(_DAY_OFF))
        clock = now.strftime("%H:%M")
        target = next((c for c in courses if c.end_time > clock), None)
        if not target:
            raise ValueError(choice(_FINISHED))
        self.profile.skip_until = datetime.combine(day, time.fromisoformat(target.end_time), now.tzinfo)
        if clock < target.start_time:
            return f"已为下一节课开启翘课模式，{target.end_time} 自动取消~\n{choice(_SKIPPING_NEXT)}"
        return f"已开启翘课模式，{target.end_time} 自动取消~\n{choice(_SKIPPING_NOW)}"

    def cancel_skip(self, now: datetime) -> str:
        if not self.skipping(now):
            raise ValueError(choice(_NOT_SKIPPING))
        self.profile.skip_until = None
        return f"已取消翘课模式~\n{choice(_BACK_TO_CLASS)}"

    def skipping(self, now: datetime) -> bool:
        return self.profile.skip_until is not None and now < self.profile.skip_until
