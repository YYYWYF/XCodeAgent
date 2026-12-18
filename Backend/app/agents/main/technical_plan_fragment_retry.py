"""技术规划片段独立重试、失败收口及依赖修复预算身份。"""

from copy import deepcopy
import logging
from typing import Callable

from app.agents.main.technical_plan_catalog_conflict import CatalogContractConflict
from app.agents.main.technical_plan_contract_budget import contract_part_prefix
from app.agents.main.technical_plan_fragment_output import PlanningOutputTruncated
from app.agents.main.technical_plan_diagnostics import WholePlanIssues
from app.agents.main.technical_plan_generation_repair import repair_generated_plan
from app.agents.main.technical_plan_line_repair import RepairLocationError, RepairStopped, repair_lines, retain
from app.services.run_workers import run_worker
from app.services.technical_planning_output import planning_step


logger = logging.getLogger("uvicorn.error")


class PlanningFragmentFailed(ValueError):
    """片段已收口，外层不得再为同一失败启动完整生成重试。"""

    def __init__(self, key: str, attempts: int, reason: str | Exception):
        """保留模块和实际尝试数，沿现有 AG-UI 失败审阅链路展示诊断。"""

        self.fragment_key = key
        self.attempts = attempts
        self.unlocated = isinstance(reason, RepairLocationError)
        self.exhausted = isinstance(reason, RepairStopped)
        self.isolated = not self.unlocated and bool(getattr(reason, "isolated", True))
        self.advanced = bool(getattr(reason, "advanced", False))
        # 保留既有错误前缀，前端沿原规则去掉内部片段身份后仍可展示尝试数和原因。
        hint = "" if self.unlocated else "。已完成片段已保留，重试将从未完成片段继续。"
        if key == "whole" and isinstance(reason, RepairStopped) and not self.unlocated:
            hint = "。重试将基于原稿和校验错误重新修复。"
        super().__init__(f"技术规划片段 {key} 校验失败：已尝试 {attempts} 次。{reason}{hint}")


def dependency_repair_key(error: ValueError) -> str | None:
    """依赖修复按稳定归属计数，目录内容或批次哈希变化不能重置同一修复链。"""

    key = getattr(error, "fragment_key", "")
    if isinstance(error, PlanningOutputTruncated):
        # 整个 Contract 转分批和组内二分都保持确定的有限任务树，不重放成功邻居。
        return contract_part_prefix(key[9:]) if key.startswith("contract:") else key or "output"
    return None


def generate_fragment(
    cache: dict, key: str, prompt: str, invoke: Callable[[str], str], validate: Callable[[dict], dict],
    save: Callable[[str, dict], None], *, label: str, parse: Callable[[str], dict],
    progress: dict | None = None, requirement: dict | None = None, context: dict | None = None,
) -> dict:
    """整篇和分段都只生成一次。失败时针对当前原文定位修复，续修不再次发送生成提示。"""
    original = (context or {}).get("original")
    if key in cache and not original:
        logger.info("technical_plan_fragment_reused: fragment=%s", key)
        return deepcopy({k: v for k, v in cache[key].items() if k != "_source"})
    state = progress if progress is not None else {}
    requirement = requirement or {}
    pending = state.get("pending") or {}
    resume = pending.get("key") == key
    if resume and key != "whole" and requirement.get("technical_retry_section") and not original:
        # 只重建本轮失败片段，命中缓存的相邻片段仍直接复用。
        resume = False
        prompt += "\n上次该片段局部修复耗尽，请根据既有目录重新生成该片段，保留已确定的标识和引用。"

    def check(text: str) -> dict:
        """每次替换后重新解析整个片段，只有完整通过的结果才能发布。"""
        return deepcopy(validate(parse(text)))

    def remember(text: str) -> None:
        """保存尚未校验通过的原文，保留已成功的兄弟片段。"""
        retain(state, requirement.get("technical_plan_generation_workspace", ""), key, text)

    if (context or {}).get("conflict_rows"):
        # 此处入参已经限定为跨片段冲突行，失败只重提这几行，原目录与接口均保留。
        diagnostics = ""
        for attempt in range(1, 4):
            with run_worker():
                message = prompt.replace("\n", "\n" + diagnostics, 1)
                try:
                    with planning_step("repair", f"{label}（{attempt}/3）"):
                        replacement = invoke(message)
                    with planning_step("validate", label):
                        validated = check(replacement)
                except ValueError as exc:
                    diagnostics = f"本次替换未通过：{str(exc)[:500]}\n"
                    if attempt == 3:
                        raise PlanningFragmentFailed(key, attempt, RepairStopped(str(exc), attempt)) from exc
                    continue
            with run_worker():
                save(key, validated)
            cache[key] = validated
            return deepcopy(validated)

    logger.info("technical_plan_fragment_%s: fragment=%s", "resume" if resume else "attempt", key)
    with run_worker():
        try:
            # 整份规划从最初保留的原稿重验，未通过的修改不作为下次修复的基线。
            if resume or original:
                output = pending["original" if key == "whole" else "text"] if resume else original
            else:
                with planning_step("generate", label):
                    output = invoke(prompt)
        except PlanningOutputTruncated as exc:
            exc.fragment_key = key
            exc.fragment_attempt = 1
            raise
        except (TypeError, ValueError) as exc:
            raise PlanningFragmentFailed(key, 1, str(exc)) from exc
    try:
        try:
            with planning_step("validate", label):
                validated = check(output)
        except ValueError as exc:
            if isinstance(exc, CatalogContractConflict) and key != "whole" and len(exc.contract_ids) > 1:
                # 第二侧尚未通过，保留原文以便中断后继续同一对冲突。
                with run_worker():
                    remember(output)
                exc.source = output
                raise
            logger.warning("technical_plan_fragment_repair: fragment=%s error=%s", key, exc)
            if isinstance(exc, WholePlanIssues):
                # 纠错以诊断对应的正文为准，失败副本及重试仍使用模型首次返回的原始 Markdown。
                validated, output = repair_generated_plan(
                    exc.source, exc.errors, requirement=requirement, inspection=exc.inspection, model_output=output,
                    check=check, remember=remember, body_only=True,
                )
            else:
                validated, output = repair_lines(
                    output, exc, check=check, invoke=invoke, remember=remember, label=label,
                    product=requirement.get("confirmed_product_plan", {}), context=context or {},
                )
        with run_worker():
            stored = {**validated, "_source": output} if (context or {}).get("directory") else validated
            save(key, stored)
    except CatalogContractConflict as exc:
        exc.fragment_key = key
        raise
    except (TypeError, ValueError) as exc:
        count = exc.attempts if isinstance(exc, RepairStopped) else 0
        raise PlanningFragmentFailed(key, max(1, count + int(not resume)), exc) from exc
    if (state.get("pending") or {}).get("key") == key:
        state.pop("pending", None)
    cache[key] = stored
    return deepcopy(validated)
