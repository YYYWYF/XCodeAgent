"""任务对话只允许明确针对待执行任务的修订进入工作流。"""

import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app.agents.task_plan_conversation import task_plan_conversation


class TaskPlanConversationTests(IsolatedAsyncioTestCase):
    async def decide(self, decision, message="请修改任务1", history=None):
        """模拟意图模型，避免访问实际项目和模型服务。"""
        confirmation = {"taskPlan": {"reviewTasks": [{"status": "pending"}, {"status": "completed"}]}}
        with patch("app.agents.task_plan_conversation.create_chat_model") as factory:
            response = SimpleNamespace(content=json.dumps(decision))
            factory.return_value.ainvoke = AsyncMock(return_value=response)
            return await task_plan_conversation(message, history or [], confirmation)

    async def test_read_only(self):
        """问答、澄清和引导不携带修改指令。"""
        for intent in ("reply", "clarify", "unsupported"):
            reply = {"intent": intent, "message": "请核对任务范围"}
            self.assertEqual(await self.decide(reply, "任务1是什么？"), reply)
        with self.assertRaises(ValueError):
            await self.decide({**reply, "revisionInstruction": "删除任务1"})

    async def test_revision(self):
        """检查修改证据、任务状态与上下文。"""
        edit = {"intent": "revise", "evidence": "请修改", "taskNumbers": [1]}
        self.assertEqual((await self.decide(edit))["revisionInstruction"], "请修改任务1")
        followup = {**edit, "resolvedInstruction": "补充任务1的验收要求"}
        for invalid in ({**edit, "taskNumbers": [2]}, {**edit, "evidence": "删除"}, followup):
            self.assertEqual((await self.decide(invalid))["intent"], "clarify")
        history = [{"user": "任务1有什么建议？", "assistant": "补充验收要求"}]
        result = await self.decide(followup, "按建议请修改", history)
        self.assertEqual(result["revisionInstruction"], followup["resolvedInstruction"])
