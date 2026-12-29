import { requestDevelopmentTables, type DevelopmentTableContext } from '../../../../service/developmentTables'
import { answersFor, type QuestionRow } from './TableQuestions'
import { useState } from 'react'
import { requestTechnicalConfiguration, type SourceChoice, type TablePlan, type TableProposal, type TableRelation } from '../../../../service/technicalPlanningConfiguration'

/** 优先处理被引用表，循环关联从设计顺序开始，后生成的一端负责核对物理类型。 */
function orderedTables(plans: TablePlan[], links: TableRelation[]): string[] {
  const remaining = new Set(plans.filter(plan => !plan.sql).map(plan => plan.table))
  const ordered: string[] = []
  while (remaining.size) {
    const names = Array.from(remaining)
    const name = names.find(candidate => !links.some(link =>
      link.fromTable === candidate && link.toTable !== candidate && remaining.has(link.toTable))) || names[0]
    remaining.delete(name)
    ordered.push(name)
  }
  return ordered
}

/** 逐表生成 SQL，按原设计顺序回填，让已完成的关联列参与下一次生成。 */
export function useTableSql(context: Parameters<typeof requestTechnicalConfiguration>[0] | DevelopmentTableContext, target: string,
  source: SourceChoice, update: (proposal: TableProposal, plans: TablePlan[]) => void) {
  const [progress, setProgress] = useState('')
  const [issues, setIssues] = useState<Record<string, string>>({})

  /** 失败时只重试缺失项；主动修订时保留上一版供模型参考。 */
  async function generateSql(base: TableProposal, plans: TablePlan[], links: TableRelation[], feedback: string,
    mode: 'initial' | 'retry' | 'revise' = 'initial', rows: QuestionRow[] = []) {
    const questions: QuestionRow[] = []
    const revise = mode === 'revise'
    let next = revise ? plans.map(plan => ({ ...plan, sql: '' })) : plans
    const queue = orderedTables(next, links)
    const errors: Record<string, string> = {}
    setIssues({})
    update({ ...base, changes: next }, next)
    try {
      for (const [index, table] of queue.entries()) {
        setProgress(`正在生成 SQL（${index + 1}/${queue.length}） · ${table}`)
        try {
          const changes = next.map((plan, i) => plan.table === table ? plans[i] : plan)
          const action = {
            action: 'generateTableSql' as const, target, source, table, proposal: { ...base, changes },
            ...(!('technicalPlanHash' in context) && { tableAnswers: answersFor(rows, table) }),
            feedback: [feedback, mode === 'retry' && issues[table] && '上次待处理问题：' + issues[table]]
              .filter(Boolean).join('\n').slice(0, 4000)
          }
          const result = 'technicalPlanHash' in context
            ? await requestDevelopmentTables(context, action) : await requestTechnicalConfiguration(context, action)
          if (result.tableQuestions?.length) {
            if ('technicalPlanHash' in context) throw new Error(result.tableQuestions.map(row =>
              [row.question, row.reason, row.suggestion].filter(Boolean).join(' · ')).join('\n'))
            questions.push(...result.tableQuestions.map(row => ({ ...row, table, answer: '' })))
            continue
          }
          const sql = result.sql
          if (!sql) throw new Error('未收到 SQL。')
          next = next.map(plan => plan.table === table ? { ...plan, sql } : plan)
          update({ ...base, changes: next }, next)
        } catch (cause) {
          errors[table] = cause instanceof Error ? cause.message : '生成失败，请重试。'
          setIssues({ ...errors })
        }
      }
      return questions
    } finally { setProgress('') }
  }
  return { progress, issues, generateSql }
}
