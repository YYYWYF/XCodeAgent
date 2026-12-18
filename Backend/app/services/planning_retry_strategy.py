"""仅对首稿业务校验失败选择下一次显式重试，传输故障不消耗升级次数。"""

from typing import Literal

RetryStep = Literal["repair", "section", "regenerate"]


def next_retry(attempted: str, *, progressed: bool, isolated: bool) -> RetryStep:
    """有进展先续修一次；重做局部仍失败则重建首稿。"""
    if attempted == "section":
        return "regenerate"
    if progressed and attempted != "repair":
        return "repair"
    return "section" if isolated else "regenerate"
