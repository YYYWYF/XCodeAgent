import { Button, Input, Space, Typography } from 'antd'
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
    <Space>
      <label htmlFor="planning-compose-rules"><strong>编排规则（必填）</strong></label>
      <Button type="link" disabled={disabled || !!value.trim()}
        onClick={() => onChange(headings.join('\n\n') + '\n')}>插入模板</Button>
    </Space>
    <Input.TextArea id="planning-compose-rules" value={value} disabled={disabled} maxLength={4000}
      autoSize={{ minRows: 6, maxRows: 16 }} showCount onChange={event => onChange(event.target.value)}
      placeholder="例如，按商品编号查询详情。商品不存在时返回未找到。库存服务超时时仍返回商品详情，库存为 null。" />
    <Typography.Text type="secondary">可直接描述处理条件、返回结果和异常情况。模板各项按需填写。</Typography.Text>
  </div>
}
