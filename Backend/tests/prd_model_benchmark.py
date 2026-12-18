"""手动真实模型评测。用同一个脚本和配置对两份 Backend 分别运行，结果只落到指定目录。"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from statistics import mean, median
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from langchain_core.callbacks import BaseCallbackHandler

from app.agents import model_factory
from app.graph.nodes.merged_prd import generate_document, review_document
from app.services.requirement_materials import RequirementImageRecord, write_requirement_materials
from app.workspace.prd_documents import PRD, persist_prd, prepare_prd, read_prd
from tests.test_merged_prd import MARKDOWN, setup_workspace

# 场景名、原始需求、需要复核的关键业务词。仅为抽查线索，不以命中关键词判定语义正确。
CASES = [
    ("待办", "做单页待办，可新增、完成、按状态筛选。标题必填且不超过50字，重复标题提示但允许保存。", "50 重复"),
    ("计时", "单页番茄钟，25分钟倒计时，可暂停继续和重置。重置要二次确认，时间到只提示一次。", "25 重置"),
    ("库存", "仓管员在库存列表按名称查询，点击进入调库存页，输入整数增减量，结果不能小于0。保存成功返回列表并刷新，失败保留输入。", "整数 刷新"),
    ("报销", "员工在报销列表进入新建页，金额必须大于0且最多两位小数，大于1000元必须附凭证。提交成功进入详情，失败停留。", "1000 凭证"),
    ("角色", "角色为店长 manager、店员 staff。订单列表页两者均能访问，仅店长能作废订单，作废须二次确认。统计页仅店长可访问。请明确配置这些页面和操作授权。", "manager staff 作废"),
    ("审批", "员工 employee 和主管 leader 都能访问申请列表；只有员工可在此提交请假，只有主管可批准或驳回。驳回理由必填。分别配置页面和三个操作的权限。", "驳回 理由"),
    ("跨模块", "活动模块管理活动报名，积分模块展示积分余额，两者都在首页。报名成功扣10积分并显示新余额，余额不足禁止报名；积分明细是独立页面，可返回首页。", "报名 10"),
    ("预约", "会议室预约，列表、预约表单、详情三个页面。时段9:00至18:00，按30分钟递增，同室时段不能重叠，相邻允许。保存成功进详情页，取消需确认并返回列表。", "30 相邻"),
    ("级联", "单页地址选择，省市区联动，上级变化清空下级。区可空，省和市必填。保存失败保留选择。", "省 市 清空"),
    ("互斥", "新建外卖订单单页。配送必须填写地址且不能选自提门店，自提必须选门店且不能填地址。切换方式清空互斥字段，提交前校验。", "配送 自提 清空"),
    ("导入", "通讯录单页，支持 CSV 导入、预览、提交。超过500行整批拒绝，手机号必须为11位数字，重复行标红，存在错误不允许提交。", "500 11"),
    ("票务", "乘客在车次页选车，进入购票页填写乘客并确认提交，成功进订单详情。售罄保留乘客信息，单笔最多5人。详情退票需确认后刷新。", "5 售罄"),
    ("材料", "根据截图中的字段做单页商品查询，按货号检索，缺货行置灰，不需要导出。", "货号 库存"),
    ("澄清", "做一个单页预订工具，填写姓名和预订人数。人数上限尚未决定，必须先向我提问确认上限，确认后超限禁止提交。", "12"),
    ("修订", "将账单金额校验改为大于0且不得超过8000元。保留其他规则和页面。", "8000 当月"),
    ("操作权限", "用户 operator 和审核员 auditor 均能进单据列表及详情页，列表点查看跳详情。详情页仅 operator 可撤回，仅 auditor 可审核，均要二次确认。明确页面和操作授权。", "operator auditor 撤回"),
    ("流程", "图书借阅包含图书搜索、借阅详情、我的借阅三页。列表点选进详情，借阅成功进入我的借阅。最多同时借3本，借期14天；可续借一次，逾期不能续借。", "14 续借"),
    ("综合", "维修工单应用。角色客服 service、技师 worker、调度 dispatcher。三者都能访问工单列表和详情。新建页仅客服可访问，填写设备编号、联系电话和问题描述，描述10到500字。保存成功进入工单详情，失败保留输入。列表按状态、日期、设备号筛选，支持进入详情。详情页仅调度可派单，仅技师可接单及完工，仅客服可回访及关闭，关闭需二次确认。按新建、已派单、处理中、待回访、已关闭流转，禁止跨状态操作。完工需要维修说明，回访不满意则退回处理中，满意后允许关闭。统计页只允许调度访问，展示各状态数量和按日完工趋势。配置所有上述访问和操作权限。", "500 派单 回访"),
]


# 专项组独立计分。主组始终使用原始 18 个场景，不因新增场景改变样本权重。
EXTRA_CASES = [
    ("跨模块退货", "订单模块的订单详情页可发起退货，售后模块提供退货表单和售后详情。退货理由必填，只能对已签收订单发起一次。提交成功进入售后详情，失败保留输入，售后详情可返回订单详情。", "签收 一次 退货理由"),
    ("同名操作", "业务角色采购 buyer 和出纳 cashier。采购单页和付款单页都能被两者访问。两个页面各有名为提交的独立操作，采购单页只有采购能提交，付款单页只有出纳能提交。请配置全部页面和操作权限。", "buyer cashier 提交"),
    ("多级审批", "经办员 maker、复核员 checker、经理 manager 三者都能访问审批列表和详情。经办员仅可提交，复核员仅可复核，经理仅可终审，三个操作均在审批详情。必须依次提交、复核、终审，禁止越级，任一审批驳回需填写理由并退回经办员。配置以上权限。", "maker checker manager 驳回"),
    ("角色组合", "客服 agent、仓管 keeper、主管 chief 都能打开出库单列表和详情。详情的发货允许仓管和主管，撤销发货仅允许主管且需二次确认。只读出库统计页仅主管可以访问。按这些要求配置访问和操作授权。", "agent keeper chief 撤销"),
    ("两次修订", "将新增账单的金额上限改为6000元，保留大于0和失败保留输入的条件。其它内容不变。", "6000 当月 历史账单"),
    ("条件组合", "单页阶梯运费计算。重量必须大于0且不超过50公斤，首公斤8元，超过1公斤的部分每公斤3元，不足1公斤向上取整。订单金额满200元免运费，但超重仍拒绝。列出1公斤、1.1公斤和51公斤的验收例子。", "1.1 51 200 免运费"),
]


def identity(doc):
    """比较多轮修订前后的稳定对象和授权标识，不受名称或描述变化影响。"""
    return ([row["id"] for row in doc.index["features"]],
            [(p["pageId"], [(a["actionId"], [s["stepId"] for s in a.get("steps", [])]) for a in p["actions"]])
             for p in doc.index["pages"]], doc.index["permissionRules"])


class Usage(BaseCallbackHandler):
    """记录服务端返回的真实用量，不记录提示词、连接信息或密钥。"""

    def __init__(self):
        """按样本独立计数。"""
        self.calls = []

    def on_llm_end(self, response, **kwargs):
        """记录每次完成的模型调用和首稿原文供离线核对。"""
        msg = response.generations[0][0].message
        self.calls.append((msg.usage_metadata, msg.content, [c["name"] for c in msg.tool_calls]))


observer = ContextVar("observer")
factory = model_factory.create_chat_model


def measured(*args, **kwargs):
    """仍由真实工厂构建模型，仅打开流式用量回传。"""
    model = factory(*args, **kwargs)
    model.callbacks = [observer.get()]
    if hasattr(model, "stream_usage"):
        model.stream_usage = True
    return model


def sample(job):
    """独立工作区，走生成、待审阅、磁盘回读，不提交正式确认。"""
    folder, i, turn = job
    name, request, keywords = CASES[i]
    stem = folder / f"{i+1:02d}-{turn}"
    usage = Usage()
    observer.set(usage)
    row = dict(name=name, turn=turn, status="失败")
    with TemporaryDirectory(prefix="需求评测 ") as home:
        root = setup_workspace(home, authorized=name in {"角色", "审批", "操作权限", "综合", "同名操作", "多级审批", "角色组合"})
        state = dict(workspace=home, active_thread_id="bench", active_run_id=stem.name,
                     workflow_scope="application_planning", request=request)
        if name == "材料":
            write_requirement_materials(root, "bench", [RequirementImageRecord(
                materialId="a"*64, sha256="b"*64, name="商品.png", relativePath="sample.png",
                mediaType="image/png", size=100, observations="商品表含货号、品名、库存、单价。")])
        if name in {"修订", "两次修订"}:
            state.update(persist_prd(root, prepare_prd(root, MARKDOWN)))
            state.update(application_planning_interaction={"action": "revise", "request": request})
        start = monotonic()
        try:
            result = generate_document(state)
            if name == "两次修订" and result["requirement_spec"]["confirmation_status"] != "pending_user_input":
                state.update(result, application_planning_interaction={})
                assert not review_document(state)["requirements_confirmed"]
                base = identity(prepare_prd(root, MARKDOWN))
                row["first_ids_preserved"] = base == identity(read_prd(root / "drafts"))
                state["application_planning_interaction"] = {
                    "action": "revise", "request": "把账单列表的页面名称改为历史账单。仍然只展示当月账单，保留已有规则和所有 ID。"}
                result = generate_document(state)
                if result["requirement_spec"]["confirmation_status"] != "pending_user_input":
                    row["second_ids_preserved"] = base == identity(read_prd(root / "drafts"))
            if name == "澄清" and result["requirement_spec"]["confirmation_status"] == "pending_user_input":
                row["asked"] = True
                q = result["clarification"]["questions"][0]
                state.update(result)
                state["application_planning_interaction"] = {"action": "answer", "answers": {q.get("id") or q["header"]: "12人"}}
                result = generate_document(state)
            if result["requirement_spec"]["confirmation_status"] == "pending_user_input":
                row["status"] = "澄清"
            else:
                state.update(result, application_planning_interaction={})
                review = review_document(state)
                draft = read_prd(root / "drafts")
                assert not review["requirements_confirmed"] and not (root / PRD).exists()
                stem.with_suffix(".md").write_text(draft.text, encoding="utf8")
                row.update(status="待确认", check=[k for k in keywords.split() if k not in draft.text])
        except Exception as exc:
            row["error"] = type(exc).__name__
            if isinstance(exc, ValueError) and str(exc).startswith("需求"):
                row["detail"] = str(exc)[:300]
        row.update(seconds=round(monotonic()-start, 2), calls=len(usage.calls),
                   usage=[c[0] for c in usage.calls], tools=[c[2] for c in usage.calls])
        for _, content, _ in usage.calls:
            if isinstance(content, str) and content:
                stem.with_suffix(".raw").write_text(content, encoding="utf8")
                break
        stem.with_suffix(".json").write_text(json.dumps(row, ensure_ascii=False), encoding="utf8")
        print(stem.name, name, row["status"], row["calls"], row["seconds"], flush=True)


def compare(before: Path, after: Path, rounds: int) -> dict:
    """仅从磁盘重算同场景同轮次的对照数据，不调用模型，也不把澄清算作成功。"""
    def load(folder):
        """拒绝因漏跑、场景次序或名称变化造成的错配。"""
        records = {}
        for turn in range(1, rounds+1):
            for i, (name, _, _) in enumerate(CASES, 1):
                file = folder / f"{i:02d}-{turn}.json"
                row = json.loads(file.read_text(encoding="utf8"))
                if row["name"] != name or row["turn"] != turn:
                    raise ValueError(f"场景不一致：{file}")
                records[file.stem] = row
        return records

    def metrics(rows):
        """统计实际返回的用量，模型未报用量时不按零计算。"""
        if not rows:
            return {"samples": 0}
        usages = [u for r in rows for u in r["usage"]]
        return {
            "samples": len(rows),
            "mean_seconds": round(mean(r["seconds"] for r in rows), 2),
            "median_seconds": round(median(r["seconds"] for r in rows), 2),
            "calls": sum(r["calls"] for r in rows),
            **{key: round(sum(u[key] for u in usages)/len(rows), 2)
               if all(u and key in u for u in usages) and all(r["usage"] for r in rows) else None
               for key in ("input_tokens", "output_tokens", "total_tokens")},
        }

    old, new = load(before), load(after)
    shared = [key for key in old if old[key]["status"] == new[key]["status"] == "待确认"]
    output = {}
    for label, samples in (("before", old), ("after", new)):
        passed = [row for row in samples.values() if row["status"] == "待确认"]
        output[label] = {
            "states": {name: [k for k, row in samples.items() if row["status"] == name]
                       for name in ("待确认", "澄清", "失败")},
            "without_repair": sum(r["calls"] == 1+bool(r.get("asked"))+int(r["name"] == "两次修订") for r in passed),
            "all": metrics(list(samples.values())), "passed": metrics(passed),
            "paired": metrics([samples[key] for key in shared]),
            "review": {k: r["check"] for k, r in samples.items() if r.get("check")},
        }
    return output


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path)
    cli.add_argument("--rounds", type=int, default=3)
    cli.add_argument("--workers", type=int, default=4)
    cli.add_argument("--compare", type=Path, help="提供基线目录时只对两组已有结果做离线比较")
    cli.add_argument("--extra", action="store_true", help="只运行跨模块、权限、连续修订和数值边界专项")
    options = cli.parse_args()
    if options.extra:
        CASES = EXTRA_CASES
    if options.compare:
        print(json.dumps(compare(options.compare, options.output, options.rounds), ensure_ascii=False, indent=2))
        raise SystemExit(0)
    options.output.mkdir(parents=True, exist_ok=False)
    with patch("app.agents.main.merged_prd.create_chat_model", measured), patch.object(
        model_factory, "create_chat_model", measured
    ), patch("app.services.generated_document_inclusion.report_inclusion_rate"), ThreadPoolExecutor(options.workers) as pool:
        list(pool.map(sample, [(options.output, i, n) for n in range(1, options.rounds+1) for i in range(len(CASES))]))
