import { useState, type ReactElement } from 'react'
import { Alert, Button, Input, Radio } from 'antd'
import { ExclamationCircleOutlined, MessageOutlined } from '@ant-design/icons'
import type { ContractDecisions, ContractReview } from '../../../../service/technicalPlanningConfiguration'
import { ContractQuestionFields } from './ContractQuestionFields'
import { InventoryChanges, type InventoryBaseline, type ReviseRequirements } from './InventoryChanges'
import './ContractConflict.less'

type Props = {
  inventory: InventoryBaseline
  name: string
  pages: string[]
  review: ContractReview
  locked: boolean
  pending: boolean
  onSave: (value: ContractDecisions) => void
  onGenerate: (value: ContractDecisions) => void
  onConfigure: () => void
  onCancelRevision?: () => void
  onReviseRequirements?: ReviseRequirements
  flushAnswers: () => Promise<void>
}

/** 冲突取舍只触发选中的动作，修改正式需求仍交给需求阶段审阅。 */
export function ContractConflict({ inventory, name, pages, review, locked, pending, onSave, onGenerate, onConfigure,
  onCancelRevision, onReviseRequirements, flushAnswers }: Props): ReactElement {
  const conflict = review.problems.conflict!
  const revision = conflict.kind === 'revision_source'
  const source = conflict.kind !== 'request'
  // 保留原契约与继续换源是两个独立操作，首次生成没有可撤回的版本。
  const needsSourceChange = source && !onCancelRevision
  const keepLabel = onCancelRevision ? '确认撤回本次修改' : needsSourceChange ? '前往调整数据源' : '确认并继续'
  const { questions } = review.problems
  const [choice, setChoice] = useState<ContractDecisions>(() => ({
    ...review.decisions,
    answers: questions.map((_, i) => review.decisions.answers[i] ?? [])
  }))
  const [sending, setSending] = useState(false)
  const [error, setError] = useState('')
  const disabled = locked || pending || sending
  const note = choice.note.trim()
  // 只有沿用当前上下文继续生成才需要回答，换源或修订需求后按新依据重新核对。
  const answering = choice.mode === 'explain' || (choice.mode === 'keep' && !source && !onCancelRevision)
  const answers = choice.answers.map(row => row.filter(text => text.trim()))
  const valid = (choice.mode === 'keep' || (revision && choice.mode === 'supplement') ||
    (choice.mode === 'revise' && !!onReviseRequirements) ||
    (choice.mode === 'explain' && !!note)) && (!answering || answers.every(row => row.length > 0))

  /** 选择即时保存，文本在失焦或提交时保存。 */
  function update(change: Partial<ContractDecisions>, save = true): void {
    const next = { ...choice, ...(change.mode && change.mode !== choice.mode ? { note: '' } : {}), ...change }
    setChoice(next)
    if (save) onSave(next)
  }

  /** 先暂存选择，进入配置时不触发生成，继续修改才重新核对当前来源。 */
  async function proceed(configureOnly = false): Promise<void> {
    if (disabled || !valid) return
    setSending(true)
    setError('')
    try {
      await flushAnswers()
      if (configureOnly) {
        onConfigure()
      } else if (choice.mode === 'revise') {
        await onReviseRequirements?.([
          '请修订需求文档及关联产品规划，生成修改草稿并列出受影响的页面和接口，交由我确认。',
          '接口：' + name, '关联页面：' + pages.join('、'),
          revision ? '拟纳入需求的契约变更：' + conflict.change : '原需求：' + conflict.requirement,
          '冲突依据：' + conflict.evidence,
          '本次选择的变更：' + conflict.proposal,
          '同步核对关联页面、触发动作和展示信息，保留其他页面依赖的能力。后续技术规划按确认结果调整接口清单。',
          note && '补充意见：' + note
        ].filter(Boolean).join('\n'), { items: inventory.items, pages: inventory.pages, proposed: conflict.impacts })
      } else if (choice.mode === 'explain') {
        onGenerate({ ...choice, note, answers })
      } else if (choice.mode === 'supplement') {
        onGenerate({ mode: 'supplement', note: '', answers: [] })
      } else if (needsSourceChange) {
        onConfigure()
      } else if (onCancelRevision) {
        onCancelRevision()
      } else {
        onGenerate({ mode: 'explain', answers, note: '撤回本次修改意见，请按原需求重新核对。' })
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '提交失败，请重试。')
    } finally {
      setSending(false)
    }
  }

  return <section className="pc-conflict" aria-label="契约冲突决策">
    <header><MessageOutlined /><div><strong>{name}</strong><small>{pages.join('、')}</small></div></header>
    {review.feedback && <div className="pc-conflict-feedback">{review.feedback}</div>}
    <div className="pc-conflict-agent"><span>AI</span>规划 Agent</div>
    <section className="pc-conflict-card">
      <small><ExclamationCircleOutlined /> {revision ? '当前数据源无法支持本次修改' : source ? '数据源与需求冲突' : '修改意见与需求冲突'}</small>
      <h3>{conflict.question}</h3>
      <p>{revision ? '原契约仍满足已确认需求。请选择如何处理本次修改。'
        : source ? '当前数据来源无法满足已确认需求，请选择以哪一方为准。' : '本次修改与已确认需求不一致，请选择如何处理。'}</p>
      <dl>
        <dt>{revision ? '本次修改' : '需求文档'} · {pages.join('、')}</dt>
        <dd>{revision ? conflict.change : conflict.requirement}</dd>
        <dt>{source ? '当前数据来源' : '本次修改意见'}</dt><dd>{conflict.evidence}</dd>
      </dl>
      <Radio.Group value={choice.mode} disabled={disabled} onChange={event => update({ mode: event.target.value })}>
        {revision ? <>
          {onCancelRevision && <Radio value="keep">放弃本次修改，保留原契约</Radio>}
          <Radio value="supplement">更换或补充数据源，继续修改契约</Radio>
          <Radio value="revise">将本次修改纳入需求文档</Radio>
        </> : <>
          <Radio value="keep">{needsSourceChange ? '以需求文档为准，更换或补充数据源' : '以需求文档为准，撤回本次修改'}</Radio>
          <Radio value="revise">{source ? '以当前数据源为准，修改需求文档' : '采用本次修改，同步修改需求文档'}</Radio>
        </>}
        <Radio value="explain">{source ? '补充来源说明，重新核对' : '重新描述修改意见'}</Radio>
      </Radio.Group>
      {revision && choice.mode === 'supplement' &&
        <p>可先调整数据源。若已在原表补充字段，直接继续修改即可重新核对。</p>}
      {choice.mode === 'revise' && <>
        <dl><dt>建议修改为</dt><dd>{conflict.proposal}</dd></dl>
        <InventoryChanges baseline={inventory} changes={conflict.impacts} proposed />
        {revision && <p>仅当页面需要正式支持这项功能时选择此项。修订需求不会自动补充数据来源。</p>}
        <p>将返回需求设计阶段。确认需求文档和产品规划后，再按新需求核对接口。</p>
        {!onReviseRequirements && <Alert type="warning" message="当前无法发起需求修订，请等待工作流就绪。" />}
      </>}
      {(choice.mode === 'explain' || choice.mode === 'revise') && <Input.TextArea
        aria-label="冲突处理意见" placeholder={choice.mode === 'revise' ? '补充需求调整意见（选填）' : '请说明如何处理当前冲突'}
        value={choice.note} disabled={disabled} maxLength={2000} autoSize={{ minRows: 3, maxRows: 8 }}
        onChange={event => update({ note: event.target.value }, false)} onBlur={() => onSave(choice)} />}
    </section>
    {!!questions.length && <section className="pc-questions pc-clarifications" aria-label="待澄清">
      <header>
        <strong>待澄清（{questions.length}）</strong>
        <small>{answering ? '请逐项回答，和冲突处理意见一起提交。' : '以下规则尚未明确，无需为此更换数据源或修改需求。'}</small>
      </header>
      <ContractQuestionFields questions={questions} answers={choice.answers} disabled={disabled}
        onChange={answering ? (answers, save) => update({ answers }, save) : undefined} />
    </section>}
    {error && <Alert type="error" message={error} />}
    <footer>
      {revision && choice.mode === 'supplement' &&
        <Button disabled={disabled} onClick={() => void proceed(true)}>去调整数据源</Button>}
      <Button type="primary" disabled={disabled || !valid} loading={sending || pending} onClick={() => void proceed()}>
        {choice.mode === 'revise' ? '发起需求修订' : choice.mode === 'supplement' ? '调整后继续修改'
          : choice.mode === 'keep' ? keepLabel : '确认并继续'}
      </Button>
    </footer>
  </section>
}
