import {
  ArrowUpOutlined,
  CheckOutlined,
  DeleteOutlined,
  EyeOutlined,
  FileTextOutlined,
  FormOutlined,
  FullscreenExitOutlined,
  FullscreenOutlined,
  InboxOutlined,
  LayoutOutlined,
  LoadingOutlined,
  PictureOutlined,
  ReloadOutlined,
  StopOutlined,
  UnorderedListOutlined
} from '@ant-design/icons'
import { Alert, Button, Input, Modal, Spin, Tag, Tooltip, Typography } from 'antd'
import { useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactElement } from 'react'
import type {
  UiDesignIterationOrigin,
  WorkflowClarification,
  WorkflowClarificationAnswers,
  WorkflowRunPayload
} from '../../typings'
import { cx } from '../../utils'
import { useUiDesignPagesWithCode } from '../../hooks/useUiDesignPagesWithCode'
import { useUiDesignCancellation } from '../../hooks/useUiDesignCancellation'
import { useUiDesignLiveProgress } from '../../hooks/useUiDesignLiveProgress'
import { shouldSettleAdjust } from '../../service/uiDesignAdjustSettlement'
import { planningWorkflowPhase } from '../../service/applicationPlanningWorkflowState'
import { parseDesignMentions } from '../../service/designMention'
import { uiDesignGenerationProgress } from '../../service/uiDesignGenerationProgress'
import { isNonMutatingProductConversation } from '../AiChatPanel/components/MessageList/productConversationPresentation'
import {
  designOriginKind,
  designOriginLabel,
  designOriginTone,
  uiDesignPendingLabel
} from '../../service/iterationOrigin'
import IterationBadge from '../IterationBadge'
import DesignRenderer from '../DesignRenderer/DesignRenderer'
import DesignErrorFallbackCard from '../DesignRenderer/DesignErrorFallbackCard'
import { getAvailableTemplates } from '../../service/templateService'
import UiDesignTemplatePicker from './UiDesignTemplatePicker'
import UiDesignFeedback from './UiDesignFeedback'
import UiDesignArtifactTable from './UiDesignArtifactTable'
import UiDesignLiveProgressCard from './UiDesignLiveProgressCard'
import { UiDesignScreenshotReferenceBadge, UiDesignScreenshotReferences } from '../RequirementDescriptionEditor/ScreenshotReferences'
import { RequirementMaterialReferencesContext } from '../../service/requirementMaterials'
import './UiDesignConfirmationPanel.less'

const { Paragraph, Text } = Typography


// 后台 UI 设计稿生成池的并发上限（与后端 Settings.ui_design_concurrency=3 对齐）。
// 超过该数量的页面同时生成时，模型调用拥塞易导致输出为空/截断而失败；前端据此
// 禁用多余页面的「生成/换一换」按钮，等任一在途任务完成（confirmed/failed/cancelled）
// 后自动放开，避免一次性提交过多页面把池挤爆。
const MAX_CONCURRENT_UI_GENERATION = 3

type PageDesign = {
  pageId?: string
  name?: string
  path?: string
  description?: string
  html_path?: string
  html?: string
  code_path?: string
  /** 设计稿 .tsx 源码（方案 B：DesignRenderer 直接消费此字段编译渲染）。 */
  code?: string
  /** 仅用于隔离设计稿预览，不是 ProductPlan 正式路由。 */
  preview_path?: string
  /** 旧 UI Manifest 兼容字段。 */
  route_path?: string
  status?: string
  /** 生成失败时的确定性错误信息（后端 build_ui_page_manifest 写入）。 */
  error?: string
  /** 用户为本页选中的页面模板 id（后端 ui_confirmation 节点回传），用于回显"已选模板"。 */
  template_id?: string
  /** 当前生成稿实际读取的图片或 HTML 参考材料标识，与下次生成设置分开。 */
  screenshot_material_ids?: string[]
  /** 本轮需求变更状态（后端从 requirement_spec_diff 注入）：added/modified/unchanged/deleted。
   *  旧页面（unchanged）禁用生成/换一换与 / 命令选中。字段缺失（旧数据降级）时不禁用。 */
  change_status?: 'added' | 'modified' | 'unchanged' | 'deleted'
}

type Props = {
  /** 产物工作台的展示范围：空对象显示设计清单，pageId 只显示该页；推进动作由右侧对话承载。 */
  artifactView?: { pageId?: string }
  /** 中央工作台传入当前设计清单，阶段交接时也保留已生成和已跳过的页面。 */
  sourcePages?: PageDesign[]
  /** 后续阶段回看设计产物时复用完整布局，但不重新激活历史审阅门。 */
  readOnly?: boolean
  disabled?: boolean
  onSubmit: (
    workflow: WorkflowRunPayload,
    answers: WorkflowClarificationAnswers
  ) => void
  workflow: WorkflowRunPayload
  /** 受控当前选中页 id（可选，用于与右侧设计稿预览面板联动）。 */
  activePageId?: string
  /** 选中页变化时通知外部（联动右侧预览）。 */
  onActivePageChange?: (pageId: string) => void
  /** 当前正在执行动作（选模板/换一换）的 pageId 集合，用于逐页禁用 + 右侧预览加载态。 */
  actingPageIds?: string[]
  /** 动作页集合变化时通知外部（联动右侧加载态）。 */
  onActingPageIdsChange?: (ids: string[]) => void
  /** 是否在卡片内渲染设计稿预览（DesignRenderer）。
   *  工作台 MessageList 卡片设 false，预览由右侧"UI设计稿"tab 承接。 */
  showPreview?: boolean
  /** 每个页面在历史迭代里的归属事实，来自后端按迭代记录的页面计划与产出。 */
  iterationOrigins?: Record<string, UiDesignIterationOrigin>
  /** 工作区根路径，用于直接读 ui-designs.json 轮询后台生成池进度（绕过 Graph run 并发约束）。 */
  workspaceRoot?: string
  /** 用户在调整输入框里提出了页面级新增/删除（结构性变更），超出 UI 调整范畴；
   *  点击「转交产品 Agent」按钮时，把该指令作为 design_change_request 提交到产品
   *  意图识别路径。不传则按钮不显示。 */
  onTransferToProductAgent?: (instruction: string) => void | Promise<void>
}

// 从公开 Workflow 载荷中读取当前计划阶段的待确认内容。
function planningClarification(
  workflow: WorkflowRunPayload
): WorkflowClarification | undefined {
  const candidates = [
    workflow.summary.clarification,
    workflow.state?.clarification,
    workflow.state?.clarification
  ]
  return candidates.find(
    (value): value is WorkflowClarification =>
      Boolean(value && typeof value === 'object')
  )
}

// 安全读取当前审阅内容或设计产物中的页面数组，不改写原确认门。
function readPages(source?: unknown): PageDesign[] {
  if (!source || typeof source !== 'object' || Array.isArray(source)) return []
  const pages = (source as Record<string, unknown>).pages
  return Array.isArray(pages)
    ? (pages.filter((item) => item && typeof item === 'object') as PageDesign[])
    : []
}

// 仅历史迭代遗留且需求未变更、未过期的旧页面禁用生成/换一换；同版本内修订或产品规划已更新时始终允许重新生成。
function isUiPageActionable(
  page: PageDesign,
  origin?: UiDesignIterationOrigin,
  productPlanStale = false
): boolean {
  if (isPageDeleted(page)) return false
  const status = page.change_status
  if (!status || status === 'added' || status === 'modified') return true
  if (productPlanStale) return true
  return !origin?.designedIn && !origin?.plannedButUndesignedIn
}

// 本轮要删除的页面：已确认不再需要，设计稿只保留"已删除"状态，不允许查看。
// 判定同时认后端注入的 change_status 与页面终态 status：两者任一命中即视为删除。
function isPageDeleted(page: PageDesign): boolean {
  return page.change_status === 'deleted' || page.status === 'deleted'
}

// 在创建规划页面展示逐页设计稿，并收集用户的逐页/全部确认动作。
export default function UiDesignConfirmationPanel({
  artifactView,
  sourcePages,
  readOnly: historyReadOnlyProp = false,
  disabled: actionsDisabled,
  onSubmit,
  workflow,
  activePageId: controlledActivePageId,
  onActivePageChange,
  actingPageIds: controlledActingPageIds,
  onActingPageIdsChange,
  showPreview = true,
  iterationOrigins,
  workspaceRoot,
  onTransferToProductAgent
}: Props): ReactElement | null {
  const clarification = planningClarification(workflow)
  const inPlanningStageEntry = planningWorkflowPhase(workflow) === 'planning_stage_entry'
  const inTechnicalConfiguration = Boolean(inPlanningStageEntry && clarification?.technicalPlanningStep)
  const planningStageEntry = inPlanningStageEntry && !inTechnicalConfiguration
  const historyReadOnly = historyReadOnlyProp || inTechnicalConfiguration
  const readOnly = planningStageEntry || historyReadOnly
  // 阶段交接与后续阶段回看只复用设计稿展示，不把已确认产物重新开放为 UI 生成门。
  const disabled = actionsDisabled || readOnly
  const freshPages = useMemo(() => sourcePages ?? (readOnly || inPlanningStageEntry
    ? readPages(workflow.state?.ui_designs)
    : readPages(clarification)), [clarification, inPlanningStageEntry, readOnly, sourcePages, workflow.state?.ui_designs])
  // 结构性变更触发自动转交产品意图识别后，clarification 会在若干帧内切到
  // design_intent_analysis 的中间态（pages 拿空），导致卡片闪过「暂无可展示的
  // 页面设计稿」。这里记录「上一次确实有页面 + 上一帧处于 structural_change」，
  // 在转交期间用缓存的旧 pages 兜底；一旦 clarification 重新给出非空 pages，
  // 立刻回到实时数据。
  const lastNonEmptyPagesRef = useRef<PageDesign[]>([])
  const wasStructuralChangeRef = useRef<boolean>(false)
  const isStructuralChange = Boolean(
    (clarification as unknown as Record<string, unknown> | undefined)?.structural_change
  )
  useEffect(() => {
    if (freshPages.length > 0) {
      lastNonEmptyPagesRef.current = freshPages
    }
    if (isStructuralChange) {
      wasStructuralChangeRef.current = true
    }
  }, [freshPages, isStructuralChange])
  const inTransferTransition =
    freshPages.length === 0 &&
    wasStructuralChangeRef.current &&
    lastNonEmptyPagesRef.current.length > 0
  const rawPages = inTransferTransition ? lastNonEmptyPagesRef.current : freshPages
  // 后台生成池完成（confirmed/generation_failed）后 workflow 快照可能仍停留在
  // queued/generating。直接读 ui-designs.json 拿到最新 status 覆盖快照，避免卡片
  // 一直显示「生成中」。override 只在本地 acting/generating 页存在时由轮询填充。
  // 快照里的页面没有 code（正式 manifest 只存 code_path），从磁盘补回来，
  // 否则「查看设计稿」按钮禁用、右侧预览也渲染不出东西。
  const { pages: pagesWithCode, loading: refreshing, error: designReadError,
    retry: refreshUiDesigns } = useUiDesignPagesWithCode(workspaceRoot, rawPages)
  // 终态只来自后台落盘事实，停止请求发出时不提前覆盖成 cancelled。
  const pages = pagesWithCode
  // 展示范围只影响中央内容；生成并发、在途任务和确认资格仍读取上面的完整页面集合。
  const artifactPageId = artifactView?.pageId
  const previewVisible = artifactView ? Boolean(artifactPageId) : showPreview
  const selectedArtifactPage = artifactPageId ? pages.find((page) => page.pageId === artifactPageId) : undefined
  const materialReferences = useContext(RequirementMaterialReferencesContext)
  // 同一会话的历史卡也在共享 Provider 内，禁用卡不能展示当前审阅门的引用。
  const screenshotReferences = disabled ? undefined : materialReferences
  const savingScreenshotBinding = screenshotReferences?.savingPageId !== undefined
  const screenshotPages = useMemo(() => pages.flatMap((page) =>
    page.pageId && !isPageDeleted(page) && (!artifactPageId || page.pageId === artifactPageId)
      ? [{ pageId: page.pageId, name: page.name || page.pageId, path: page.path,
        currentMaterialIds: page.screenshot_material_ids ?? [] }]
      : []), [artifactPageId, pages])
  // 最终确认被后端事实校验拒绝时，直接展示确定性错误而不是只停留在当前页面。
  const validationErrors = useMemo(() => {
    const value = clarification?.validation_errors
    return Array.isArray(value) ? value.map(String).filter(Boolean) : []
  }, [clarification])
  // 产品事实变更提示：用户在二次修改跳转设计阶段后改了产品规划（spec / product_plan），
  // 当前 ui_designs 还是按旧 plan 生成或继承的，actions / information_items 可能对不上
  // 新产品事实。后端在 clarification 透传 product_plan_stale 标记，前端在确认卡顶部
  // 给一条黄色提示 —— **提示而非阻断**：用户审视后认为没问题仍可点确认继续。
  const productPlanStale = Boolean(
    (clarification as unknown as Record<string, unknown> | undefined)?.product_plan_stale
  )
  /** 按当前迭代归属与产品规划过期状态判断单页是否允许重新配置或重新生成。 */
  const isPageActionable = (page: PageDesign): boolean =>
    isUiPageActionable(page, iterationOrigins?.[page.pageId || ''], productPlanStale)
  // 用户在调整输入框里提出了结构性变更（新增/删除整个页面），后端识别后通过
  // clarification.structural_change 透传；前端据此弹出「转交产品 Agent」按钮，
  // 点击后把同一段指令作为 design_change_request 提交到下方产品意图识别路径。
  const structuralChangeInstruction = useMemo(() => {
    const raw = clarification as unknown as Record<string, unknown> | undefined
    if (!raw?.structural_change) return ''
    return typeof raw.structural_change_instruction === 'string'
      ? raw.structural_change_instruction
      : ''
  }, [clarification])
  // 结构性变更（新增/删除整个页面）超出 UI 调整范畴。后端识别后通过 clarification
  // 透传指令；前端**自动**把它提交到产品意图识别路径，不需要用户再点一次按钮——
  // 用户输入指令 → 卡片短暂显示「正在分析需要调整的页面…」→ 直接进入产品意图
  // 识别流程，与在下方产品输入框输入同一段指令的体验完全一致。
  const transferFiredRef = useRef<string>('')
  const nonMutatingProductReply = isNonMutatingProductConversation(workflow)
  const awaitingUserInput = workflow.summary.status === 'requires_user_input'
  useEffect(() => {
    if (!structuralChangeInstruction) {
      transferFiredRef.current = ''
      return
    }
    // 仍在锁定或上一轮传输尚未收口前先不写入去重标记，待放开后再触发转交，避免转交被发送锁静默吞掉。
    if (disabled || !onTransferToProductAgent || !awaitingUserInput) return
    // 非修改产品回复会恢复同一个 structural_change 审阅门。卡片跨 run 重建后，
    // 本地 ref 无法记住旧指令已转交，必须依据 preserve 结果停止自动重放。
    if (nonMutatingProductReply) return
    // 同一段指令只触发一次：clarification 在 polling 期间会被多次重放，
    // 没这层去重会把同一请求发给后端 N 次。
    if (transferFiredRef.current === structuralChangeInstruction) return
    transferFiredRef.current = structuralChangeInstruction
    void onTransferToProductAgent(structuralChangeInstruction)
  }, [structuralChangeInstruction, disabled, onTransferToProductAgent, nonMutatingProductReply, awaitingUserInput])
  const [feedback, setFeedback] = useState('')
  const [internalActivePageId, setInternalActivePageId] = useState<string>('')
  // 受控模式（外部传入 activePageId）优先，否则用内部状态。
  const activePageId = controlledActivePageId ?? internalActivePageId
  const setActivePageId = useCallback(
    (next: string | ((prev: string) => string)) => {
      const resolved = typeof next === 'function' ? next(activePageId) : next
      if (onActivePageChange) onActivePageChange(resolved)
      else setInternalActivePageId(resolved)
    },
    [activePageId, onActivePageChange]
  )
  // 全屏查看的设计稿页面（null=关闭）。
  const [fullscreenPage, setFullscreenPage] = useState<PageDesign | null>(null)
  // 页面模板列表统一从 templateService 读取，确保设计确认区使用当前模板清单。
  const templates = useMemo(() => getAvailableTemplates(), [])
  // 正在为哪个页面挑选模板（pageId，null=关闭模板选择弹窗）。
  const [templatePickerFor, setTemplatePickerFor] = useState<string | null>(null)
  // 产物工作台先保存当前视图内的逐页模板草稿，只有点击生成才提交；切换产物视图时丢弃未提交草稿。
  const [templateDraftIds, setTemplateDraftIds] = useState<Record<string, string>>({})
  // 已点击生成/换一换但后端清单尚未回传前，暂存本次生效中的模板，避免切换页面时丢失刚提交的选择。
  const [submittedTemplateIds, setSubmittedTemplateIds] = useState<Record<string, string>>({})
  // 失败/停止重试时的行内补充建议展开页与草稿，按页隔离，切换产物自动收起。
  const [retryAdvicePageId, setRetryAdvicePageId] = useState<string | null>(null)
  const [retryAdviceDrafts, setRetryAdviceDrafts] = useState<Record<string, string>>({})
  const artifactViewKey = artifactView ? (artifactView.pageId || '__list__') : ''
  useEffect(() => {
    setTemplateDraftIds({})
    setTemplatePickerFor(null)
    setRetryAdvicePageId(null)
  }, [artifactViewKey])
  // 正在执行动作（选模板/换一换）的 pageId 集合：这些页渲染区显示加载态，run 完成后清除。
  // 受控模式（外部传入）优先，否则用内部状态；变化时通知外部联动右侧加载态。
  const [internalActingPageIds, setInternalActingPageIds] = useState<string[]>([])
  const actingPageIds = controlledActingPageIds ?? internalActingPageIds
  const actingSet = useMemo(() => new Set(actingPageIds), [actingPageIds])
  // 用 ref 持有最新 actingPageIds，让 setActingPageIds 引用稳定（不随 actingPageIds 变化），
  // 避免 cleanup-effect 依赖 setActingPageIds 时形成"set → 引用变 → effect 重跑 → 又 set"
  // 的自激循环导致 actingPageIds 在 []/[x] 间反复抖动、界面闪烁。
  const actingPageIdsRef = useRef(actingPageIds)
  actingPageIdsRef.current = actingPageIds
  const setActingPageIds = useCallback(
    (next: string[] | ((prev: string[]) => string[])) => {
      const prev = actingPageIdsRef.current
      const resolved = typeof next === 'function' ? next(prev) : next
      if (onActingPageIdsChange) onActingPageIdsChange(resolved)
      else setInternalActingPageIds(resolved)
    },
    [onActingPageIdsChange]
  )
  // 待提交动作队列 + 进行中 run 标记。
  // 点击即入队并加入 acting 集合（立即禁用该页按钮 + 显示"生成中"）。
  // 生成已解耦到进程级 worker pool：单页 run 只入队 + 重读清单，无需攒批。
  // run 进行中（runInFlightRef）只入队不 flush，等 run 完成后 flush 下一批。
  // 保证同一时刻最多一个 run（同 thread 不能并发 Graph run，见 checkpoint 约束）。
  // 不依赖 workflow.status 判断 run 中态（流式快照可能不可靠），只用显式 ref。
  const pendingActionsRef = useRef<
    Array<{ pageId: string; action: 'select_template' | 'regenerate'; templateId?: string; instruction?: string }>
  >([])
  const runInFlightRef = useRef(false)
  // 提交 adjust 时的 runId：新一轮 run 一旦开始就会换代，用于区分"提交瞬间"与"新一轮已开始"。
  const adjustRunIdRef = useRef('')
  // 用 ref 持有最新的 onSubmit/workflow，供 flushPendingActions 等稳定 callback 使用，
  // 避免 callback 依赖 workflow（每次轮询都变）导致引用变化触发 effect 自激循环。
  const onSubmitRef = useRef(onSubmit)
  onSubmitRef.current = onSubmit
  const workflowRef = useRef(workflow)
  workflowRef.current = workflow
  // 是否已观察到本轮 run 真正进入 running（后端流式推送 status=running）。
  // flush 瞬间 workflowStatus 可能还是上一轮残留的 requires_user_input（run 尚未开始
  // 流式），若据此判定 run 完成会提前重置 runInFlightRef，导致同 thread 并发新 run
  // （AsyncSqliteSaver checkpoint 链冲突，workflow 回退到 requirements 节点）。
  // 只有先观察到 running、再回到 requires_user_input 才算本轮 run 真正完成。
  const observedRunningRef = useRef(false)
  // 斜杠提及：输入框输入 / 后弹出页面列表浮层。
  const [mentionOpen, setMentionOpen] = useState(false)
  const [mentionQuery, setMentionQuery] = useState('')
  const feedbackRef = useRef<HTMLTextAreaElement | null>(null)

  // 确认状态以后端 page.status 为权威源：选模板或换一换成功后后端置 confirmed。
  // 不强制要求 page.code：manifest 落盘时剥离 code，no-op resume 回填 code 有延迟，
  // 确认状态以后端 page.status 为权威源：选模板或换一换成功后后端置 confirmed。
  // 不强制要求 page.code：manifest 落盘时剥离 code，no-op resume 回填 code 有延迟，
  // 若要求 code 非空才算确认，生成成功的页会短暂显示「未生成」。code 仅用于
  // 「查看设计稿」按钮的 disabled 判断（各自检查 page.code），不影响确认状态。
  const isPageConfirmed = useCallback(
    (page: PageDesign): boolean => page.status === 'confirmed',
    []
  )
  // 旧代码仍可供预览，但本轮是否生成成功只认当前 Manifest 状态，与统计一致。
  const isPageConfirmedForDisplay = useCallback(
    (page: PageDesign): boolean => page.status === 'confirmed',
    []
  )
  // 后台生成池处理中：入队（queued）或已领取（generating），尚未产出设计稿。
  // 后端把生成解耦到进程级 worker pool 后，动作 run 会立即返回这些中间状态，
  // 前端据此显示加载态并周期性轮询，直到页面进入 confirmed / generation_failed 终态。
  const isPageGenerating = useCallback(
    (page: PageDesign): boolean =>
      ['queued', 'generating', 'stopping'].includes(String(page.status)),
    []
  )
  // 生成数量仅用于展示；未生成、失败或取消的页面不阻塞下一步。
  const confirmedCount = pages.filter((page) => isPageConfirmed(page)).length
  // 当前处于后台生成池处理中的 pageId 列表（queued / generating），用于轮询与加载态。
  const generatingPageIds = useMemo(
    () =>
      pages
        .filter((page) => isPageGenerating(page))
        .map((page) => page.pageId || '')
        .filter(Boolean),
    [pages, isPageGenerating]
  )
  useEffect(() => {
    // 已结束的只读卡片不保留尚未入队的动作，不能在后续渲染时重放用户已停止的意图。
    if (!disabled || actingPageIds.length || generatingPageIds.length) return
    pendingActionsRef.current = []
    runInFlightRef.current = false
    observedRunningRef.current = false
  }, [disabled, actingPageIds.length, generatingPageIds.length])
  // 当前正在生成中的页面数：合并本地 acting（排除 'adjust' 全局哨兵）与后台池状态，
  // 去重后计数。达到 MAX_CONCURRENT_UI_GENERATION 时禁用其余页面的「生成/换一换」按钮。
  const activeGenerationCount = useMemo(() => {
    const ids = new Set<string>()
    for (const id of actingPageIds) if (id !== 'adjust') ids.add(id)
    for (const id of generatingPageIds) ids.add(id)
    return ids.size
  }, [actingPageIds, generatingPageIds])
  const generationSlotsFull = activeGenerationCount >= MAX_CONCURRENT_UI_GENERATION

  // 设计稿生成进度：文案 + 当前正在生成的那一页（见 uiDesignGenerationProgress 的说明）。
  // 只在 adjust 进行中采信 pageId：run 结束后事件仍留在 workflow.events 里，
  // 不加这道闸门会让那一页永远挂着「生成中」。
  const generationProgress = useMemo(
    () => uiDesignGenerationProgress(workflow.events),
    [workflow.events]
  )
  const adjustingPageId = actingSet.has('adjust') ? generationProgress?.pageId : undefined
  // 调整中的提示文案。adjust 期间所有页都已是 confirmed，若不占住这一行，下面会
  // 显示「所有页面设计稿已确认，可以进入技术规划。」—— 正在生成时这么说等于误导。
  const adjustingHint = actingSet.has('adjust')
    ? generationProgress?.message || '正在调整设计稿…'
    : ''
  // 首次进入 UI 节点或上游修订重开审阅时，后端会先分析上传截图与待生成页面的默认匹配关系，
  // 随后前端读取落盘绑定；两段状态合并展示并暂锁编辑，避免表格先显示空白又突然被自动绑定。
  const matchingDefaultScreenshots = Boolean(
    !readOnly &&
    String(workflow.summary?.status || '') === 'running' &&
    generationProgress?.matchingScreenshots
  )
  const syncingScreenshotReferences = Boolean(
    !readOnly &&
    (matchingDefaultScreenshots || (!disabled && screenshotReferences?.loading))
  )

  // adjust 完成收口：靠 **runId 换代 + run 落回待输入态** 判定，不用进度事件 ——
  // 进度只在生成过程中发，收尾那条也不带"本轮结束"的标记，拿它判完成会漏掉
  // 最后一页之后的空档。
  //
  // 也不能只靠「先观察到 workflow 进入 running」：流式帧可能被批处理合并，错过 running
  // 会让 acting 永久卡住 —— 用户看到「一直在生成中」，而提示让他点「刷新」，那时却连
  // 刷新按钮都没有（按钮只在有 queued/generating 页时渲染，adjust 全程写 confirmed）。
  //
  // 判据拆成两条，避免把"提交瞬间"误判成"已完成"：
  //   1. runId 已换代 → 说明新一轮 run 真的开始了（提交那一刻还是上一轮的 runId）
  //   2. run 落回 requires_user_input → 说明这一轮结束了
  useEffect(() => {
    if (
      !shouldSettleAdjust({
        adjusting: actingSet.has('adjust'),
        submittedRunId: adjustRunIdRef.current,
        currentRunId: String(workflow.runId || ''),
        workflowStatus: String(workflow.summary?.status || '')
      })
    ) {
      return
    }
    runInFlightRef.current = false
    observedRunningRef.current = false
    setActingPageIds([])
  }, [workflow.runId, workflow.summary?.status, actingSet, setActingPageIds])

  // 结构性变更（新增/删除整页）触发的 adjust 不换代 runId：后端在**同一 run** 回落
  // requires_user_input 并回传 structural_change，随后本面板 effect 自动转交产品意图识别
  // （onTransferToProductAgent → 新 run phase=design_intent_analysis）。新 run 因
  // planningNewRoundRef=true 让快照合并走「新一轮」分支另建消息卡，本卡从此冻结不再收帧 ——
  // 上面那个靠「runId 换代 + 落回待输入」的 settle 永远凑不齐条件，'adjust' 哨兵与
  // runInFlightRef 永久残留，卡片底部常挂「正在调整设计稿…」。
  //
  // 这里补一条针对该场景的 settle：本卡仍处于 adjust 态、clarification 已读不到 pages
  // （被 design_intent_analysis 中间态覆盖）、且 workflow 阶段已离开 ui_confirmation 时，
  // 说明本卡已被意图识别接管，立即本地收尾。旧卡凭 lastNonEmptyPagesRef 缓存继续显示旧
  // 设计稿，「正在调整设计稿…」消失，由意图识别进度卡无缝接替。
  const phase = planningWorkflowPhase(workflow)
  useEffect(() => {
    if (!actingSet.has('adjust')) return
    if (freshPages.length > 0) return
    if (!phase || phase === 'ui_confirmation') return
    runInFlightRef.current = false
    observedRunningRef.current = false
    setActingPageIds([])
  }, [phase, freshPages.length, actingSet, setActingPageIds])

  /** 等待在途设计任务结束后提交确认，不要求所有页面生成成功。 */
  const confirmAll = (): void => {
    if (disabled || uiGenerationInProgress || savingScreenshotBinding) return
    const feedbackText = feedback.trim()
    if (feedbackText) {
      // 确认按钮带有修改意见时仍按 UI 调整提交，不能把意见吞成确认。
      submitAdjustPages()
      return
    }
    // 提交一句明确的全部确认信号，并显式标记为确认动作，避免后端从文案猜测用户意图。
    const message = '确认全部设计稿'
    onSubmit(
      workflow,
      { ui_design_confirmation: message, __applicationPlanningAction: 'confirm' }
    )
  }

  // 把队列中所有待处理 action 取出，提交一个 run。单 action 仍发单 action dict
  // （向后兼容），多 action 发 {action:'multi', actions:[...]}，后端入队到进程级
  // worker pool 异步生成。提交前置 runInFlight=true。
  const flushPendingActions = useCallback((): void => {
    if (pendingActionsRef.current.length === 0) return
    const batch = pendingActionsRef.current.splice(0)
    runInFlightRef.current = true
    observedRunningRef.current = false
    const payload =
      batch.length === 1
        ? {
            pageId: batch[0].pageId,
            action: batch[0].action,
            ...(batch[0].templateId ? { templateId: batch[0].templateId } : {}),
            ...(batch[0].instruction ? { instruction: batch[0].instruction } : {})
          }
        : { action: 'multi', actions: batch }
    // 用 ref 持有的最新 onSubmit/workflow，避免本 callback 依赖 workflow
    // （workflow 每次轮询都会变，会让 flushPendingActions 引用变化，进而触发
    // cleanup-effect 依赖它而反复重跑、形成 actingPageIds 抖动闪烁）。
    onSubmitRef.current(workflowRef.current, { ui_design_action: payload, __applicationPlanningAction: 'ui_action' })
  }, [])

  const cancellation = useUiDesignCancellation(workspaceRoot, (pageId) => {
    setActingPageIds((prev) => prev.filter((id) => id !== pageId))
    if (String(workflowRef.current.summary?.status || '') !== 'running') {
      runInFlightRef.current = false
      observedRunningRef.current = false
    }
    refreshUiDesigns()
  })
  /** 尚未提交的本地意图直接移除，已提交的任务由后台核对身份后停止。 */
  const cancelPageGeneration = async (pageId: string): Promise<void> => {
    const queued = pendingActionsRef.current.some((item) => item.pageId === pageId)
    if (queued) {
      pendingActionsRef.current = pendingActionsRef.current.filter((item) => item.pageId !== pageId)
      setActingPageIds((prev) => prev.filter((id) => id !== pageId))
      return
    }
    await cancellation.cancel(pageId)
  }

  // 逐页"选模板"或"重新生成"：点击即把该页加入 acting 集合（立即禁用该页按钮 +
  // 显示"生成中"）并入队。生成已解耦到进程级 worker pool，单页 run 只负责入队 +
  // 重读清单、开销极小，因此无 run 进行中时立即 flush 单页 action，不再攒批。
  // 并发上限与后端 pool 对齐（MAX_CONCURRENT_UI_GENERATION）：达到上限时拒绝新提交，
  // 避免一次性入队过多页面把模型调用挤爆导致输出为空/截断失败。run 进行中只入队，
  // 等 run 完成后 cleanup-effect 自动 flush 下一批。已在处理中（本地 acting 或后台
  // queued/generating）的页跳过，避免重复入队。
  const submitPageAction = useCallback(
    (pageId: string, action: 'select_template' | 'regenerate', templateId?: string, instruction?: string): void => {
      if (disabled || savingScreenshotBinding || actingSet.has(pageId)) return
      const page = pages.find((p) => (p.pageId || '') === pageId)
      if (page && isPageGenerating(page)) return
      // 并发上限与后端 pool 对齐：用 ref 实时计数已入队页面，避免快速连点时
      // React state 异步更新导致 generationSlotsFull 仍是旧值、多个点击同时通过。
      // actingPageIdsRef 在 render 时同步赋值，但连点同一 tick 内不会重 render，
      // 所以这里用 pendingActionsRef + actingPageIdsRef 合并去重做实时判断。
      const inFlightIds = new Set<string>()
      for (const id of actingPageIdsRef.current) if (id !== 'adjust') inFlightIds.add(id)
      for (const item of pendingActionsRef.current) inFlightIds.add(item.pageId)
      for (const id of generatingPageIds) inFlightIds.add(id)
      if (inFlightIds.size >= MAX_CONCURRENT_UI_GENERATION) return
      const normalizedInstruction = instruction?.trim() || undefined
      setActingPageIds((prev) => (prev.includes(pageId) ? prev : [...prev, pageId]))
      setTemplateDraftIds((prev) => {
        if (!(pageId in prev)) return prev
        const next = { ...prev }
        delete next[pageId]
        return next
      })
      setSubmittedTemplateIds((prev) => {
        if (action === 'select_template' && templateId) return { ...prev, [pageId]: templateId }
        if (!(pageId in prev)) return prev
        const next = { ...prev }
        delete next[pageId]
        return next
      })
      setRetryAdvicePageId((current) => (current === pageId ? null : current))
      if (normalizedInstruction) {
        setRetryAdviceDrafts((prev) => {
          if (!(pageId in prev)) return prev
          const next = { ...prev }
          delete next[pageId]
          return next
        })
      }
      pendingActionsRef.current.push({
        pageId,
        action,
        templateId,
        ...(normalizedInstruction ? { instruction: normalizedInstruction } : {})
      })
      onActivePageChange?.(pageId)
      setTemplatePickerFor(null)
      if (runInFlightRef.current) return
      // 无 run 进行中：立即提交单页动作，生成由后台 pool 异步完成。
      flushPendingActions()
    },
    [disabled, actingSet, flushPendingActions, generatingPageIds, isPageGenerating, onActivePageChange, pages, savingScreenshotBinding, setActingPageIds]
  )

  // 合并当前视图未提交草稿与在途生成中的已提交模板，既防止切换产物泄漏未提交草稿，也避免生成瞬间表格闪烁。
  const effectiveTemplateIds = useMemo(() => {
    const merged: Record<string, string> = {}
    for (const [id, templateId] of Object.entries(submittedTemplateIds)) {
      const page = pages.find((item) => item.pageId === id)
      if (actingSet.has(id) || (page && isPageGenerating(page))) merged[id] = templateId
    }
    return { ...merged, ...templateDraftIds }
  }, [actingSet, isPageGenerating, pages, submittedTemplateIds, templateDraftIds])

  // 从输入框文本解析 @页面名 提及，映射回 pageId。按已知页面名/ID 做最长匹配，
  // 不能按空白切分：页面名可以带空格（产品计划里的 "Hello World"，pageId 是
  // hello_world），切出来的 "Hello" 匹配不到任何页，pageIds 为空会让本页不显示
  // 「生成中」（后端仍会按 instruction 调整，表现为"预览变了、状态没动"）。
  const parseMentionedPageIds = useCallback(
    (text: string): { pageIds: string[]; instruction: string } =>
      parseDesignMentions({ text, pages }),
    [pages]
  )

  // 排队、生成和停止尚未完成时等待；未生成、失败和已停止不限制下一步。
  const uiGenerationInProgress =
    actingPageIds.length > 0 || generatingPageIds.length > 0 || runInFlightRef.current

  /** 单页跳过或恢复审阅状态：只改变该页是否参与本轮设计，不触发整阶段跳过或自动生成。 */
  const submitPageReviewAction = useCallback(
    (pageId: string, action: 'skip_ui_design' | 'restore_ui_design'): void => {
      if (actionsDisabled || savingScreenshotBinding || runInFlightRef.current || actingSet.has('adjust')) return
      if (action === 'skip_ui_design' && (readOnly || actingSet.has(pageId))) return
      if (action === 'restore_ui_design' && historyReadOnly) return
      const target = pages.find((item) => (item.pageId || '') === pageId)
      if (action === 'skip_ui_design' && target && isPageGenerating(target)) return
      if (action === 'skip_ui_design') {
        setTemplateDraftIds((prev) => {
          if (!(pageId in prev)) return prev
          const next = { ...prev }
          delete next[pageId]
          return next
        })
      }
      onSubmit(workflow, {
        ui_design_action: { action, pageId },
        __applicationPlanningAction: 'ui_action'
      })
    },
    [actingSet, actionsDisabled, historyReadOnly, isPageGenerating, onSubmit, pages, readOnly, savingScreenshotBinding, workflow]
  )

  /** 取消某页的重新配置时清空该页未提交的模板草稿，确保再次进入时回显原生效模板。 */
  const clearTemplateDraft = useCallback((pageId: string): void => {
    setTemplateDraftIds((prev) => {
      if (!(pageId in prev)) return prev
      const next = { ...prev }
      delete next[pageId]
      return next
    })
  }, [])

  // 多页调整提交：解析 @页面名（可选）+ 调整指令，提交 adjust_pages 动作。
  // 无 @页面名时 pageIds 为空，后端让大模型根据 instruction 自行判断调整哪些页面。
  const submitAdjustPages = useCallback((): void => {
    // 生成中不发新 run：同 thread 不能并发，提交会被 checkpoint 约束吞掉（点了没反应）。
    // 按钮与 Enter 已各自拦一道，这里再兜一道，覆盖任何新增的调用入口。
    if (disabled || uiGenerationInProgress || savingScreenshotBinding) return
    const { pageIds, instruction } = parseMentionedPageIds(feedback)
    if (!instruction) return
    // 'adjust' 是全局哨兵（禁用跳过/进入规划等动作）；同时带上真实目标页 id，
    // 右侧预览面板按 actingSet.has(pageId) 判 loading —— 只放哨兵的话预览区
    // 不会有任何加载反馈，用户看到的是旧设计稿一直停在那里。
    setActingPageIds([...pageIds, 'adjust'])
    runInFlightRef.current = true
    adjustRunIdRef.current = String(workflow.runId || '')
    observedRunningRef.current = false
    onSubmit(workflow, {
      ui_design_action: {
        action: 'adjust_pages',
        pageIds,
        instruction,
      },
      __applicationPlanningAction: 'ui_action'
    })
    setFeedback('')
  }, [disabled, feedback, onSubmit, parseMentionedPageIds, savingScreenshotBinding, uiGenerationInProgress, workflow])

  // 输入框变更：检测光标前最近的 / 触发提及浮层。
  const handleFeedbackChange = useCallback(
    (event: React.ChangeEvent<HTMLTextAreaElement>): void => {
      const val = event.target.value
      setFeedback(val)
      const el = event.target
      const caret = el.selectionStart ?? val.length
      // 光标前最近一段文本，找最后一个 / 且其后无空格（正在输入提及查询）。
      const before = val.slice(0, caret)
      const slashIdx = before.lastIndexOf('/')
      if (slashIdx < 0) {
        setMentionOpen(false)
        return
      }
      const afterSlash = before.slice(slashIdx + 1)
      // / 后到光标之间无空格才算提及输入中。
      if (/\s/.test(afterSlash)) {
        setMentionOpen(false)
        return
      }
      setMentionQuery(afterSlash)
      setMentionOpen(true)
    },
    []
  )

  // 选中某个页面：把当前 /查询 替换为 @页面名 。
  const insertMention = useCallback(
    (page: PageDesign): void => {
      const el = feedbackRef.current as unknown as
        | { focus: () => void; input?: HTMLTextAreaElement | null; resizableTextArea?: { textArea: HTMLTextAreaElement } | null }
        | null
      const val = feedback
      const caret = el?.input?.selectionStart ?? el?.resizableTextArea?.textArea.selectionStart ?? val.length
      const before = val.slice(0, caret)
      const slashIdx = before.lastIndexOf('/')
      if (slashIdx < 0) return
      const after = val.slice(caret)
      const insert = `@${page.name || page.pageId} `
      const next = before.slice(0, slashIdx) + insert + after
      const pos = slashIdx + insert.length
      setFeedback(next)
      setMentionOpen(false)
      // setFeedback 后 DOM 更新需要一帧，用 setTimeout 在更新后定位光标。
      setTimeout(() => {
        const textarea = el?.input ?? el?.resizableTextArea?.textArea
        if (textarea) {
          el?.focus()
          textarea.setSelectionRange(pos, pos)
        }
      }, 0)
    },
    [feedback]
  )

  // 提及浮层候选页面：按查询过滤，排除已在文本中 @ 过的（避免重复）。
  const mentionCandidates = useMemo(() => {
    if (!mentionOpen) return []
    const { pageIds: already } = parseMentionedPageIds(feedback)
    const query = mentionQuery.trim().toLowerCase()
    return pages.filter((p) => {
      const pid = p.pageId || ''
      if (already.includes(pid)) return false
      const name = (p.name || pid).toLowerCase()
      return !query || name.includes(query)
    })
  }, [mentionOpen, mentionQuery, feedback, pages, parseMentionedPageIds])

  // 调整按钮是否可用：输入框有非空内容 + 非 run 中。
  // 不强制要求 @页面名——用户可直接用自然语言描述，由大模型判断调整哪些页面。
  const { pageIds: mentionedPageIds } = useMemo(
    () => parseMentionedPageIds(feedback),
    [feedback, parseMentionedPageIds]
  )
  const canAdjust = !disabled && feedback.trim().length > 0
  // 生成中禁止**发送**调整指令：同 thread 不能并发 run，此时提交会被 checkpoint 约束吞掉，
  // 表现为"点了没反应"。输入框本身仍可编辑（用户可以先写完再等），只是发不出去。
  const canSubmitAdjust = canAdjust && !uiGenerationInProgress && !savingScreenshotBinding

  // 在模板选择弹窗中确认选中某个模板。
  const confirmTemplatePick = useCallback(
    (templateId: string): void => {
      if (!templatePickerFor) return
      if (artifactView) {
        setTemplateDraftIds((current) => ({ ...current, [templatePickerFor]: templateId }))
        setTemplatePickerFor(null)
        return
      }
      submitPageAction(templatePickerFor, 'select_template', templateId)
    },
    [templatePickerFor, artifactView, submitPageAction]
  )

  // 非产物工作台沿用默认选中；工作台只由左侧产物树决定当前页面，清单不能被默认跳成单页。
  useEffect(() => {
    if (!artifactView && !activePageId && pages.length > 0) {
      setActivePageId(pages[0].pageId || '')
    }
  }, [activePageId, artifactView, pages])

  // 后端 run 完成后清除本批 acting 加载态并重置 runInFlight。
  // 完成信号：先观察到本轮 run 进入 running（observedRunningRef=true），再回到
  // requires_user_input。flush 瞬间 workflowStatus 可能仍是上一轮残留的
  // requires_user_input（run 尚未开始流式），此时 observedRunningRef=false，不清理，
  // 避免提前重置 runInFlightRef 导致同 thread 并发新 run（AsyncSqliteSaver checkpoint
  // 链冲突，workflow 回退到 requirements 节点）。
  const workflowStatus = workflow.summary?.status
  useEffect(() => {
    if (workflowStatus === 'running') {
      observedRunningRef.current = true
    }
    if (workflowStatus !== 'requires_user_input') return
    if (!observedRunningRef.current) return
    if (!runInFlightRef.current && pendingActionsRef.current.length === 0) return
    observedRunningRef.current = false
    runInFlightRef.current = false
    if (pendingActionsRef.current.length > 0) {
      // 下一批：保留这些 pageId 的 acting 态（run 中继续显示生成中 + 禁用按钮），
      // 清掉已完成的。必须在 flushPendingActions（splice 清空队列）之前读 pageId。
      const nextBatchPageIds = pendingActionsRef.current.map((b) => b.pageId)
      setActingPageIds(nextBatchPageIds)
      flushPendingActions()
    } else {
      setActingPageIds([])
    }
  }, [workflowStatus, flushPendingActions, setActingPageIds])

  // 展示读取只使用共享源码源；刷新、后台完成和停止成功都不提交整轮规划同步。

  // 后台池真实终态纠正本地瞬态：页面已是 confirmed/generation_failed/cancelled 的，
  // 若本地 actingSet 仍含它（run 流中断/状态序列未满足导致 acting 未清），从
  // actingSet 移除——否则卡片永远显示「生成中」、按钮永远禁用、用户无法重试。
  // 这是后台 worker 池架构下的事实权威：池写完终态，本地「点击后置位」的加载态
  // 必须让位。generation_failed 时还要复位 runInFlightRef（否则后续 submitPageAction
  // 永远 early-return、彻底死锁）。
  //
  // 终态取合并后的 pages（含磁盘 status 与本地 override），而不是只看本地 override：
  // 页面数据现在由 useUiDesignPagesWithCode 从磁盘补全，池写下的终态在那份数据里。
  useEffect(() => {
    // adjust 期间页面状态全程保持 confirmed（后端只重写代码、不改状态），
    // 终态判据会立刻把刚置上的 acting 清掉，loading 一闪就没。adjust 的收口
    // 由上面「workflow 回到 requires_user_input」那条 effect 负责。
    if (actingSet.has('adjust')) return
    const terminalIds = pages
      .filter((page) =>
        ['confirmed', 'generation_failed', 'cancelled'].includes(String(page.status || ''))
      )
      .map((page) => String(page.pageId || ''))
      .filter(Boolean)
    if (terminalIds.length === 0) return
    const stuck = terminalIds.filter((pageId) => actingSet.has(pageId))
    if (stuck.length === 0) return
    const stuckSet = new Set(stuck)
    setActingPageIds((prev) => prev.filter((id) => !stuckSet.has(id)))
    // 全部 acting 页都已到终态：本轮 run 的入队提交其实早已返回（只是流式状态
    // 序列没满足导致 runInFlight 未复位）。强制复位，让重试/全部生成恢复可用。
    const remaining = actingPageIdsRef.current.filter((id) => !stuckSet.has(id))
    if (remaining.length === 0) {
      runInFlightRef.current = false
      observedRunningRef.current = false
      // 复位后若队列里还有积压动作（runInFlight 卡住期间用户点击只入队未提交），
      // 立即 flush 提交——否则只能等 workflowStatus 变化触发清理 effect，
      // 而 refresh/入队型 run 的状态帧可能被批处理吞掉，队列永久滞留，
      // 表现为"点了没反应，直到某个外部事件后才突然一起生效"。
      if (pendingActionsRef.current.length > 0) {
        flushPendingActions()
      }
    }
  }, [pages, actingSet, setActingPageIds, flushPendingActions])

  // runInFlight 看门狗：入队型 run（只入队 + 重读清单）几秒就该返回。置位后 90 秒
  // 仍未观察到 running → requires_user_input 完成序列，说明 SSE 流中断/后端异常，
  // 强制复位 runInFlightRef/observedRunningRef 并清空 actingSet——否则若磁盘轮询
  // 也拿不到终态（run 根本没执行到入队、ui-designs.json 无更新），actingSet
  // 会永久卡住导致 generateAll/submitPageAction/refreshUiDesigns 全部 early-return
  // 的全局死锁。清空后卡片回到可重试态；若后台池其实仍在生成，下一轮磁盘
  // 轮询会把 queued/generating 状态带回（isPageGenerating 驱动），不会丢失真实进度。
  useEffect(() => {
    if (!runInFlightRef.current) return
    const watchdog = window.setTimeout(() => {
      if (runInFlightRef.current) {
        runInFlightRef.current = false
        observedRunningRef.current = false
        setActingPageIds((prev) => (prev.length > 0 ? [] : prev))
        // 看门狗复位后同样 flush 积压队列：卡死期间用户点击只入了队，
        // 复位后若不主动提交，这些动作会永久滞留（依赖 workflowStatus
        // 变化的清理 effect 可能永远等不到变化）。
        if (pendingActionsRef.current.length > 0) {
          flushPendingActions()
        }
      }
    }, 90_000)
    return () => window.clearTimeout(watchdog)
  }, [actingPageIds, setActingPageIds, flushPendingActions])

  const artifactPageGenerating = Boolean(artifactPageId && selectedArtifactPage &&
    (actingSet.has(artifactPageId) || isPageGenerating(selectedArtifactPage)))
  const previewedPage = useMemo(() => {
    if (!previewVisible || pages.length === 0) return undefined
    const targetId = artifactPageId || activePageId
    const found = pages.find((item, index) => (item.pageId || `page-${index + 1}`) === targetId)
    return found ?? (artifactPageId ? undefined : pages[0])
  }, [activePageId, artifactPageId, pages, previewVisible])
  const previewedPageId = previewedPage?.pageId || ''
  const previewedPageGenerating = Boolean(
    previewedPage &&
    previewedPageId &&
    !isPageDeleted(previewedPage) &&
    (actingSet.has(previewedPageId) || isPageGenerating(previewedPage))
  )
  // 仅当当前正在浏览的单页处于活跃生成态时订阅后台池 AG-UI 实时阶段与模型尾流。
  const liveProgress = useUiDesignLiveProgress(workspaceRoot, previewedPageId, previewedPageGenerating)

  if (!clarification && !sourcePages) return null

  return (
    <section className={cx('planning-question-panel', 'is-ui-confirmation', artifactView && 'is-artifact-view')}>
      {cancellation.error ? <Alert type="error" showIcon message={cancellation.error} /> : null}
      {designReadError ? <Alert type="error" showIcon message={designReadError}
        action={<Button onClick={refreshUiDesigns}>重新读取</Button>} /> : null}
      <header className={cx('planning-question-panel-header', artifactView && 'ui-design-artifact-heading')}>
        <span className={cx(artifactView ? 'ui-design-artifact-section-icon' : 'planning-question-panel-icon')}>
          {artifactView ? artifactPageId ? <PictureOutlined /> : <UnorderedListOutlined /> : <CheckOutlined />}
        </span>
        <div className={cx('ui-design-header-copy')}>
          <h4>{artifactView ? artifactPageId ? `${selectedArtifactPage?.name || '当前页面'} · 设计稿` : '设计稿清单' : 'UI设计稿'}</h4>
          <p>
            {artifactView
              ? planningStageEntry ? '已确认的设计稿仍可浏览，进入计划阶段请在右侧确认。'
                : historyReadOnly ? '历史设计稿仍可浏览，当前仅用于查看。'
                : artifactPageId ? '预览当前页面，或重新选择模板与生成方式。' : '逐页选择模板或参考材料，再生成设计稿。'
              : '如需视觉参考可选择模板或换一换生成UI设计稿。对于已生成的UI设计稿，将作为后续生成页面时的参考内容。'}
          </p>
          {actingPageIds.length > 0 || generatingPageIds.length > 0 ? (
            <span className={cx('ui-design-processing-hint')}>
              {actingSet.has('adjust')
                ? '正在调整设计稿，完成后点「刷新」查看结果…'
                : `正在生成 ${new Set([...actingPageIds, ...generatingPageIds]).size} 个页面设计稿，完成后点「刷新」查看结果…`}
            </span>
          ) : null}
        </div>
        {pages.length > 0 && (!artifactView || !artifactPageId) ? (
          <span className={cx('ui-design-progress-badge', artifactView && 'ui-design-artifact-count')}>
            {artifactView ? `共 ${pages.length} 个页面` : `${confirmedCount} / ${pages.length}`}
          </span>
        ) : null}
        {actingPageIds.length > 0 || generatingPageIds.length > 0 || (artifactView && artifactPageId && selectedArtifactPage && !isPageDeleted(selectedArtifactPage)) ? (
          <div className={cx('ui-design-artifact-header-actions')}>
            {actingPageIds.length > 0 || generatingPageIds.length > 0 ? (
              <Button
                className={cx('ui-design-refresh-btn')}
                disabled={disabled || refreshing}
                icon={<ReloadOutlined />}
                loading={refreshing}
                onClick={refreshUiDesigns}
                size="small"
                title="刷新查看后台生成池最新进度"
              >
                刷新
              </Button>
            ) : null}
            {artifactView && artifactPageId && selectedArtifactPage && !isPageDeleted(selectedArtifactPage) ? (
              <>
                {!readOnly && artifactPageGenerating ? (
                  <Button
                    className={cx('ui-design-artifact-stop-btn')}
                    icon={<StopOutlined />}
                    loading={cancellation.stopping.includes(artifactPageId)}
                    onClick={() => void cancelPageGeneration(artifactPageId)}
                    size="small"
                    title="停止本页生成，并等待后台退出"
                  >
                    {cancellation.stopping.includes(artifactPageId) || selectedArtifactPage.status === 'stopping' ? '正在停止' : '停止'}
                  </Button>
                ) : !readOnly && selectedArtifactPage.code && generationSlotsFull ? (
                  <Tooltip title={`仅支持同时 ${MAX_CONCURRENT_UI_GENERATION} 个UI设计稿正在生成，请稍后...`}>
                    <Button className={cx('ui-design-artifact-regenerate-btn')} disabled icon={<ReloadOutlined />} size="small">
                      换一换
                    </Button>
                  </Tooltip>
                ) : !readOnly && selectedArtifactPage.code ? (
                  <Button
                    className={cx('ui-design-artifact-regenerate-btn')}
                    disabled={disabled || savingScreenshotBinding || !isPageActionable(selectedArtifactPage)}
                    icon={<ReloadOutlined />}
                    onClick={() => submitPageAction(artifactPageId, 'regenerate')}
                    size="small"
                    title={!isPageActionable(selectedArtifactPage) ? '旧页面（需求未变更），无需重新生成' : '重新生成本页设计稿'}
                  >
                    换一换
                  </Button>
                ) : null}
                {selectedArtifactPage.code ? (
                  <Button
                    className={cx('ui-design-preview-fullscreen-btn')}
                    icon={<FullscreenOutlined />}
                    onClick={() => setFullscreenPage(selectedArtifactPage)}
                    size="small"
                    title="放大查看设计稿"
                  >
                    放大
                  </Button>
                ) : null}
              </>
            ) : null}
          </div>
        ) : null}
      </header>

      {!disabled ? <UiDesignScreenshotReferences pages={screenshotPages} disabled={uiGenerationInProgress || syncingScreenshotReferences} /> : null}

      {syncingScreenshotReferences ? (
        <div role="status" aria-live="polite" className={cx('ui-design-reference-matching-banner')}>
          <LoadingOutlined spin />
          <span>
            {matchingDefaultScreenshots
              ? generationProgress?.message || '正在分析上传的原型/截图与页面的默认参考关系，匹配完成后将自动绑定并开放选择…'
              : '正在加载页面默认参考绑定，请稍候…'}
          </span>
        </div>
      ) : null}

      {productPlanStale ? (
        <Alert
          type="warning"
          showIcon
          message="检测到产品规划已更新"
          description={
            <span>
              当前设计稿基于旧的产品规划生成或继承，可能与最新需求不符。
              建议先逐页「重新配置」或进入单页「换一换」重新生成受影响的页面，再确认进入计划阶段；
              审视后认为不影响也可以直接点击下一步。
            </span>
          }
          style={{ marginBottom: 12 }}
          // antd v4 的 Alert 在「message 单行 + description 多行」时，图标默认对齐
          // 整个内容块的中线，导致图标相对 message 偏上。用 className 覆写
          // `.ant-alert-icon` 让其与首行（message）对齐。
          className={cx('ui-design-stale-alert')}
        />
      ) : null}

      {validationErrors.length > 0 ? (
        <Alert
          description={validationErrors.map((error) => (
            <div key={error}>{error}</div>
          ))}
          message="设计稿未通过产品事实一致性校验"
          showIcon
          type="error"
        />
      ) : null}

      {pages.length === 0 ? (
        <Paragraph type="secondary">暂无可展示的页面设计稿。</Paragraph>
      ) : artifactPageId && !selectedArtifactPage ? (
        <Paragraph type="secondary">当前页面不在设计清单中，请从应用产物重新选择。</Paragraph>
      ) : previewVisible ? (
        <>
          <div className={cx('ui-design-body')}>
            {!artifactView ? <aside className={cx('ui-design-anchor')}>
              <div className={cx('ui-design-anchor-actions')}>
                <Text className={cx('ui-design-anchor-summary')} type="secondary">
                  {`已生成 ${confirmedCount}/${pages.length} 个页面`}
                </Text>
              </div>
              <nav className={cx('ui-design-anchor-list')}>
                {pages.map((page, index) => {
                  const pageId = page.pageId || `page-${index + 1}`
                  const confirmed = isPageConfirmedForDisplay(page)
                  const deleted = isPageDeleted(page)
                  const active = activePageId === pageId
                  return (
                    <button
                      className={cx(
                        'ui-design-anchor-item',
                        confirmed && 'is-confirmed',
                        deleted && 'is-deleted',
                        active && 'is-active'
                      )}
                      key={pageId}
                      // 已删除页面不可查看：禁用后连选中都不允许。
                      disabled={disabled || deleted}
                      onClick={() => setActivePageId(pageId)}
                      title={deleted ? '该页面已在本轮需求中删除' : undefined}
                      type="button"
                    >
                      <span className={cx('ui-design-anchor-index')}>
                        {deleted ? <DeleteOutlined /> : confirmed ? <CheckOutlined /> : index + 1}
                      </span>
                      <span className={cx('ui-design-anchor-label')}>
                        {page.name || pageId}
                      </span>
                    </button>
                  )
                })}
              </nav>
            </aside> : null}

            <div className={cx('ui-design-content')}>
              {(() => {
                const activeIndex = pages.findIndex(
                  (p, i) => (p.pageId || `page-${i + 1}`) === (artifactPageId || activePageId)
                )
                const page = activeIndex >= 0 ? pages[activeIndex] : pages[0]
                if (!page) return null
                const index = activeIndex >= 0 ? activeIndex : 0
                const pageId = page.pageId || `page-${index + 1}`
                const confirmed = isPageConfirmedForDisplay(page)
                const deleted = isPageDeleted(page)
                const generating = actingSet.has(pageId) || isPageGenerating(page)
                const selectedTemplateId = effectiveTemplateIds[pageId] || page.template_id || ''
                return (
                  <div
                    className={cx(
                      'ui-design-card',
                      confirmed && 'is-confirmed',
                      deleted && 'is-deleted'
                    )}
                    key={pageId}
                  >
                    <div className={cx('ui-design-card-header')}>
                      <div className={cx('ui-design-card-meta')}>
                        <span className={cx('ui-design-card-index')}>
                          {index + 1}
                        </span>
                        <div className={cx('ui-design-card-title')}>
                          <Text strong>{page.name || pageId}</Text>
                          {!disabled ? <UiDesignScreenshotReferenceBadge pageId={pageId} /> : null}
                          {deleted ? (
                            // 不使用 antd 的 color="red" 预设：它注入的 .ant-tag-red / .ant-tag
                            // 规则会压过本组件的配色，导致和开发阶段的"待删除"徽标不一致。
                            <Tag className={cx('ui-design-card-deleted-tag')}>
                              待删除
                            </Tag>
                          ) : null}
                          {page.path ? (
                            <Text className={cx('ui-design-card-path')} code>
                              {page.path}
                            </Text>
                          ) : null}
                          {page.template_id ? (
                            <Text className={cx('ui-design-card-template-tag')} type="secondary">
                              <LayoutOutlined /> {templates.find((t) => t.manifest.id === page.template_id)?.manifest.name || page.template_id}
                            </Text>
                          ) : null}
                        </div>
                      </div>
                      {deleted || artifactView ? null : (
                      <div className={cx('ui-design-card-actions')}>
                        {!artifactView ? <Button
                          className={cx('ui-design-action-btn')}
                          disabled={!page.code || generating || (disabled && actingSet.has('adjust'))}
                          icon={<EyeOutlined />}
                          onClick={() => setActivePageId(pageId)}
                          title={generating ? '正在生成设计稿' : '在右侧查看设计稿'}
                        >
                          查看设计稿
                        </Button> : null}
                        {!artifactView ? (
                          !generating && generationSlotsFull ? (
                            <Tooltip title={`仅支持同时 ${MAX_CONCURRENT_UI_GENERATION} 个UI设计稿正在生成，请稍后...`}>
                              <Button
                                className={cx('ui-design-action-btn')}
                                disabled
                                icon={<LayoutOutlined />}
                              >
                                选模板
                              </Button>
                            </Tooltip>
                          ) : (
                            <Button
                              className={cx('ui-design-action-btn')}
                              disabled={disabled || savingScreenshotBinding || generating || templates.length === 0 || !isPageActionable(page)}
                              icon={<LayoutOutlined />}
                              onClick={() => setTemplatePickerFor(pageId)}
                              title={!isPageActionable(page) ? '旧页面（需求未变更），无需重新生成' : templates.length === 0 ? '暂无可用页面模板' : '选择模板定版式，由 AI 填入本页内容并重新生成（需等待）'}
                            >
                              选模板
                            </Button>
                          )
                        ) : null}
                        {generating ? (
                          <Button
                            className={cx('ui-design-action-btn')}
                            danger
                            onClick={() => void cancelPageGeneration(pageId)}
                            loading={cancellation.stopping.includes(pageId)}
                            title="停止本页生成，并等待后台退出"
                          >
                            {cancellation.stopping.includes(pageId) || page.status === 'stopping' ? '正在停止' : '停止'}
                          </Button>
                        ) : artifactView && !page.code ? null : !generating && generationSlotsFull ? (
                          <Tooltip title={`仅支持同时 ${MAX_CONCURRENT_UI_GENERATION} 个UI设计稿正在生成，请稍后...`}>
                            <Button
                              className={cx('ui-design-action-btn')}
                              disabled
                              icon={<ReloadOutlined />}
                            >
                              {page.code ? '换一换' : '生成'}
                            </Button>
                          </Tooltip>
                        ) : (
                          <Button
                            className={cx('ui-design-action-btn')}
                            disabled={disabled || savingScreenshotBinding || generating || !isPageActionable(page)}
                            icon={<ReloadOutlined />}
                            onClick={() => submitPageAction(pageId, 'regenerate')}
                            title={!isPageActionable(page) ? '旧页面（需求未变更），无需重新生成' : page.code ? '重新生成本页设计稿' : '生成本页设计稿'}
                          >
                            {page.code ? '换一换' : '生成'}
                          </Button>
                        )}
                      </div>
                      )}
                    </div>
                    {!artifactView && page.description ? (
                      <Paragraph className={cx('ui-design-card-desc')} type="secondary">
                        {page.description}
                      </Paragraph>
                    ) : null}
                    {previewVisible ? (
                      <div className={cx('ui-design-card-preview')}>
                        {deleted ? (
                          // 已删除页面不渲染设计稿：既不能让用户查看，也不能再生成。
                          <div className={cx('ui-design-card-empty', 'is-deleted')}>
                            <DeleteOutlined className={cx('ui-design-card-empty-icon')} />
                            <span className={cx('ui-design-card-empty-title')}>
                              该页面已在本轮需求中删除
                            </span>
                            <span className={cx('ui-design-card-empty-hint')}>
                              开发阶段将一并删除它的页面代码，此处仅保留删除记录。
                            </span>
                          </div>
                        ) : generating ? (
                          <div className={cx('ui-design-card-loading')}>
                            <UiDesignLiveProgressCard progress={liveProgress} />
                          </div>
                        ) : page.status === 'generation_failed' ? (
                          <div className={cx('ui-design-card-empty', 'is-failed')}>
                            <DesignErrorFallbackCard
                              title="设计稿生成遇到了点小波折"
                              subtitle="可点击下方「重试生成」再试一次，或先「补充建议」引导本次生成。"
                              errorDetail={page.error}
                              actions={retryAdvicePageId === pageId ? (
                                <div className={cx('ui-design-retry-advice')}>
                                  <label htmlFor={`ui-design-retry-advice-${pageId}`}>补充生成建议（选填）</label>
                                  <p id={`ui-design-retry-advice-help-${pageId}`}>
                                    AI 会在遵守产品规划的前提下参考你的建议；留空直接按原流程重试。
                                  </p>
                                  <Input.TextArea
                                    id={`ui-design-retry-advice-${pageId}`}
                                    aria-describedby={`ui-design-retry-advice-help-${pageId}`}
                                    autoFocus
                                    rows={3}
                                    maxLength={4000}
                                    disabled={disabled || savingScreenshotBinding || syncingScreenshotReferences || generationSlotsFull || !isPageActionable(page)}
                                    placeholder="例如：布局尽量精简，甘特图任务条单击展开右侧抽屉、双击弹出编辑弹窗。"
                                    value={retryAdviceDrafts[pageId] ?? ''}
                                    onChange={(event) => {
                                      const nextValue = event.target.value
                                      setRetryAdviceDrafts((prev) => ({ ...prev, [pageId]: nextValue }))
                                    }}
                                  />
                                  <div className={cx('ui-design-card-empty-actions', 'ui-design-retry-advice-actions')}>
                                    <Button onClick={() => setRetryAdvicePageId(null)}>取消</Button>
                                    <Button
                                      icon={<ReloadOutlined />}
                                      disabled={disabled || savingScreenshotBinding || syncingScreenshotReferences || generationSlotsFull || !isPageActionable(page)}
                                      onClick={() => submitPageAction(pageId, 'regenerate', undefined, retryAdviceDrafts[pageId])}
                                      type="primary"
                                    >
                                      {(retryAdviceDrafts[pageId] ?? '').trim() ? '带建议重试' : '重试生成'}
                                    </Button>
                                  </div>
                                </div>
                              ) : (
                                <div className={cx('ui-design-card-empty-actions')}>
                                  {!readOnly ? (
                                    <Button
                                      icon={<FormOutlined />}
                                      disabled={disabled || savingScreenshotBinding || syncingScreenshotReferences || generationSlotsFull || !isPageActionable(page)}
                                      onClick={() => setRetryAdvicePageId(pageId)}
                                    >
                                      补充建议
                                    </Button>
                                  ) : null}
                                  <Button
                                    icon={<ReloadOutlined />}
                                    disabled={artifactView ? disabled || savingScreenshotBinding || syncingScreenshotReferences || generationSlotsFull || !isPageActionable(page) : undefined}
                                    onClick={() => submitPageAction(pageId, 'regenerate')}
                                    type="primary"
                                  >
                                    重试生成
                                  </Button>
                                </div>
                              )}
                            />
                          </div>
                        ) : page.status === 'cancelled' ? (
                          <div className={cx('ui-design-card-empty', 'is-cancelled')}>
                            <InboxOutlined className={cx('ui-design-card-empty-icon')} />
                            <span className={cx('ui-design-card-empty-title')}>已停止生成</span>
                            <span className={cx('ui-design-card-empty-hint')}>
                              可点击「重试生成」重新生成本页设计稿，或先「补充建议」引导本次生成。
                            </span>
                            {retryAdvicePageId === pageId ? (
                              <div className={cx('ui-design-retry-advice')}>
                                <label htmlFor={`ui-design-retry-advice-${pageId}`}>补充生成建议（选填）</label>
                                <p id={`ui-design-retry-advice-help-${pageId}`}>
                                  AI 会在遵守产品规划的前提下参考你的建议；留空直接按原流程重试。
                                </p>
                                <Input.TextArea
                                  id={`ui-design-retry-advice-${pageId}`}
                                  aria-describedby={`ui-design-retry-advice-help-${pageId}`}
                                  autoFocus
                                  rows={3}
                                  maxLength={4000}
                                  disabled={disabled || savingScreenshotBinding || syncingScreenshotReferences || generationSlotsFull || !isPageActionable(page)}
                                  placeholder="例如：布局尽量精简，甘特图任务条单击展开右侧抽屉、双击弹出编辑弹窗。"
                                  value={retryAdviceDrafts[pageId] ?? ''}
                                  onChange={(event) => {
                                    const nextValue = event.target.value
                                    setRetryAdviceDrafts((prev) => ({ ...prev, [pageId]: nextValue }))
                                  }}
                                />
                                <div className={cx('ui-design-card-empty-actions', 'ui-design-retry-advice-actions')}>
                                  <Button onClick={() => setRetryAdvicePageId(null)}>取消</Button>
                                  <Button
                                    icon={<ReloadOutlined />}
                                    disabled={disabled || savingScreenshotBinding || syncingScreenshotReferences || generationSlotsFull || !isPageActionable(page)}
                                    onClick={() => submitPageAction(pageId, 'regenerate', undefined, retryAdviceDrafts[pageId])}
                                    type="primary"
                                  >
                                    {(retryAdviceDrafts[pageId] ?? '').trim() ? '带建议重试' : '重试生成'}
                                  </Button>
                                </div>
                              </div>
                            ) : (
                              <div className={cx('ui-design-card-empty-actions')}>
                                {!readOnly ? (
                                  <Button
                                    icon={<FormOutlined />}
                                    disabled={disabled || savingScreenshotBinding || syncingScreenshotReferences || generationSlotsFull || !isPageActionable(page)}
                                    onClick={() => setRetryAdvicePageId(pageId)}
                                  >
                                    补充建议
                                  </Button>
                                ) : null}
                                <Button
                                  icon={<ReloadOutlined />}
                                  disabled={artifactView ? disabled || savingScreenshotBinding || syncingScreenshotReferences || generationSlotsFull || !isPageActionable(page) : undefined}
                                  onClick={() => submitPageAction(pageId, 'regenerate')}
                                  type="primary"
                                >
                                  重试生成
                                </Button>
                              </div>
                            )}
                          </div>
                        ) : page.code ? (
                          <>
                            <DesignRenderer
                              code={page.code}
                              title={`设计稿-${page.name || pageId}`}
                            />
                            {disabled && actingSet.has('adjust') ? (
                              <div className={cx('ui-design-card-adjust-mask')}>
                                <Spin />
                                <span className={cx('ui-design-card-loading-text')}>
                                  正在调整设计稿，请稍后…
                                </span>
                              </div>
                            ) : null}
                          </>
                        ) : page.status === 'skipped' ? (
                          <div className={cx('ui-design-card-empty')}>
                            <PictureOutlined className={cx('ui-design-card-empty-icon')} />
                            <span className={cx('ui-design-card-empty-title')}>
                              本页已跳过 UI 设计
                            </span>
                            <span className={cx('ui-design-card-empty-hint')}>
                              已暂不生成本页设计稿；如需补充设计，可先恢复本页再选择模板或参考材料生成。
                            </span>
                            {!historyReadOnly && !actionsDisabled ? (
                              <div className={cx('ui-design-card-empty-actions')}>
                                <Button
                                  icon={<ReloadOutlined />}
                                  disabled={savingScreenshotBinding || syncingScreenshotReferences || actingSet.has('adjust')}
                                  onClick={() => submitPageReviewAction(pageId, 'restore_ui_design')}
                                  type="primary"
                                >
                                  恢复本页
                                </Button>
                              </div>
                            ) : null}
                          </div>
                        ) : (
                          <div className={cx('ui-design-card-empty')}>
                            <PictureOutlined className={cx('ui-design-card-empty-icon')} />
                            <span className={cx('ui-design-card-empty-title')}>
                              本页尚未生成设计稿
                            </span>
                            <span className={cx('ui-design-card-empty-hint')}>
                              可直接生成设计稿，或先选模板确定版式；生成完成后可继续预览和调整。
                            </span>
                            <div className={cx('ui-design-card-empty-actions')}>
                              <Button
                                icon={<LayoutOutlined />}
                                disabled={disabled || templates.length === 0 || Boolean(artifactView &&
                                  (savingScreenshotBinding || syncingScreenshotReferences || generationSlotsFull || !isPageActionable(page)))}
                                onClick={() => setTemplatePickerFor(pageId)}
                                type={artifactView ? 'default' : 'primary'}
                              >
                                {selectedTemplateId
                                  ? templates.find((item) => item.manifest.id === selectedTemplateId)?.manifest.name || selectedTemplateId
                                  : '选模板'}
                              </Button>
                              {artifactView ? <Button
                                icon={<ReloadOutlined />}
                                disabled={disabled || savingScreenshotBinding || syncingScreenshotReferences || generationSlotsFull || !isPageActionable(page)}
                                onClick={() => {
                                  if (selectedTemplateId) submitPageAction(pageId, 'select_template', selectedTemplateId)
                                  else submitPageAction(pageId, 'regenerate')
                                }}
                                title={syncingScreenshotReferences
                                  ? matchingDefaultScreenshots ? '正在分析上传的原型/截图与页面的默认参考关系，请稍候…' : '正在加载页面参考绑定，请稍候…'
                                  : !isPageActionable(page) ? '旧页面（需求未变更），无需重新生成'
                                  : selectedTemplateId ? '使用所选模板生成本页设计稿' : '直接按需求生成本页设计稿'}
                                type="primary"
                              >
                                生成
                              </Button> : null}
                            </div>
                          </div>
                        )}
                      </div>
                    ) : null}
                    {artifactView && page.description ? (
                      <section className={cx('ui-design-artifact-spec')}>
                        <div className={cx('ui-design-artifact-spec-heading')}>
                          <FileTextOutlined /><h4>{page.name || pageId} · 页面说明</h4>
                        </div>
                        <dl><dt>页面用途</dt><dd>{page.description}</dd></dl>
                      </section>
                    ) : null}
                  </div>
                )
              })()}
            </div>
          </div>
        </>
      ) : artifactView ? (
        <UiDesignArtifactTable
          pages={pages}
          templates={templates}
          templateDraftIds={effectiveTemplateIds}
          activePageId={activePageId}
          disabled={actionsDisabled}
          readOnly={readOnly}
          actingPageIds={actingPageIds}
          adjustingPageId={adjustingPageId}
          generationSlotsFull={generationSlotsFull}
          savingScreenshotBinding={savingScreenshotBinding}
          matchingDefaultScreenshots={matchingDefaultScreenshots}
          stoppingPageIds={cancellation.stopping}
          iterationOrigins={iterationOrigins}
          productPlanStale={productPlanStale}
          references={screenshotReferences?.references}
          onView={setActivePageId}
          onSelectTemplate={setTemplatePickerFor}
          onGenerateTemplate={(pageId, templateId) => submitPageAction(pageId, 'select_template', templateId)}
          onRegenerate={(pageId) => submitPageAction(pageId, 'regenerate')}
          onSkip={!readOnly && !actionsDisabled ? (pageId) => submitPageReviewAction(pageId, 'skip_ui_design') : undefined}
          onRestore={!historyReadOnly && !actionsDisabled && (planningStageEntry || !readOnly) ? (pageId) => {
            // 设计阶段与计划交接入口的恢复均沿原 AG-UI 审阅门提交，不在前端直接改状态。
            submitPageReviewAction(pageId, 'restore_ui_design')
          } : undefined}
          onCancelReconfigure={clearTemplateDraft}
          onStop={(pageId) => { void cancelPageGeneration(pageId) }}
        />
      ) : (
        // 非嵌入消费者继续使用原页面列表；中央产物清单由独立 Ant Design Table 承载。
        <div className={cx('ui-design-page-list')}>
          {pages.map((page, index) => {
            const pageId = page.pageId || `page-${index + 1}`
            const confirmed = isPageConfirmedForDisplay(page)
            // acting 同时覆盖本地瞬时处理（actingSet）与后台生成池状态（queued/generating），
            // 二者都表示该页尚未产出设计稿、正在生成中。
            const acting = actingSet.has(pageId) || isPageGenerating(page)
            // 展示口径比 acting 多一类：多页 adjust 逐页生成的那一页。它既不在本地
            // 队列也不在生成池里（整轮都在同一个 run 内顺序处理），只能靠后端进度事件
            // 认出来 —— 用户没 @ 指定页面时，这是唯一能点亮「生成中」的来源。
            // 刻意不复用给「停止」按钮：本页不在池里，停不掉，不该显示停止。
            const generating = acting || pageId === adjustingPageId
            const deleted = isPageDeleted(page)
            return (
              <div
                className={cx(
                  'ui-design-page-row',
                  confirmed && 'is-confirmed',
                  generating && 'is-acting',
                  deleted && 'is-deleted'
                )}
                key={pageId}
              >
                <div className={cx('ui-design-page-row-meta')}>
                  <span className={cx('ui-design-page-row-index')}>
                    {deleted ? <DeleteOutlined /> : confirmed ? <CheckOutlined /> : index + 1}
                  </span>
                  <div className={cx('ui-design-page-row-title')}>
                    <span className={cx('ui-design-page-row-name-line')}>
                      <Text className={cx('ui-design-page-row-name')} strong>
                        {page.name || pageId}
                      </Text>
                      {deleted ? (
                        // 同上：删除态配色由本地样式表统一，不叠加 antd 的红色预设。
                        <Tag className={cx('ui-design-page-row-status', 'is-deleted')}>
                          待删除
                        </Tag>
                      ) : null}
                      {!disabled ? <UiDesignScreenshotReferenceBadge pageId={pageId} /> : null}
                      {/* 迭代归属：这个页面上次是哪个版本设计的 / 哪个版本该设计却没设计。
                          数据来自后端按迭代记录的页面计划与产出事实。 */}
                      <IterationBadge
                        label={designOriginLabel(iterationOrigins?.[pageId])}
                        origin={designOriginKind(iterationOrigins?.[pageId])}
                        tone={designOriginTone(iterationOrigins?.[pageId])}
                      />
                    </span>
                    {page.path ? (
                      <Text className={cx('ui-design-page-row-path')} code>
                        {page.path}
                      </Text>
                    ) : null}
                    {page.template_id ? (
                      <Text className={cx('ui-design-page-row-template')} type="secondary">
                        <LayoutOutlined /> {templates.find((t) => t.manifest.id === page.template_id)?.manifest.name || page.template_id}
                      </Text>
                    ) : null}
                  </div>
                  {deleted ? null : generating ? (
                    <Tag className={cx('ui-design-page-row-status', 'is-generating')}>{page.status === 'stopping' || cancellation.stopping.includes(pageId) ? '正在停止' : '生成中'}</Tag>
                  ) : confirmed ? (
                    // 行状态和统计使用相同的当前生成事实，不能由旧 code 冒充成功。
                    <Tag className={cx('ui-design-page-row-status', 'is-confirmed')}>已生成</Tag>
                  ) : page.status === 'generation_failed' ? (
                    <Tag className={cx('ui-design-page-row-status', 'is-failed')} color="error">生成失败</Tag>
                  ) : page.status === 'cancelled' ? (
                    <Tag className={cx('ui-design-page-row-status', 'is-cancelled')} color="warning">已停止</Tag>
                  ) : (
                    // 本轮还没有设计稿：区分"从来没做过"和"上一轮做过、本轮待重做"。
                    // 后者若也显示「未生成」，会与旁边的「v1.0 已设计过」徽章自相矛盾。
                    <Tag
                      className={cx(
                        'ui-design-page-row-status',
                        page.code || iterationOrigins?.[pageId]?.designedIn ? 'is-regen' : 'is-empty'
                      )}
                    >
                      {page.code ? '待重新生成' : uiDesignPendingLabel(iterationOrigins?.[pageId])}
                    </Tag>
                  )}
                </div>
                {deleted ? null : (
                <div className={cx('ui-design-page-row-actions')}>
                  <Button
                    className={cx('ui-design-action-btn')}
                    disabled={!page.code || generating || (disabled && actingSet.has('adjust'))}
                    icon={<EyeOutlined />}
                    onClick={() => setActivePageId(pageId)}
                    title={generating ? '正在生成设计稿' : '在右侧查看设计稿'}
                  >
                    查看设计稿
                  </Button>
                  {!acting && generationSlotsFull ? (
                    <Tooltip title={`仅支持同时 ${MAX_CONCURRENT_UI_GENERATION} 个UI设计稿正在生成，请稍后...`}>
                      <Button
                        className={cx('ui-design-action-btn')}
                        disabled
                        icon={<LayoutOutlined />}
                      >
                        选模板
                      </Button>
                    </Tooltip>
                  ) : (
                    <Button
                      className={cx('ui-design-action-btn')}
                      disabled={disabled || savingScreenshotBinding || generating || templates.length === 0 || !isPageActionable(page)}
                      icon={<LayoutOutlined />}
                      onClick={() => setTemplatePickerFor(pageId)}
                      title={!isPageActionable(page) ? '旧页面（需求未变更），无需重新生成' : templates.length === 0 ? '暂无可用页面模板' : '选择模板定版式，由 AI 填入本页内容并重新生成（需等待）'}
                    >
                      选模板
                    </Button>
                  )}
                  {acting ? (
                    <Button
                      className={cx('ui-design-action-btn')}
                      danger
                      onClick={() => void cancelPageGeneration(pageId)}
                      loading={cancellation.stopping.includes(pageId)}
                      title="停止本页生成，并等待后台退出"
                    >
                      {cancellation.stopping.includes(pageId) || page.status === 'stopping' ? '正在停止' : '停止'}
                    </Button>
                  ) : !acting && generationSlotsFull ? (
                    <Tooltip title={`仅支持同时 ${MAX_CONCURRENT_UI_GENERATION} 个UI设计稿正在生成，请稍后...`}>
                      <Button
                        className={cx('ui-design-action-btn', 'ui-design-action-btn-regenerate')}
                        disabled
                        icon={<ReloadOutlined />}
                      >
                        {page.code ? '换一换' : '生成'}
                      </Button>
                    </Tooltip>
                  ) : (
                    <Button
                      className={cx('ui-design-action-btn', 'ui-design-action-btn-regenerate')}
                      disabled={disabled || savingScreenshotBinding || generating || !isPageActionable(page)}
                      icon={<ReloadOutlined />}
                      onClick={() => submitPageAction(pageId, 'regenerate')}
                      title={
                        !isPageActionable(page)
                          ? '旧页面（需求未变更），无需重新生成'
                          : generating
                            ? '本页正在调整中，请等本轮结束'
                            : page.code
                              ? '重新生成本页设计稿'
                              : '生成本页设计稿'
                      }
                    >
                      {page.code ? '换一换' : '生成'}
                    </Button>
                  )}
                </div>
                )}
              </div>
            )
          })}
        </div>
      )}

      {!artifactView ? <div className={cx('ui-design-confirm-footer')}>
        <div className={cx('ui-design-feedback-wrap')}>
          <UiDesignFeedback value={feedback} onChange={handleFeedbackChange}
            onSubmit={submitAdjustPages} canSubmit={canSubmitAdjust}
            onEscape={() => { if (!mentionOpen) return false; setMentionOpen(false); return true }}
            inputProps={{ autoSize: { minRows: 2, maxRows: 4 }, disabled, ref: feedbackRef,
              placeholder: '输入 / 可唤起页面列表，并描述要调整的内容。\n按Enter 发送，Shift+Enter 换行。' }}
            renderSubmit={(send) => (
          <Button
            className={cx('ui-design-send-btn')}
            disabled={!canSubmitAdjust}
            icon={<ArrowUpOutlined />}
            onClick={send}
            shape="circle"
            title={
              uiGenerationInProgress
                ? '设计稿生成中，请等待本轮完成后再提交调整'
                : mentionedPageIds.length > 0
                  ? `调整选中页面（${mentionedPageIds.length}）`
                  : '按描述调整'
            }
            type="primary"
          />
            )} />
          {mentionOpen && mentionCandidates.length > 0 ? (
            <div className={cx('ui-design-mention-popover')}>
              {mentionCandidates.map((p) => {
                // 旧页面（需求未变更）仍展示在列表里让用户看到全貌，但禁用不可选中。
                // 不用 disabled 属性（会让原生 title 失效），改用 aria-disabled + 点击拦截。
                const actionable = isPageActionable(p)
                return (
                  <button
                    aria-disabled={!actionable || undefined}
                    className={cx('ui-design-mention-item', !actionable && 'is-disabled')}
                    key={p.pageId}
                    onClick={() => actionable && insertMention(p)}
                    title={actionable ? undefined : '未变更页面只允许查看'}
                    type="button"
                  >
                    {p.name || p.pageId}
                  </button>
                )
              })}
            </div>
          ) : null}
        </div>

        <div className={cx('ui-design-confirm-footer-row')}>
          <Text className={cx('ui-design-confirm-hint')} type="secondary">
            {adjustingHint
              ? adjustingHint
              : uiGenerationInProgress
                ? '设计稿正在处理，请等待完成或停止后继续。'
                : '可按需生成设计稿，点击“下一步”进入技术规划。'}
          </Text>
          <div className={cx('ui-design-confirm-actions')}>
            <Button
              className={cx('ui-design-confirm-all-btn')}
              disabled={disabled || uiGenerationInProgress || savingScreenshotBinding}
              onClick={confirmAll}
              size="large"
              type="primary"
            >
              下一步
            </Button>
          </div>
        </div>
      </div> : null}

      <Modal
        bodyStyle={{ padding: 0 }}
        closable={false}
        footer={null}
        onCancel={() => setFullscreenPage(null)}
        open={Boolean(fullscreenPage)}
        title={<div className={cx('ui-design-fullscreen-title')}>
          <span>{fullscreenPage?.name || '设计稿预览'}</span>
          <Button
            className={cx('ui-design-fullscreen-toggle')}
            icon={<FullscreenExitOutlined />}
            onClick={() => setFullscreenPage(null)}
            size="small"
            title="缩小并返回当前页面"
          >
            缩小
          </Button>
        </div>}
        width="90vw"
        wrapClassName={cx('ui-design-fullscreen-modal')}
      >
        {fullscreenPage && fullscreenPage.code ? (
          <DesignRenderer
            code={fullscreenPage.code}
            fullscreen
            title={`设计稿-${fullscreenPage.name || fullscreenPage.pageId}`}
          />
        ) : null}
      </Modal>

      <UiDesignTemplatePicker
        open={Boolean(templatePickerFor)}
        deferGeneration={Boolean(artifactView)}
        templateId={templatePickerFor ? effectiveTemplateIds[templatePickerFor] ||
          pages.find((page) => page.pageId === templatePickerFor)?.template_id : undefined}
        onClose={() => setTemplatePickerFor(null)}
        onSelect={confirmTemplatePick}
      />
    </section>
  )
}
