"""验收详情的业务问题与操作建议，仅供阅读，不作为修复或单测的输入。"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class GuidanceItem(BaseModel):
    """一条业务选择、验证步骤或修复建议。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16)]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class Guidance(BaseModel):
    """面向用户的短问题或行动标题，正文不包含源码及工具指令。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=90)]
    items: list[GuidanceItem] = Field(min_length=1, max_length=4)
