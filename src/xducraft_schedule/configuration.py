"""Global configuration; group switches are owned by Core's single feature."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field, field_validator
from xducraft_bot.shared.config_store import ConfigDocumentStore
from xducraft_bot.shared.configuration import (
    ConfigModel,
    ConfigResource,
    ConfigSnapshot,
    PluginConfiguration,
    declare_config,
    validate_values,
)


def ui(group: str, order: int, **labels) -> dict:
    result = {"x-ui-group": group, "x-ui-order": order, "x-ui-scope": "global_only"}
    if labels:
        result["x-ui-enum-labels"] = labels
    return result


class SchoolMove(ConfigModel):
    source: date = Field(title="原日期")
    target: date = Field(title="调至")


class Correction(ConfigModel):
    qq: str = Field(title="QQ 号", pattern=r"^[1-9][0-9]{4,11}$", json_schema_extra={"x-ui-widget": "id"})
    original: date = Field(title="导入时的开学日")
    start: date = Field(title="第一周周一")


class ScheduleConfig(ConfigModel):
    global_schedule_permission: Literal["superadmin", "superadmin_admin", "everyone"] = Field(
        "superadmin",
        title="查询权限",
        json_schema_extra=ui(
            "全局课表",
            0,
            superadmin="仅超级用户",
            superadmin_admin="超级用户、群主和管理员",
            everyone="所有人",
        ),
    )
    global_schedule_privacy: Literal["everyone", "nonadmin", "off"] = Field(
        "nonadmin",
        title="群外成员脱敏",
        description="模糊头像、昵称、教师和教室",
        json_schema_extra=ui("全局课表", 1, everyone="对所有人", nonadmin="对非超级用户", off="关闭"),
    )
    schedule_columns: Literal["auto", "2", "3", "4"] = Field(
        "2", title="每行人数", json_schema_extra=ui("群课表", 2, auto="自动")
    )
    sort_mode: Literal["userId", "courseStatus", "timeDistance"] = Field(
        "courseStatus",
        title="排序",
        json_schema_extra=ui(
            "群课表",
            3,
            userId="QQ 号",
            courseStatus="有课优先（按开课时间）",
            timeDistance="距上课或下课时间",
        ),
    )
    avatar_border_mode: Literal["progress", "solid", "off"] = Field(
        "progress",
        title="头像边框",
        json_schema_extra=ui("群课表", 4, progress="上课进度环", solid="状态色", off="关闭"),
    )
    hide_ended_days: int = Field(
        30, ge=0, le=3650, title="结课后保留天数（0 不隐藏）", json_schema_extra=ui("群课表", 5)
    )
    font: Literal["pixel", "round"] = Field(
        "round", title="所有卡片字体", json_schema_extra=ui("群课表", 6, pixel="像素", round="圆体")
    )
    school_moves: list[SchoolMove] = Field(
        default_factory=list,
        title="全校调课",
        description="YYYY-MM-DD；两天都有课时互换",
        json_schema_extra={**ui("校历", 7), "x-ui-label-field": "source"},
    )
    corrections: list[Correction] = Field(
        default_factory=list,
        title="个人开学日修正",
        description="仅调整指定学期，课程周次不变",
        json_schema_extra={**ui("校历", 8), "x-ui-label-field": "qq"},
    )

    @field_validator("school_moves")
    @classmethod
    def unique_days(cls, moves):
        dates = {d for row in moves for d in (row.source, row.target)}
        if len(dates) != 2 * len(moves):
            raise ValueError("调课日期不能重复")
        if any(abs((m.target - m.source).days) > 182 for m in moves):
            raise ValueError("调课日期需在同一学期")
        return moves

    @field_validator("corrections")
    @classmethod
    def validate_corrections(cls, corrections):
        if len({(c.qq, c.original) for c in corrections}) != len(corrections):
            raise ValueError("同一学期不能重复修正")
        if any(
            c.start.weekday() or c.original.weekday() or abs((c.start - c.original).days) > 182
            for c in corrections
        ):
            raise ValueError("第一周须从本学期的周一开始")
        return corrections


PLUGIN_ID = "schedule"
_settings = ConfigDocumentStore(PLUGIN_ID, lambda: ScheduleConfig().model_dump(mode="json"))


def _write(ctx, values):
    _settings.save(validate_values(ScheduleConfig, values))


DECLARATION = declare_config(
    PluginConfiguration(
        key=PLUGIN_ID,
        name="课程表",
        feature_keys=(PLUGIN_ID,),
        resources={
            "global": ConfigResource(ScheduleConfig, lambda ctx: ConfigSnapshot(_settings.load()), _write)
        },
    )
)
