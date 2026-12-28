import { useState, type ReactElement } from 'react'
import { Checkbox, Input, Radio } from 'antd'
import type { ContractReview } from '../../../../service/technicalPlanningConfiguration'

type Props = {
  questions: ContractReview['problems']['questions']
  answers: string[][]
  disabled: boolean
  onChange?: (answers: string[][], save?: boolean) => void
}

/** 普通澄清和冲突中的独立疑问使用相同的答题控件，无需作答时仅展示问题和依据。 */
export function ContractQuestionFields({ questions, answers, disabled, onChange }: Props): ReactElement {
  // 自定义输入可能以某个选项开头，输入期间保持独立，避免命中选项后文本被清空。
  const [customText, setCustomText] = useState(() => questions.map((q, i) =>
    (answers[i] ?? []).find(text => !q.options.includes(text)) ?? ''))

  /** 只替换当前题的回答，保留其他问题的顺序。 */
  function answer(index: number, values: string[], save = true): void {
    onChange?.(answers.map((old, i) => i === index ? values : old), save)
  }

  return <>
    {questions.map((q, i) => {
      if (!onChange) return <section key={i}><strong>{q.question}</strong><small>{q.evidence}</small></section>
      const selected = answers[i] ?? []
      const custom = customText[i]
      const choices = selected.filter(text => q.options.includes(text) && text !== custom)
      return <section key={i}>
        <strong>{q.question}</strong><small>{q.evidence}</small>
        {!!q.options.length && (q.multiple
          ? <Checkbox.Group disabled={disabled} options={q.options} value={choices}
              onChange={next => answer(i, [...next.map(String), ...(custom ? [custom] : [])])} />
          : <Radio.Group disabled={disabled} value={choices[0]} onChange={event => {
              setCustomText(texts => texts.map((text, index) => index === i ? '' : text))
              answer(i, [event.target.value])
            }}>
              {q.options.map(option => <Radio value={option} key={option}>{option}</Radio>)}
            </Radio.Group>)}
        <Input aria-label={q.question} maxLength={500} disabled={disabled}
          placeholder={q.options.length ? '也可以填写自己的答案' : '填写答案'} value={custom}
          onChange={event => {
            const next = event.target.value
            setCustomText(texts => texts.map((text, index) => index === i ? next : text))
            answer(i, [...new Set([...(q.multiple ? choices : []), ...(next ? [next] : [])])], false)
          }}
          onBlur={() => onChange(answers)} />
      </section>
    })}
  </>
}
