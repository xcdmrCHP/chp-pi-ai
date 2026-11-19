"""房间不可变标识（`rooms.uuid`）的应用层行为。

迁移 0023 只给**存量**房间回填 uuid；新建房间必须由 `gtRoomManager.save_room`
生成。这条链路不接上，uuid 会一直是 NULL，而部分唯一索引不比较 NULL ——
表现为"看起来有约束，实际一个都没生效"。所以这里钉住三件事：

1. 新建房间自动获得 uuid；
2. 改名（同一个 id 更新）不得改动 uuid —— 否则"房间改名 = 会话失联"的问题原样复现；
3. 两个房间的 uuid 互不相同，否则标识无法区分房间。
"""

from __future__ import annotations

import os
import sys

import service.ormService as ormService
from constants import RoomType
from dal.db import gtRoomManager
from model.dbModel.gtRoom import GtRoom
from tests.base import ServiceTestCase

if os.name == "posix" and sys.platform == "darwin":
    os.environ.setdefault("OBJC_DISABLE_INITIALIZE_FORK_SAFETY", "YES")


class TestRoomIdentity(ServiceTestCase):
    """验证房间 uuid 的生成与稳定性。"""

    @classmethod
    async def async_setup_class(cls):
        db_path = cls._get_test_db_path()
        await ormService.startup(db_path)

    @classmethod
    async def async_teardown_class(cls):
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtRoom.delete().aio_execute()

    async def test_new_room_gets_generated_uuid(self):
        """插入路径必须生成 uuid；留空等于让身份约束失效。"""
        await self._reset()

        saved = await gtRoomManager.save_room(
            GtRoom(team_id=1, name="alpha", type=RoomType.GROUP)
        )

        assert saved.uuid, "新建房间必须有 uuid"
        assert len(saved.uuid) == 36, "应为标准 UUID 字符串，便于与迁移回填的格式统一"

    async def test_rename_keeps_the_same_uuid(self):
        """改名只改展示名，身份标识不得变化。

        这正是不能用 `room_key`（name@team）当作用域的原因：它随名字变化，
        以它为键的会话映射会在改名后永久失联。
        """
        await self._reset()

        saved = await gtRoomManager.save_room(
            GtRoom(team_id=1, name="alpha", type=RoomType.GROUP)
        )
        original_uuid = saved.uuid
        assert original_uuid

        saved.name = "alpha-renamed"
        renamed = await gtRoomManager.save_room(saved)

        assert renamed.name == "alpha-renamed"
        assert renamed.uuid == original_uuid, "改名不得改变房间身份"

    async def test_two_rooms_get_distinct_uuids(self):
        """不同房间必须拿到不同 uuid。"""
        await self._reset()

        first = await gtRoomManager.save_room(GtRoom(team_id=1, name="alpha", type=RoomType.GROUP))
        second = await gtRoomManager.save_room(GtRoom(team_id=1, name="beta", type=RoomType.GROUP))

        assert first.uuid and second.uuid
        assert first.uuid != second.uuid
