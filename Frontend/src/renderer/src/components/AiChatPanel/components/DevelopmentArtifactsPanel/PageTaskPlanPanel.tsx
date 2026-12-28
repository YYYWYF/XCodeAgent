import { CodeOutlined, SendOutlined } from '@ant-design/icons'
import { Alert, Button, Input, Spin } from 'antd'
import { useEffect, useLayoutEffect, useRef, useState, type ReactElement } from 'react'
import { sendTaskPlanMessage, type PageDevelopmentRequest, type TaskPlanTurn } from '../../../../service/pageArtifacts'
import { useDevelopmentArtifactOverview } from '../../hooks/usePageArtifactOverview'
import MarkdownContent from '../../../MarkdownContent/MarkdownContent'
import { cx } from '../../../../utils'
import '../ChatComposer/ChatComposer.less'
import './PageTaskPlanPanel.less'

type PendingTurn = { text: string; version: string; stage: 'thinking' | 'revising' | 'reading' }

/** 当前产物的任务对话。确认和重新规划只在概览中提供，聊天只允许显式修订。 */
export default function PageTaskPlanPanel({
  workspaceRoot, pageId, apiContractId, label, refreshKey, disabledReason, onAction
}: {
  workspaceRoot: string
  pageId: string
  apiContractId?: string
  label: string
  refreshKey?: string
  disabledReason?: string
  onAction: (request: PageDevelopmentRequest, label: string) => Promise<boolean>
}): ReactElement {
  const target = apiContractId ? { apiContractId, endpointId: pageId } : { pageId }
  const { overview, loading, refreshing, error, reload } = useDevelopmentArtifactOverview(workspaceRoot, target, refreshKey)
  const [input, setInput] = useState('')
  const [turns, setTurns] = useState<TaskPlanTurn[]>([])
  const [pending, setPending] = useState<PendingTurn>()
  const [failure, setFailure] = useState('')
  const intent = useRef<AbortController>()
  const previousVersion = useRef<string>()
  const log = useRef<HTMLDivElement>(null)
  const flow = overview?.flow
  const confirmation = flow?.confirmation
  const identity = confirmation?.draftIdentity
  const version = JSON.stringify([identity?.planningRunId, identity?.draftDigest])
  const plan = confirmation?.taskPlan
  const tasks = plan?.reviewTasks || []
  const reviewing = flow?.status === 'awaiting_confirmation' && flow.action === 'confirm'
  const blocked = Boolean(disabledReason || error || refreshing || pending || !reviewing ||
    !identity?.planningRunId || !identity.draftDigest)
  const canEdit = !confirmation?.errors?.length && tasks.some((task) => task.status === 'pending')

  // 关闭、切换草稿或主流程开始执行后，迟到的意图不得触发修改。已提交的修订仍由工作流管理。
  useLayoutEffect(() => () => intent.current?.abort(), [version, disabledReason, reviewing])
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight
  }, [turns, pending, failure])

  // 本轮修订保留对话；重新规划或切换外部版本后，旧建议不能再用于新计划。
  useEffect(() => {
    if (refreshing || (pending && pending.stage !== 'reading')) return
    if (pending) {
      if (error || !reviewing || !identity || pending.version === version) {
        setFailure(error || '尚未读取到新的待确认计划，请重新读取并核对。')
        setInput(pending.text)
      } else {
        const revision = plan?.revision
        const assistant = revision
          ? `${revision.message} 已修改 ${revision.changed.length} 个任务，新增 ${revision.addedSteps.length} 个子任务，移除 ${revision.removedSteps.length} 个子任务。`
          : '已调整任务计划，请在主流程核对。'
        setTurns((items) => [...items, { user: pending.text, assistant }])
      }
      setPending(undefined)
    } else if (previousVersion.current && previousVersion.current !== version) {
      setTurns([])
      setInput('')
      setFailure('')
    }
    previousVersion.current = version
  }, [refreshing, pending, error, reviewing, identity, version, plan])

  /** 先只读判断本轮意图。工作流只接收当前目标、原草稿身份和已消解指代的修订指令。 */
  const send = async (): Promise<void> => {
    const text = input.trim()
    if (blocked || !identity || !text || intent.current) return
    const controller = new AbortController()
    intent.current = controller
    setPending({ text, version, stage: 'thinking' })
    setInput('')
    setFailure('')
    try {
      const decision = await sendTaskPlanMessage(workspaceRoot, {
        ...target, ...identity, message: text, history: turns
      }, controller.signal)
      if (controller.signal.aborted) return
      if (decision.intent !== 'revise') {
        setTurns((items) => [...items, { user: text, assistant: decision.message }])
        setPending(undefined)
        return
      }
      if (!canEdit) throw new Error('当前没有可调整的待执行任务，请在主流程核对任务计划。')
      intent.current = undefined
      setPending({ text, version, stage: 'revising' })
      const done = await onAction({
        ...target, ...identity, action: 'revise', revisionInstruction: decision.revisionInstruction
      }, label)
      if (!done) throw new Error('已停止调整，请核对当前计划。')
      reload()
      setPending({ text, version, stage: 'reading' })
    } catch (reason) {
      if (controller.signal.aborted) return
      setPending(undefined)
      setInput(text)
      setFailure(reason instanceof Error ? reason.message : '任务对话失败，请重试。')
      reload()
    } finally {
      if (controller.signal.aborted) {
        setPending(undefined)
        setInput(text)
      }
      intent.current = undefined
    }
  }

  return (
    <section className={cx('page-task-plan-panel')} aria-label={`${label}任务调整`}>
      <div className={cx('page-plan-dialog')} role="log" aria-live="polite" ref={log}>
        <strong className={cx('page-plan-agent')}><CodeOutlined />DevAgent</strong>
        {loading ? <Spin size="small" /> : flow?.status === 'needs_regeneration' ? (
          <Alert type="warning" showIcon message={`${apiContractId ? '接口' : '页面'}要求已更新，请在主流程重新规划。`} />
        ) : confirmation && reviewing ? (
          <>
            <div className={cx('ai-message-content')}>
              已生成 {tasks.length} 个开发任务。{canEdit ? '可以问我任务之间的依赖，也可以直接告诉我需要怎么改。' : '当前计划仅支持提问。'}
              {!turns.length && plan?.revision && <p>{plan.revision.message} 已修改 {plan.revision.changed.length} 个任务。</p>}
            </div>
            {turns.map((turn, index) => (
              <div key={index} className={cx('page-plan-turn')}>
                <div className={cx('ai-message', 'user')}><div className={cx('ai-message-content')}>{turn.user}</div></div>
                <div className={cx('ai-message-content')}><MarkdownContent content={turn.assistant} /></div>
              </div>
            ))}
            {pending && <div className={cx('ai-message', 'user')}><div className={cx('ai-message-content')}>{pending.text}</div></div>}
          </>
        ) : !error && <p>当前没有待确认任务。</p>}
        {pending && <div role="status"><Spin size="small" /> {pending.stage === 'thinking' ? '正在分析任务计划…' : '正在调整任务计划…'}</div>}
        {(error || failure) && <Alert type="error" showIcon message={error || failure}
          action={<Button size="small" onClick={() => { setFailure(''); reload() }}>重新读取</Button>} />}
        {!pending && disabledReason && <p>{disabledReason}</p>}
      </div>
      {confirmation && reviewing && (
        <div className={cx('ai-chat-composer')}>
          <div className={cx('ai-chat-composer-column')}>
            <div className={cx('ai-chat-composer-frame', blocked && 'input-disabled')}>
              <div className={cx('composer-inline-input')}>
                <Input.TextArea aria-label="任务对话" value={input} placeholder="询问任务计划，或直接描述修改要求…"
                  disabled={blocked} bordered={false} maxLength={3000} rows={3}
                  onChange={(event) => setInput(event.target.value)}
                  onPressEnter={(event) => {
                    if (event.shiftKey || event.nativeEvent.isComposing) return
                    event.preventDefault()
                    void send()
                  }} />
              </div>
              <div className={cx('ai-chat-composer-footer')}>
                <span className={cx('composer-send-actions')}>
                  <Button type="primary" shape="circle" className={cx('composer-send-button')} icon={<SendOutlined />}
                    aria-label="发送" disabled={blocked || !input.trim()} onClick={() => void send()} />
                </span>
              </div>
            </div>
          </div>
        </div>
      )}
    </section>
  )
}
