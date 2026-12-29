import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  adoptSuggestions, answersFor, nextQuestions, TableQuestions, type QuestionRow
} from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/TableQuestions'

// 验证批量采用保留手写答案、空建议不渲染操作，单题采用后仍可编辑。
test('建表建议只填空白回答', () => {
  const rows: QuestionRow[] = [
    { question: '状态？', reason: '确定默认值', suggestion: '待上架', answer: '已上架' },
    { question: '分类？', reason: '', suggestion: '独立建表', answer: '  ' },
    { question: '谁维护？', reason: '', suggestion: '', answer: '' }
  ]
  const filled = adoptSuggestions(rows)
  assert.deepEqual(filled.map(row => row.answer), ['已上架', '独立建表', ''])
  assert.equal(adoptSuggestions(rows, rows[0])[0].answer, '待上架')
  const html = renderToStaticMarkup(createElement(TableQuestions, { rows: filled, disabled: false, onChange: () => {} }))
  assert.match(html, /已回答 2 \/ 3/)
  assert.equal(html.match(/<textarea/g)?.length, 3)
  assert.equal(html.match(/AI 建议：/g)?.length, 2)
  assert.match(html, /确定默认值/)
})

// 同名问题按物理表隔离，重试携带设计阶段的业务回答。
test('SQL 追问只提交当前表和设计回答', () => {
  const base = { question: '编码长度？', reason: '', suggestion: '', answer: '32' }
  const rows = nextQuestions([{ ...base, question: '状态？', answer: '待上架' }], [
    { ...base, table: 'product' }, { ...base, table: 'category', answer: '64' }
  ])
  const again = nextQuestions(rows, [{ ...base, table: 'category', answer: '' }])
  assert.equal(again.filter(row => !row.resolved).length, 1)
  assert.deepEqual(answersFor(again, 'category'), [
    { question: '状态？', answer: '待上架' }, { question: '编码长度？', answer: '64' }
  ])
  assert.equal(answersFor(again).length, 1)
})
