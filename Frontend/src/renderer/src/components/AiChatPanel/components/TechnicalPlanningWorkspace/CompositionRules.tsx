import { Button, Input } from 'antd'
import type { ReactElement } from 'react'

const headings = ['业务目标', '前置条件', '数据获取', '处理规则（执行顺序、条件与循环）', '特殊情况', '异常处理', '业务结果']
  .map(title => '【' + title + '】')

/** 允许直接写自然语言，空模板不能用于生成。 */
export function hasRules(value: string): boolean {
  return value.split(/\r?\n/).some(line => !!line.trim() && !headings.includes(line.trim()))
}

/** 规则仅在契约抽屉内编辑，插入模板不会覆盖已填写的正文。 */
export function CompositionRules({ value, disabled, onChange }: {
  value: string
  disabled: boolean
  onChange: (value: string) => void
}): ReactElement {
  return <div className="pi-compose">
    <div className="pc-heading">
      <label htmlFor="planning-compose-rules"><strong>业务编排逻辑</strong>（必填）</label>
      {!value.trim() && <Button size="small" type="link" disabled={disabled}
        onClick={() => onChange(headings.join('\n\n') + '\n')}>插入模板</Button>}
    </div>
    <Input.TextArea id="planning-compose-rules" spellCheck={false} aria-required value={value} disabled={disabled} maxLength={4000}
      autoSize={{ minRows: 5, maxRows: 13 }} showCount onChange={event => onChange(event.target.value)}
      placeholder="可直接填写规则，或使用下方 AI 生成。例如按商品编号查询详情，库存服务超时时仍返回详情，库存为 null。" />
  </div>
}
