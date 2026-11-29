"""只读判断当前线程是否有执行现场，缺失的 checkpoint 不属于应用资产错误。"""

import aiosqlite
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from app.persistence.checkpoints import workflow_checkpoint_db_path


async def planning_thread_checkpoints(workspace: str) -> dict[str, dict]:
    """只读本机各 Thread 的最新根现场；定位只用身份和交接字段，不展开产物或校验 hash。"""
    path = workflow_checkpoint_db_path(workspace=workspace)
    if not path.is_file():
        return {}
    async with aiosqlite.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        async with db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checkpoints'") as cursor:
            if await cursor.fetchone() is None:
                return {}
        # 同一 Thread 的历史节点不参与排序，只比较其当前 checkpoint。
        query = """SELECT c.thread_id,c.type,c.checkpoint FROM checkpoints c JOIN
            (SELECT thread_id,MAX(checkpoint_id) AS id FROM checkpoints WHERE checkpoint_ns='' GROUP BY thread_id) latest
            ON c.thread_id=latest.thread_id AND c.checkpoint_id=latest.id WHERE c.checkpoint_ns=''"""
        serializer = JsonPlusSerializer()
        heads = {}
        async with db.execute(query) as cursor:
            async for thread_id, type_tag, blob in cursor:
                heads[thread_id] = serializer.loads_typed((type_tag, blob))
        return heads


async def checkpoint_thread_exists(workspace: str, thread_id: str) -> bool:
    """仅读当前格式的 root checkpoint；没有文件、表或线程时返回空，不创建数据库。"""
    path = workflow_checkpoint_db_path(workspace=workspace)
    if not thread_id or not path.is_file():
        return False
    async with aiosqlite.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        async with db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checkpoints'") as cursor:
            if await cursor.fetchone() is None:
                return False
        async with db.execute(
            "SELECT 1 FROM checkpoints WHERE thread_id=? AND checkpoint_ns='' LIMIT 1", (thread_id,)
        ) as cursor:
            return await cursor.fetchone() is not None
