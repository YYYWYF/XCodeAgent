"""第三步推荐来源，第四步逐个生成契约并恢复进度。每次 AG-UI 调用至多处理一个清单接口。"""

from uuid import uuid4

from pydantic import ValidationError

from app.services.planning_contracts import merge_groups, preview
from app.services.planning_source_matching import needs_match, run_item
from app.services.technical_planning_inputs import Resource, SourceUnavailable
from app.workspace.planning_contract_drafts import DraftBatch, DraftEntry, batch_store, execution_id, item_contexts, revision_base
from app.workspace.planning_input_documents import planning_capabilities


def _source(ref: Resource | None) -> dict | None:
    """模型调用只使用经过来源协议校验的引用。"""
    return ref.model_dump() if ref else None


def _check_idle(batch: DraftBatch) -> None:
    """断线后原调用可能仍在执行，必须等待它落盘再发起下一次生成。"""
    if any(row.execution for row in batch.entries.values()):
        raise ValueError("还有接口正在生成，请稍后刷新进度。")


def _start(state: dict, request) -> dict:
    """按清单顺序去重并暂存用户本次选择，不触发模型或改写已确认契约。"""
    data = state["technical_planning_inputs"]
    contexts = item_contexts(data)
    saved = {item["name"]: ref for item, ref in zip(data["items"], data.get("sources", []))}
    selected = {}
    for item in request.targets:
        if item.target not in contexts:
            raise ValueError(f"清单中找不到「{item.target}」，请刷新后重新选择。")
        if selected.setdefault(item.target, item.source) != item.source:
            raise ValueError("共用接口必须使用相同来源。")
    with batch_store(state, write=True) as batch:
        _check_idle(batch)
        pending = {}
        for name, (purpose, pages) in contexts.items():
            if name not in selected:
                continue
            revision = name in data.get("contracts", {})
            if revision and request.mode != "match":
                continue
            current = batch.entries.get(name)
            if current and current.status == "ready":
                continue
            # 没有提交选择时优先沿用该接口的缓存和清单来源，避免重复调用覆盖人工指定的资源。
            ref = selected[name]
            if request.mode == "match":
                if not needs_match(_source(ref)):
                    continue
            else:
                ref = ref or (current.source if current else None)
                if ref is None and saved.get(name):
                    ref = Resource.model_validate(saved[name])
            if current and current.review and current.source == ref:
                continue
            pending[name] = DraftEntry(status="queued", source=ref, purpose=purpose, pages=pages, revision=revision)
        if not pending:
            raise ValueError("没有待匹配的接口。" if request.mode == "match" else "没有待生成的接口。")
        # 用户另选批次时停止旧队列。保留旧的来源、问题和预览，不把未选项带入本次执行。
        for name in batch.order:
            entry = batch.entries.get(name)
            if entry and entry.status in {"queued", "interrupted"}:
                if entry.source:
                    entry.status = "matched"
                else:
                    batch.entries.pop(name)
        batch.batchId = uuid4().hex
        batch.mode = request.mode
        batch.order = list(pending)
        batch.entries.update(pending)
        return batch.view()


def _check_turn(batch: DraftBatch, request) -> DraftEntry:
    """校验目标归属和执行顺序。重复请求已完成的项只回显，不再调用 AI。"""
    name = request.target
    row = batch.entries.get(name)
    if not row:
        raise ValueError(f"「{name}」已保存或不在当前任务中，请刷新进度。")
    if request.action == "processBatchItem":
        if batch.batchId != request.batchId or name not in batch.order:
            raise ValueError("生成批次已更换，请刷新后重新选择。")
        if row.status in {"queued", "interrupted"}:
            next_name = next(n for n in batch.order
                             if n in batch.entries and batch.entries[n].status in {"queued", "interrupted"})
            if name != next_name:
                raise ValueError("当前生成顺序已变化，请刷新后继续。")
    return row


def _review(row: DraftEntry, request):
    """仅允许解答本轮服务端发出的澄清，防止不同接口或不同版本的答案混用。"""
    if not row.review or row.review.id != request.reviewId:
        raise ValueError("问题已变化，请刷新后重新回答。")
    return row.review


def _compatible_drafts(confirmed: dict, drafts: dict) -> dict:
    """单独修订已确认契约后，冲突的旧预览不参与其他接口的生成，原稿仍留待用户处理。"""
    try:
        merge_groups({**confirmed, **drafts})
        return drafts
    except (KeyError, IndexError, TypeError, ValueError):
        # 仅冲突时逐个定位。确认本身仍会对全部选中项执行严格校验。
        merge_groups(confirmed)
        valid = {}
        for name, record in drafts.items():
            try:
                merge_groups({**confirmed, **valid, name: record})
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            valid[name] = record
        return valid


def _generate(state: dict, config: dict, request, row: DraftEntry, match_only: bool, drafts: dict) -> dict:
    """手动修改保留抽屉提交的上一版和已核验表方案，自动生成仅使用当前来源。"""
    if request.action == "contract":
        inputs = state["technical_planning_inputs"]
        context = {**inputs, "contracts": {**drafts, **inputs.get("contracts", {})}}
        return preview({**state, "technical_planning_inputs": context}, request, config)
    return run_item(state, config, request.target, _source(row.source),
                    match_only=match_only, drafts=drafts, feedback=request.feedback)


def _outcome(row: DraftEntry, result: dict, match_only: bool) -> DraftEntry:
    """契约、来源追问与单独匹配结果互斥；仅成功的契约获得可确认标识。"""
    source = Resource.model_validate(result["source"]) if result.get("source") else row.source
    values = {"source": source, "purpose": row.purpose, "pages": row.pages, "revision": row.revision}
    if result.get("question"):
        review = result.get("review")
        kind = result.get("problemKind", "")
        if review:
            kind = "gap" if review["problems"]["gaps"] else "clarify"
            if review["problems"].get("conflict"):
                kind = "conflict"
        return DraftEntry(**values, status="question", questionId="" if review else uuid4().hex,
                          question=result["question"], problemKind=kind,
                          review=review, proposal=result.get("proposal"), changes=result.get("changes", []))
    if not source:
        raise ValueError("未匹配到可用资源。")
    if match_only:
        return DraftEntry(**values, status="matched", matchId=uuid4().hex, reason=result.get("reason", ""))
    if not result.get("contract"):
        raise ValueError("没有返回可审阅的契约。")
    return DraftEntry(**values, status="ready", draftId=uuid4().hex, contract=result["contract"],
                      requirementAddition=result.get("requirementAddition", "") if row.revision else "")


def _process(state: dict, request, config: dict, token: str) -> dict:
    """分开登记和提交结果，只有本次执行仍拥有该项时才允许覆盖暂存文件。"""
    name = request.target
    sequential = request.action == "processBatchItem"
    revising = request.action == "reviseSource"
    single_match = request.action == "recommendSource" or revising
    match_only = state["planning_batch_mode"] == "match"
    with batch_store(state, write=True) as batch:
        # 直接选源后的单份生成与批量结果共享暂存目录，不替换正在等待继续的队列。
        first_preview = (single_match or request.action == "contract") and name not in batch.entries
        if first_preview:
            data = state["technical_planning_inputs"]
            contexts = item_contexts(data)
            if name not in contexts or request.draftId or request.reviewId:
                raise ValueError("接口或契约版本已变化，请刷新后再试。")
            purpose, pages = contexts[name]
            batch.entries[name] = DraftEntry(status="matched", purpose=purpose, pages=pages,
                                             source=request.source if match_only else Resource.model_validate(request.source),
                                             revision=name in data.get("contracts", {}))
        original = _check_turn(batch, request)
        if sequential and original.status not in {"queued", "interrupted"}:
            return {"batch": batch.view(name)}
        _check_idle(batch)
        row = original.model_copy(deep=True)
        if sequential:
            row.status = "running"
        else:
            if original.status in {"queued", "interrupted"}:
                raise ValueError("该接口尚未执行，请先继续当前批次。")
            if request.action == "retryBatchItem" and original.status not in {"question", "failed"}:
                raise ValueError("接口状态已更新，请刷新后查看最新结果。")
            if revising and request.matchId != original.matchId:
                raise ValueError("来源已变化，请刷新后重新修改。")
            if match_only and not revising and (not needs_match(_source(request.source)) or (original.status == "ready" and
                    (not original.revision or original.source == request.source))):
                raise ValueError("当前接口已有来源或待确认契约，请刷新后核对。")
            if (match_only or request.action == "contract") and original.draftId != request.draftId:
                raise ValueError("契约版本已更新，请刷新列表后再修改。")
            row.source = Resource.model_validate(request.source) if request.source else None
            if request.action == "contract":
                review = _review(original, request) if request.reviewId else original.review
                # 补列只会改变实时结构。正式契约、绑定或需求已更新时不能拿旧意见继续修订。
                if (request.decisions and review and review.problems.conflict
                        and review.problems.conflict.kind in {"source", "revision_source"}
                        and original.revisionBase != revision_base(state, name)):
                    raise ValueError("需求、原契约或正式绑定已变化，请刷新后重新发起修改。")
                state = {**state, "contract_review": review}
            elif original.review and row.source == original.source:
                raise ValueError("请先处理当前接口的生成前核对问题。")
        # 手动修订期间保留整份旧预览，只有新结果成功落盘时才替换。
        batch.entries[name] = (row if sequential else original).model_copy(update={"execution": token})
        drafts = {n: r.contract for n, r in batch.entries.items()
                  if n != name and r.status == "ready" and not r.revision and r.contract}
    manual_error = None
    try:
        if drafts and not match_only:
            drafts = _compatible_drafts(state["technical_planning_inputs"].get("contracts", {}), drafts)
        result = _generate(state, config, request, row, match_only, drafts)
        entry = _outcome(row, result, match_only)
        if not match_only:
            entry.revisionBase = revision_base(state, name)
            entry.replaceSource = bool(getattr(request, "replaceSource", False))
    except SourceUnavailable as exc:
        result = {"source": _source(row.source), "question": str(exc)}
        entry = _outcome(row, result, match_only)
    except Exception as exc:
        # 模型或单个来源错误不阻塞队列。仅对用户展示业务校验信息，不缓存 SDK 报错中的敏感参数。
        detail = str(exc)[:1000] if isinstance(exc, ValueError) and not isinstance(exc, ValidationError) else ""
        reason = detail or ("推荐来源失败，请重试。" if match_only else "当前接口生成失败，请检查模型服务和数据来源后重试。")
        if single_match or request.action == "contract":
            # 抽屉修订没有生成新版本时保留原稿，交给用户调整后重试。
            entry = original
            manual_error = reason
        else:
            entry = DraftEntry(status="failed", source=row.source, purpose=row.purpose, pages=row.pages,
                               revision=row.revision, error=reason)
    # 修改意见仍需澄清时不替换已有推荐，也不撤销原版本的确认。
    if revising and entry.status == "question":
        manual_error = entry.question
        entry = original
    with batch_store(state, write=True) as latest:
        running = latest.entries.get(name)
        if not running or running.execution != token:
            raise ValueError("当前接口已被修改，本次生成结果已丢弃，请刷新后查看。")
        if first_preview and manual_error:
            latest.remove({name})
        else:
            latest.entries[name] = entry
        response = {"batch": latest.view(name if sequential else None)}
    if manual_error:
        raise ValueError(manual_error)
    if request.action == "contract":
        response.update({key: value for key, value in result.items() if key != "review"})
    return response


def batch_action(state: dict, request, config: dict) -> tuple[dict, str]:
    """按生成队列执行，读取进度本身不排队、不调用模型。"""
    data = state.get("technical_planning_inputs")
    if not data or "items" not in data:
        raise ValueError("请先确认页面与接口清单。")
    state = {**state, "technical_planning_inputs": {**data, **planning_capabilities(config)}}
    # 同一套队列动作按模式隔离。第三步只匹配资源，绝不进入契约生成。
    state["planning_batch_mode"] = "match" if (
        request.action in {"recommendSource", "reviseSource", "confirmSources"} or getattr(request, "mode", None) == "match"
    ) else "generate"
    if request.action == "confirmSources":
        from app.services.planning_contract_confirmation import approve_sources

        with batch_store(state, write=True) as batch:
            _check_idle(batch)
            approve_sources(state["technical_planning_inputs"], batch, request.approvals)
            return {"batch": batch.view()}, "已确认所选数据来源。"
    if request.action == "readBatch":
        with batch_store(state) as batch:
            return {"batch": batch.view()}, "已读取接口生成结果和批次进度。"
    if request.action == "cancelQuestion":
        # 仅撤销用户看到的这一轮澄清，不影响同名接口的新问题、已确认契约或同批其他行。
        with batch_store(state, write=True) as batch:
            row = _check_turn(batch, request)
            if row.status != "question" or row.execution or row.question_key() != request.questionId:
                raise ValueError("澄清已变化，请刷新后重试。")
            batch.remove({request.target})
            batch.order = [name for name in batch.order if name != request.target]
            if not batch.order:
                batch.batchId = ""
            return {"batch": batch.view()}, "已取消本轮澄清。"
    if request.action == "discardRevision":
        with batch_store(state, write=True) as batch:
            row = _check_turn(batch, request)
            if (not row.revision or row.execution or request.draftId != row.draftId
                    or request.reviewId != (row.review.id if row.review else "")):
                raise ValueError("修订已变化，请刷新后重试。")
            batch.remove({request.target})
            return {"batch": batch.view()}, "已恢复原契约。"
    if request.action == "saveAnswers":
        with batch_store(state, write=True) as batch:
            row = _check_turn(batch, request)
            if row.execution:
                raise ValueError("该接口正在生成，请稍后刷新。")
            review = _review(row, request)
            review.decisions = request.decisions
            return {"batch": batch.view(request.target)}, "已暂存当前回答。"
    if request.action == "startBatch":
        return {"batch": _start(state, request)}, "已记录本次选中的接口。"
    with execution_id() as token:
        result = _process(state, request, config, token)
    status = result["batch"]["entries"][request.target]["status"]
    message = {"matched": "已匹配来源，请确认。", "ready": "契约已生成，请审阅。", "question": "请核对来源问题。",
               "failed": "本项生成失败，可单独重试。", "running": "当前接口仍在处理。"}
    return result, message.get(status, "已同步接口进度。")
