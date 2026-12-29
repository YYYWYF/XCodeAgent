import { Button, Input } from 'antd'
import { useId, type ReactElement } from 'react'
import type { TableAnswer, TableQuestion } from '../../../../service/technicalPlanningConfiguration'

export type QuestionRow = TableQuestion & { table?: string; answer: string; resolved?: boolean }

/** 表设计答案适用于所有表，单表 SQL 的回答只发送给该表。 */
export function answersFor(rows: QuestionRow[], table?: string): TableAnswer[] {
  return rows.filter(row => !row.table || row.table === table)
    .map(row => ({ question: row.question, answer: row.answer.trim() }))
}

/** 多轮追问保留已提交的上下文，同表同题再次出现时允许修订原回答。 */
export function nextQuestions(previous: QuestionRow[], questions: QuestionRow[]): QuestionRow[] {
  const history = previous.map(row => ({ ...row, resolved: true }))
  for (const row of questions) {
    const index = history.findIndex(old => old.table === row.table && old.question === row.question)
    if (index < 0) history.push({ ...row, resolved: false })
    else history[index] = { ...row, answer: history[index].answer, resolved: false }
  }
  return history
}

/** 批量采用只填空白项，单题采用可主动恢复为建议。 */
export function adoptSuggestions(rows: QuestionRow[], selected?: QuestionRow): QuestionRow[] {
  return rows.map(row => !row.resolved && row.suggestion && (selected ? selected === row : !row.answer.trim())
    ? { ...row, answer: row.suggestion } : row)
}

/** 表结构和逐表 SQL 共用文本问答，展开后可查看提问依据。 */
export function TableQuestions({ rows, disabled, onChange }: {
  rows: QuestionRow[]; disabled: boolean; onChange: (rows: QuestionRow[]) => void
}): ReactElement {
  const prefix = useId()
  const active = rows.filter(row => !row.resolved)
  return <section className="pc-table-questions">
    <header className="pc-heading">
      <strong>需要补充建表信息</strong>
      <small>已回答 {active.filter(row => row.answer.trim()).length} / {active.length}</small>
      {active.some(row => row.suggestion) && <Button type="link" size="small"
        disabled={disabled || !active.some(row => row.suggestion && !row.answer.trim())}
        onClick={() => onChange(adoptSuggestions(rows))}>全部采用 AI 建议</Button>}
    </header>
    {active.map((row, index) => <div className="pc-feedback" key={index}>
      <label htmlFor={prefix + index}><strong>{index + 1}. {row.table && <code>{row.table} · </code>}{row.question}</strong></label>
      {row.reason && <details><summary>为什么需要确认？</summary>{row.reason}</details>}
      {row.suggestion && <div className="pc-suggestion">
        <span>AI 建议：{row.suggestion}</span>
        <Button type="link" size="small" disabled={disabled || row.answer === row.suggestion}
          onClick={() => onChange(adoptSuggestions(rows, row))}>采用</Button>
      </div>}
      <Input.TextArea id={prefix + index} value={row.answer} disabled={disabled} maxLength={2000}
        placeholder={row.suggestion ? '请输入回答，或采用 AI 建议后修改' : '请输入回答'}
        autoSize={{ minRows: 2, maxRows: 6 }}
        onChange={event => onChange(rows.map(item => item === row ? { ...item, answer: event.target.value } : item))} />
    </div>)}
  </section>
}
