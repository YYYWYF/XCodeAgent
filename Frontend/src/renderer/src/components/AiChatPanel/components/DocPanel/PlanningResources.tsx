import { Typography } from 'antd'
import type { ReactElement } from 'react'
import { asRecord, recordItems, stringItems, textValue, type JsonRecord } from './TechnicalPlanDocPanelData'

const kinds: Record<string, string> = { table: '数据库表', external: '外部 API', create: '新建表' }

/** 编排依赖已按实际资源去重，展示时排除编排本身。 */
export function referencedResources(review: JsonRecord): JsonRecord[] {
  return recordItems(review.resources).filter(resource => resource.kind !== 'compose')
}

/** 逆向展示接口与实际资源的关系，SQL 仅允许复制。 */
export default function PlanningResources({ review, section }: {
  review: JsonRecord; section: 'resources' | 'ddl'
}): ReactElement {
  const ddl = asRecord(review.ddl)
  const resources = referencedResources(review)
  return <section className="planning-inventory" role="tabpanel" id={'technical-plan-panel-' + section}>
    {section === 'ddl' ? (
      review.frontendOnly ? <>
        <strong>纯前端模式 · 外部 API</strong>
        <p>纯前端模式不生成后端数据库表，无需建表 DDL。</p>
      </> : <>
        <strong>{review.builtin ? '模拟数据库' : '自备数据库'} · MySQL</strong>
        <p>{Object.keys(ddl).length ? '仅供审阅，确认技术规划不会执行 SQL。' : '本次无需变更表结构。'}</p>
        {Object.entries(ddl).map(([table, sql]) => <article key={table}>
          <h3>{table}　<small>{stringItems(resources.find(r => r.ddlKey === table)?.apis).join('、')}</small></h3>
          <Typography.Paragraph copyable={{ text: textValue(sql) }}>复制 SQL</Typography.Paragraph>
          <pre>{textValue(sql)}</pre>
        </article>)}
      </>
    ) : <>
      {resources.map((r, i) => <details key={i} open>
        <summary>{[r.runiuRelatedKey ? '孺牛 API' : kinds[textValue(r.kind)], r.name, r.table, r.runiuRelatedKey ? '' : r.method,
          r.runiuRelatedKey ? '' : r.path].filter(Boolean).join(' · ')}</summary>
        <p>关联接口　{stringItems(r.apis).join('、')}</p>
        {recordItems(r.fields).map((field, n) => <div key={n} className="pi-row">
          <code>{[field.section, field.path || field.name].filter(Boolean).join(' · ')}</code>
          <span>{textValue(field.type)} {field.required ? '必填' : ''}</span><span>{textValue(field.description)}</span>
        </div>)}
      </details>)}
      {recordItems(review.runiuMappings).length > 0 && <section aria-label="孺牛字段映射">
        <h3>孺牛字段映射</h3>
        {recordItems(review.runiuMappings).map((row, index) => <div key={index} className="pi-row">
          <span>{textValue(row.api)} · {textValue(row.direction)}</span>
          <code>{textValue(row.applicationField)}</code>
          <code>{textValue(row.runiuField)}</code>
        </div>)}
      </section>}
      {!!review.usage && <p>孺牛审批　{textValue(review.usage)}</p>}
    </>}
  </section>
}
