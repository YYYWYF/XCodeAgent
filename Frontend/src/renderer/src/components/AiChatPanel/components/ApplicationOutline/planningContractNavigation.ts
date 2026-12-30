import { createContext, useLayoutEffect, useRef, useState } from 'react'
import type { WorkflowRunPayload } from '../../../../typings'
import { readPlanningInputs, technicalPlanningGate, type PlanningInputs } from '../../../../service/technicalPlanningConfiguration'
import { asRecord, recordItems } from '../DocPanel/TechnicalPlanDocPanelData'

// 目录和工作区共用独立的导航上下文，视图热更新时保持同一个实例。
type Focus = { name: string; pageId: string }
type QuestionStatus = { thread: string; problems: Map<string, string> }
type Navigation = {
  holdContractView?: (workflow?: WorkflowRunPayload) => void
  problems?: Map<string, string>
  reportQuestions?: (status: QuestionStatus) => void
  inputs?: PlanningInputs
  baselineNames?: Set<string>
  focus?: Focus
  open: (focus?: Focus) => void
}

export const PlanningContractContext = createContext<Navigation | undefined>(undefined)

/** 从已确认清单投影产物，切换线程或重新确认清单时丢弃失效选择。 */
export function usePlanningContracts(liveWorkflow?: WorkflowRunPayload, selected?: boolean, workspaceRoot?: string): Navigation {
  // 提交期间与右侧共用同一份确认门，避免工作流清空中间状态时卸载接口树。
  const [held, holdContractView] = useState<WorkflowRunPayload>()
  const workflow = held && held.threadId === liveWorkflow?.threadId ? held : liveWorkflow
  const gate = technicalPlanningGate(workflow)
  const raw = workflow?.state?.technical_planning_inputs
  const latest = gate ? gate.inputs : readPlanningInputs(raw)
  const scope = workflow?.state?.planningScopeId
  const thread = workflow?.threadId
  const previous = useRef<{ workspaceRoot?: string; thread: string; scope: unknown; inputs: PlanningInputs }>()
  // 汇总和确认的增量帧可能省略清单。仅在同一规划内延续已提交的展示，显式清空或退回清单确认前立即失效。
  const saved = previous.current
  const retained = saved && saved.workspaceRoot === workspaceRoot && saved.thread === thread &&
    (!scope || !saved.scope || scope === saved.scope) ? saved : undefined
  const currentScope = scope ?? retained?.scope
  const reset = gate ? gate.reachedStep < 3 : raw != null && typeof raw === 'object' && !Object.keys(raw).length
  const inputs = !thread || reset ? undefined : latest ?? retained?.inputs
  useLayoutEffect(() => {
    previous.current = thread && inputs
      ? { workspaceRoot, thread, scope: currentScope, inputs }
      : undefined
  }, [workspaceRoot, thread, currentScope, inputs])
  const [questions, reportQuestions] = useState<QuestionStatus>()
  const [choice, setChoice] = useState<{ thread?: string; focus?: Focus }>()
  // 开发会话首次交接自动定位接口；用户浏览、返回或打开编辑器后，尊重本地选择。
  const entry = choice?.thread !== workflow?.threadId ? gate?.contractRevision : undefined
  const focus = selected ? (choice?.thread === workflow?.threadId ? choice?.focus : entry) : undefined
  const baseline = asRecord(workflow?.state?.technical_plan_baseline)
  const baselineNames = new Set(recordItems(baseline.api_contracts).flatMap(group =>
    recordItems(group.endpoints).map(endpoint => String(endpoint.name ?? ''))))
  const problems = questions && questions.thread === workflow?.threadId ? questions.problems : undefined
  return { inputs, baselineNames, problems, reportQuestions, holdContractView,
    focus: focus && inputs?.items?.some(row => row.name === focus.name && row.pageId === focus.pageId)
    ? focus : undefined, open: next => setChoice({ thread: workflow?.threadId, focus: next }) }
}
