from datetime import datetime, tzinfo

from msgspec import Struct, field

from .common import fmt_count


class RoomInfo(Struct):
    title: str
    """标题"""
    cover: str
    """封面"""
    keyframe: str
    """关键帧"""
    tags: str
    """标签"""
    area_name: str
    """分区名称"""
    parent_area_name: str
    """父分区名称"""
    live_status: int = 0
    """0 未开播; 1 直播中; 2 轮播中"""
    live_start_time: int = 0
    """开播时间戳, 未开播为 0"""


class BaseInfo(Struct):
    uname: str
    """用户名"""
    face: str
    """头像"""
    gender: str
    """性别"""


class LiveInfo(Struct):
    level: int
    """等级"""
    level_color: int
    """等级颜色"""
    score: int
    """分数"""


class RelationInfo(Struct):
    attention: int = 0
    """粉丝数"""


class AnchorInfo(Struct):
    base_info: BaseInfo
    """基础信息"""
    live_info: LiveInfo
    """直播信息"""
    relation_info: RelationInfo = field(default_factory=RelationInfo)
    """关系信息"""


class WatchedShow(Struct):
    text_large: str = ""
    """直播中为 "4.6万人气", 未开播为 "363人看过" """


class RoomData(Struct):
    room_info: RoomInfo
    """房间信息"""
    anchor_info: AnchorInfo
    """主播信息"""
    watched_show: WatchedShow = field(default_factory=WatchedShow)
    """人气 / 看过人数"""

    @property
    def title(self) -> str:
        return f"直播 - {self.room_info.title}"

    @property
    def cover(self) -> str:
        return self.room_info.cover

    def detail(self, tz: tzinfo) -> str:
        """开播状态、人气、开播时间、分区、标签和主播粉丝数"""
        room = self.room_info
        status = {1: "🔴 直播中", 2: "🔁 轮播中"}.get(room.live_status, "⚪ 未开播")
        if popularity := self.watched_show.text_large:
            status += f" · {popularity}"
        lines = [status]
        if room.live_status == 1 and room.live_start_time > 0:
            start = datetime.fromtimestamp(room.live_start_time, tz)
            lines.append(f"开播时间: {start:%Y-%m-%d %H:%M}")
        lines.append(f"分区: {room.area_name} | {room.parent_area_name}")
        if room.tags:
            lines.append(f"标签: {room.tags}")
        if fans := self.anchor_info.relation_info.attention:
            lines.append(f"主播粉丝: {fmt_count(fans)}")
        return "\n".join(lines)

    @property
    def keyframe(self) -> str:
        return self.room_info.keyframe

    @property
    def name(self) -> str:
        return self.anchor_info.base_info.uname

    @property
    def avatar(self) -> str:
        return self.anchor_info.base_info.face
