from msgspec import Struct, field

from ...gallery_video import MusicClip as MusicClip


class MusicAddress(Struct):
    url_list: list[str] = field(default_factory=list)


class Music(Struct):
    play_url: MusicAddress | None = None
