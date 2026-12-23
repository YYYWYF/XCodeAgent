import { useState, type ReactElement } from 'react'
import { Alert, Button, Checkbox, Input, Radio } from 'antd'
import type { ContractDecisions, ContractReview, PlanningContract } from '../../../../service/technicalPlanningConfiguration'

type Props = {
  review: ContractReview
  frontendOnly: boolean
  locked: boolean
  pending: boolean
  onSave: (value: ContractDecisions) => void
  onGenerate: (value?: ContractDecisions) => void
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
  // 自定义输入可能以某个选项开头，输入期间保持独立，避免命中选项后文本被清空。
  const [customText, setCustomText] = useState(() => questions.map((q, i) =>
    value.answers[i].find(text => !q.options.includes(text)) ?? ''))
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

  /** 空白回答保留为空数组，避免将空白业务意见计入完成数。 */
  function answer(index: number, values: string[], save = true): void {
    update({ answers: value.answers.map((old, i) => i === index ? values : old) }, save)
  }

  return <section className="pc-questions" aria-label="生成前核对">
    <header className="pc-heading"><strong>生成前核对</strong>
      <span>{!!gaps.length && `${gaps.length} 项数据缺口　`}{!!questions.length && `已回答 ${answered} / ${questions.length}`}</span>
    </header>
    {!!gaps.length && <section>
      <strong>当前来源无法满足全部需求</strong>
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
      {value.mode === 'supplement' && <small>请在上方调整来源，或在资源管理中补充后重新分析。</small>}
    </section>}
    {questions.map((q, i) => {
      const selected = value.answers[i]
      const custom = customText[i]
      const choices = selected.filter(text => q.options.includes(text) && text !== custom)
      return <section key={i}>
        <strong>{q.question}</strong><small>{q.evidence}</small>
        {!!q.options.length && (q.multiple
          ? <Checkbox.Group disabled={locked} options={q.options} value={choices}
              onChange={next => answer(i, [...next.map(String), ...(custom ? [custom] : [])])} />
          : <Radio.Group disabled={locked} value={choices[0]} onChange={event => {
              setCustomText(texts => texts.map((text, index) => index === i ? '' : text))
              answer(i, [event.target.value])
            }}>
              {q.options.map(option => <Radio value={option} key={option}>{option}</Radio>)}
            </Radio.Group>)}
        <Input aria-label={q.question} maxLength={500} disabled={locked}
          placeholder={q.options.length ? '也可以填写自己的答案' : '填写答案'} value={custom}
          onChange={event => {
            const next = event.target.value
            setCustomText(texts => texts.map((text, index) => index === i ? next : text))
            answer(i, [...new Set([...(q.multiple ? choices : []), ...(next ? [next] : [])])], false)
          }}
          onBlur={() => onSave(value)} />
      </section>
    })}
    <section>
      <Input.TextArea aria-label="本次处理意见" autoSize={{ minRows: 2, maxRows: 5 }} maxLength={2000}
        placeholder={value.mode === 'adjust' ? '请说明需要调整的接口需求（必填）' : '补充意见（选填）'}
        disabled={locked} value={value.note} onChange={event => update({ note: event.target.value }, false)}
        onBlur={() => onSave(value)} />
      <div className="pc-actions">
        <Button disabled={locked} onClick={() => onGenerate()}>重新核对来源</Button>
        <Button type="primary" disabled={locked || !complete} loading={pending}
          onClick={() => onGenerate({ ...value, answers: value.answers.map(row => row.filter(text => text.trim())) })}>确认并生成契约</Button>
      </div>
    </section>
  </section>
}
