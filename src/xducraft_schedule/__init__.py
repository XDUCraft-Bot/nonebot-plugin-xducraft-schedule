"""XDUCraft course schedules for OneBot v11."""

from nonebot import get_driver, require
from nonebot.plugin import PluginMetadata

require("xducraft_config")

from xducraft_bot.shared import feature_gate
from xducraft_bot.shared.configuration import PROTOCOL_KEY

from . import handlers as handlers
from . import renderer
from .configuration import DECLARATION, PLUGIN_ID, ScheduleConfig

__plugin_meta__ = PluginMetadata(
    name="课程表",
    description="查看群友上课状态和个人课表",
    usage="/课表帮助",
    config=ScheduleConfig,
    extra={PROTOCOL_KEY: DECLARATION},
    supported_adapters={"~onebot.v11"},
)
feature_gate.register(
    feature_gate.Feature(key=PLUGIN_ID, name="课程表", description="/群课表 查看群友上课状态", passive=False)
)
get_driver().on_shutdown(renderer.close)
