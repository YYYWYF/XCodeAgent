import { useState, type ReactElement } from 'react'
import { Alert, Button, Input, Radio } from 'antd'
import { ContractRevisionPanel, revisionContent, type RevisionEditor } from './ContractRevisionDrawer'
import './ContractConflict.less'
import type { PlanningBatch, PlanningInputs } from '../../../../service/technicalPlanningConfiguration'
import { entryFor } from './planningBatch'
import type { ReviseRequirements } from './InventoryChanges'

export type SavedRevision = { name: string; summary: string }

/** 只有已保存的修改带来新业务能力时才询问同步，避免把技术差异写成业务需求。 */
export function savedRevisions(inputs: PlanningInputs, batch: PlanningBatch, targets: string[]): SavedRevision[] {
  const changes: SavedRevision[] = []
  for (const name of new Set(targets)) {
    const before = inputs.contracts?.[name]
    const entry = entryFor(batch, name)
    const addition = entry?.requirementAddition?.trim()
    if (!before || !addition || entry?.status !== 'ready' || !entry.contract ||
      before.markdown === entry.contract.markdown) continue
    const pages = inputs.pages.filter(page => inputs.items.some(item => item.name === name && item.pageId === page.pageId))
    const title = [name, pages.map(page => page.name).join('、')].filter(Boolean).join(' · ')
    changes.push({ name, summary: [title, addition].join('\n') })
  }
  return changes
}

/** 契约已保存，只有用户选择同步才进入正式需求修订，草稿仍需独立确认。 */
export function ContractRequirementPrompt({ split, changes, inputs, onRevise, onClose, editor, pending, disabled, failure, onChange }: {
  split: boolean
  editor?: RevisionEditor
  pending: boolean
  disabled: boolean
  failure?: string
  onChange: (value: string) => void
  changes: SavedRevision[]
  inputs: PlanningInputs
  onRevise?: ReviseRequirements
  onClose: () => void
}): ReactElement {
  const [edited, setEdited] = useState<string>()
  const text = edited ?? changes.map(change => change.summary).join('\n\n').trim()
  const [choice, setChoice] = useState<'keep' | 'revise'>()
  const [sending, setSending] = useState(false)
  const [error, setError] = useState('')

  /** 提交用户审阅过的变更范围，失败时保留编辑内容。 */
  async function revise(): Promise<void> {
    if (!onRevise || sending || !text.trim()) return
    setSending(true)
    setError('')
    try {
      await onRevise([
        '请根据以下已保存的 API 契约变更，修订需求文档及产品规划，生成草稿交由我确认。',
        '用业务语言说明受影响的页面、操作和验收条件，保留其他页面依赖的能力，不将技术字段直接写入需求。',
        text.trim()
      ].join('\n'), { items: inputs.items, pages: inputs.pages })
      onClose()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '发起需求修订失败，请重试。')
    } finally {
      setSending(false)
    }
  }

  // 编辑器随草稿切换重新挂载，外层对话始终保留，保存成功后仅替换正文和输入区。
  const editing = editor && !changes.length
    ? revisionContent({ ...editor, onChange, pending, disabled, error: failure ?? '', onClose }) : undefined
  return <ContractRevisionPanel split={split} pending={sending || pending} onClose={onClose} composer={editing?.composer ?? <></>}>
    {editing?.content ?? <section className="pc-conflict" aria-label="需求变更确认">
      <header><strong>{changes.map(change => change.name).join('、')}</strong></header>
      {editor?.feedback.trim() && <div className="pc-conflict-feedback">{editor.feedback}</div>}
      <div className="pc-conflict-agent"><span>AI</span>规划 Agent</div>
      <p role="status"><strong>API 契约已修改完成，已保存。</strong></p>
      <section className="pc-conflict-card">
        <h3>是否将本次修改纳入需求文档？</h3>
        <Radio.Group value={choice} disabled={sending} onChange={event => {
          setError('')
          setChoice(event.target.value)
        }}>
          <Radio value="keep">仅保留契约修改，不变更需求</Radio>
          <Radio value="revise">同步修订需求文档和产品规划</Radio>
        </Radio.Group>
        {choice === 'revise' && <>
          <p>可编辑下方变更说明。修订草稿经你确认后生效。</p>
          <Input.TextArea aria-label="需要同步的业务变化" value={text} disabled={sending}
            autoSize={{ minRows: 3, maxRows: 8 }} onChange={event => setEdited(event.target.value)} />
          {!onRevise && !sending && <Alert type="info" message="当前工作流尚未就绪，暂时无法发起需求修订。" />}
        </>}
      </section>
      {error && <Alert type="error" message={error} />}
      <footer><Button type="primary" loading={sending} disabled={!choice || (choice === 'revise' && (!onRevise || !text.trim()))}
        onClick={choice === 'revise' ? revise : onClose}>{choice === 'revise' ? '发起需求修订' : '确认'}</Button></footer>
    </section>}
  </ContractRevisionPanel>
}
