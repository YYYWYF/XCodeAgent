import { useState, type ReactElement } from 'react'
import { Alert, Button, Input, Radio } from 'antd'
import type { ContractDecisions, ContractReview, PlanningContract } from '../../../../service/technicalPlanningConfiguration'
import type { InventoryBaseline, ReviseRequirements } from './InventoryChanges'
import { ContractSidePanel } from './ContractSidePanel'
import { ContractQuestionFields } from './ContractQuestionFields'
import { ContractConflict } from './ContractConflict'

type Props = {
  review: ContractReview
  frontendOnly: boolean
  locked: boolean
  pending: boolean
  onSave: (value: ContractDecisions) => void
  onGenerate: (value?: ContractDecisions) => void
}

type ConversationProps = Omit<Props, 'review'> & {
  embedded?: boolean
  autoOpen?: boolean
  onCancel: () => void
  pages: string[]
  inventory: InventoryBaseline
  onConfigure: () => void
  onCancelRevision?: () => void
  onReviseRequirements?: ReviseRequirements
  flushAnswers: () => Promise<void>
  name: string
  review?: ContractReview
  question: string
  feedback: string
  onFeedback: (text: string) => void
  error: string
}

/** 问题按轮次挂载在最右侧，收起后保留已填写的答案，只有用户提交时才继续生成。 */
export function ContractConversation({ embedded, autoOpen, onCancel, name, review, question, feedback, onFeedback,
  locked, pending, error, onGenerate, pages, inventory, onConfigure, onCancelRevision, onReviseRequirements, flushAnswers, ...props }: ConversationProps): ReactElement {
  const conflict = review?.problems.conflict
  // 对话按问题轮次挂载，只在首次展示时自动展开，暂存回答不会打断用户的收起操作。
  const [open, setOpen] = useState(!!autoOpen || !!conflict)
  const [reopen, setReopen] = useState<object>({})
  const questions = review && conflict
    ? <ContractConflict inventory={inventory} name={name} pages={pages} review={review} locked={locked} pending={pending}
        onSave={props.onSave} onGenerate={onGenerate} onReviseRequirements={onReviseRequirements}
        flushAnswers={flushAnswers} onCancelRevision={onCancelRevision}
        onConfigure={() => { setOpen(false); onConfigure() }} />
    : review
    ? <ContractQuestions {...props} review={review} locked={locked} pending={pending} onGenerate={onGenerate} />
    : <section className="pc-questions">
      <header><strong>需要补充信息</strong></header>
      <section><p style={{ whiteSpace: 'pre-wrap' }}>{question}</p>
        <Input.TextArea aria-label="契约澄清回答" value={feedback} disabled={locked}
          placeholder="补充接口请求或返回字段的要求" autoSize={{ minRows: 3, maxRows: 8 }}
          maxLength={4000} onChange={event => onFeedback(event.target.value)} />
        <Button type="primary" disabled={locked || !feedback.trim()} loading={pending}
          onClick={() => onGenerate()}>提交回答并重新生成</Button>
      </section>
    </section>
  if (embedded) return questions
  return <>
    <Button type="link" onClick={() => { setOpen(true); setReopen({}) }}>
      {conflict ? '处理契约冲突' : '查看契约问题并继续对话'}
    </Button>
    {open && <ContractSidePanel title={conflict ? '修改：API 契约' : '契约澄清 · ' + name}
      request={reopen} disabled={locked || pending} onCancel={onCancel} error={error}>
      {questions}
    </ContractSidePanel>}
  </>
}

/** 匹配来源时可能尚无可选资源，允许直接回答问题后重新匹配。 */
export function SourceQuestion({ question, locked, pending, error, initialAnswer, onDraft, onAnswer }: {
  question: string
  locked: boolean
  pending: boolean
  error?: string
  initialAnswer: string
  onDraft: (answer: string) => void
  onAnswer: (feedback: string) => void
}): ReactElement {
  const [answer, setAnswer] = useState(initialAnswer)
  return <section className="planning-contract-drawer pc-source-question" aria-label="来源澄清">
    <section className="pc-questions">
      <header><strong>请补充数据来源</strong></header>
      <section>
        <p style={{ whiteSpace: 'pre-wrap' }}>{question}</p>
        <Input.TextArea aria-label="来源澄清回答" value={answer} disabled={locked}
          placeholder="说明可用的表、字段或接口，以及它们之间的关系"
          autoSize={{ minRows: 3, maxRows: 8 }} maxLength={4000} onChange={event => {
            setAnswer(event.target.value)
            onDraft(event.target.value)
          }} />
        {error && <Alert type="error" showIcon message={error} />}
        <Button type="primary" disabled={locked || !answer.trim()} loading={pending}
          onClick={() => onAnswer(answer.trim())}>提交回答并重新匹配</Button>
      </section>
    </section>
  </section>
}

/** 只统计已编译字段中的推断标记，普通接口说明不计入字段数。 */
export function inferredFields(contract?: PlanningContract): string[] {
  if (!contract) return []
  const fields: string[] = []
  const schemas = contract.group.schemas as Record<string, { properties?: Record<string, { description?: string }> }>
  for (const [owner, schema] of Object.entries(schemas || {})) {
    for (const [name, field] of Object.entries(schema.properties || {})) {
      if (field.description?.includes('【推断生成】')) fields.push(owner + '.' + name)
    }
  }
  const params = contract.group.endpoints[0]?.parameters as Array<{ in: string; name: string; schema?: { description?: string } }>
  for (const param of params || []) {
    if (param.schema?.description?.includes('【推断生成】')) fields.push(param.in + '.' + param.name)
  }
  return fields
}

/** 当前接口一次处理全部缺口和疑问，只有用户点击继续才调用契约模型。 */
export function ContractQuestions({ review, frontendOnly, locked, pending, onSave, onGenerate }: Props): ReactElement {
  const { gaps, questions } = review.problems
  const [value, setValue] = useState<ContractDecisions>(() => ({
    ...review.decisions,
    answers: questions.map((_, index) => review.decisions.answers[index] || [])
  }))
  const canInfer = !frontendOnly && gaps.every(gap => gap.fields.length > 0)
  const answered = value.answers.filter(row => row.some(answer => answer.trim())).length
  const complete = answered === questions.length && (!gaps.length ||
    (value.mode === 'infer' && canInfer) || (value.mode === 'adjust' && !!value.note.trim()))

  /** 单选和多选立即保存，文本在离开输入框时保存。 */
  function update(change: Partial<ContractDecisions>, save = true): void {
    const next = { ...value, ...change }
    setValue(next)
    if (save) onSave(next)
  }

  return <section className="pc-questions" aria-label="生成前核对">
    <header className="pc-heading"><strong>{gaps.length ? '生成前核对' : '待澄清'}</strong>
      <span>{!!gaps.length && `${gaps.length} 项数据缺口　`}{!!questions.length && `已回答 ${answered} / ${questions.length}`}</span>
    </header>
    {!!gaps.length && <section>
      <strong>需核对的数据缺口</strong>
      {gaps.map((gap, index) => <div className="pc-gap" key={index}>
        <b>{gap.requirement}</b><span>{gap.reason}</span><small>{gap.suggestion}</small>
        {canInfer && <small>可推断字段　{gap.fields.join('、')}</small>}
      </div>)}
      <Radio.Group disabled={locked} value={value.mode} onChange={event => update({ mode: event.target.value })}>
        <Radio value="supplement">补充数据源</Radio>
        {canInfer && <Radio value="infer">根据需求推断生成</Radio>}
        <Radio value="adjust">调整接口需求</Radio>
      </Radio.Group>
      {!canInfer && <small>{frontendOnly ? '纯前端工程需沿用外部 API 的真实字段。' : '缺少操作能力，需补充来源或调整需求。'}</small>}
      {value.mode === 'infer' && <Alert type="warning" showIcon message="仅推断上方缺失的业务字段。开发阶段需落实数据来源或实现逻辑。" />}
      {value.mode === 'supplement' && <small>请返回接口配置，重新配置来源或补充资源后再分析。</small>}
    </section>}
    <ContractQuestionFields questions={questions} answers={value.answers} disabled={locked}
      onChange={(answers, save) => update({ answers }, save)} />
    <section>
      <Input.TextArea aria-label="本次处理意见" autoSize={{ minRows: 2, maxRows: 5 }} maxLength={2000}
        placeholder={value.mode === 'adjust' ? '请说明需要调整的接口需求（必填）' : '补充意见（选填）'}
        disabled={locked} value={value.note} onChange={event => update({ note: event.target.value }, false)}
        onBlur={() => onSave(value)} />
      <div className="pc-actions">
        <Button disabled={locked} onClick={() => onGenerate()}>重新核对来源</Button>
        <Button type="primary" disabled={locked || !complete} loading={pending}
          onClick={() => onGenerate({ ...value, answers: value.answers.map(row => row.filter(text => text.trim())) })}>提交回答并生成契约</Button>
      </div>
    </section>
  </section>
}
