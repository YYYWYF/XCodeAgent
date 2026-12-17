import {
  ApiOutlined,
  ArrowRightOutlined,
  FileTextOutlined,
  SearchOutlined
} from '@ant-design/icons'
import { Button, Empty, Input, Select, Typography } from 'antd'
import { useState, type ReactElement } from 'react'
import { cx } from '../../../../utils'
import { developmentDisplayStatus, developmentStatusText } from '../../../../developmentArtifacts'
import { quickTaskBlocked, type QuickTaskItem } from '../QuickTaskGuide/quickTasks'
import {
  filterDevelopmentTargets,
  type TargetKindFilter,
  type TargetStatusFilter
} from './pickerTasks'

const { Text } = Typography
const statuses = [
  ['all', '全部'],
  ['pending', '未开发'],
  ['in_progress', '开发中'],
  ['changed', '有变更'],
  ['unavailable', '待检查'],
  ['completed', '已完成']
] as const

type Props = {
  tasks: QuickTaskItem[]
  blocked: boolean
  frontendOnly?: boolean
  startingId: string
  onStart: (task: QuickTaskItem) => Promise<void>
}

/** 展示完整开发目录，筛选仅改变列表，不改变上方推荐和正式开发状态。 */
export default function DevelopmentTargetPicker({
  tasks,
  blocked,
  frontendOnly,
  startingId,
  onStart
}: Props): ReactElement {
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState<TargetStatusFilter>('all')
  const [kind, setKind] = useState<TargetKindFilter>('all')
  const targets = tasks.filter((task) => task.kind !== 'entity' && (!frontendOnly || task.kind === 'page'))
  const effectiveKind: TargetKindFilter = frontendOnly ? 'page' : kind
  const completed = targets.filter(
    (task) => developmentDisplayStatus(task.progress) === 'completed'
  ).length
  const filtered = filterDevelopmentTargets(targets, status, effectiveKind, search)
  const visibleKinds = frontendOnly ? (['page'] as const) : (['page', 'endpoint'] as const)
  return (
    <div className={cx('next-development-guide-picker')}>
      <div className={cx('next-development-guide-picker-toolbar')}>
        <div className={cx('next-development-guide-picker-title')}>
          <Text strong>{frontendOnly ? '全部页面' : '全部页面与 API'}</Text>
          <Text type="secondary">
            共 {targets.length} 项 · 已完成 {completed} 项
          </Text>
        </div>
        <Input
          allowClear
          prefix={<SearchOutlined aria-hidden="true" />}
          aria-label="搜索开发目标"
          placeholder="搜索名称或路径"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
      </div>
      <div className={cx('next-development-guide-picker-filters')}>
        <div role="group" aria-label="按开发状态筛选">
          {statuses.map(([value, label]) => (
            <Button
              key={value}
              type="text"
              aria-pressed={status === value}
              onClick={() => setStatus(value)}
            >
              {label}{' '}
              <span>
                {value === 'all'
                  ? targets.length
                  : targets.filter((task) => task.progress && developmentDisplayStatus(task.progress) === value)
                      .length}
              </span>
            </Button>
          ))}
        </div>
        {!frontendOnly ? (
          <Select<TargetKindFilter>
            aria-label="开发目标类型"
            value={kind}
            onChange={setKind}
            options={[
              { value: 'all', label: '全部类型' },
              { value: 'page', label: '页面' },
              { value: 'endpoint', label: 'API' }
            ]}
          />
        ) : null}
      </div>
      <Text type="secondary" className={cx('next-development-guide-picker-caption')}>
        展示全部开发目标，只有未开发项可以开始开发
      </Text>
      {visibleKinds.map((targetKind) => {
        const items = filtered.filter((task) => task.kind === targetKind)
        return items.length ? (
          <section key={targetKind} aria-label={targetKind === 'page' ? '应用页面' : '应用 API'}>
            <div className={cx('next-development-guide-group-heading')}>
              <Text strong>{targetKind === 'page' ? '应用页面' : '应用 API'}</Text>
              <span>{items.length}</span>
            </div>
            <div className={cx('next-development-guide-items')}>
              {items.map((task) => (
                <div key={task.id} className={cx('next-development-guide-item')}>
                  <span className={cx('next-development-guide-item-icon')} aria-hidden="true">
                    {targetKind === 'page' ? <FileTextOutlined /> : <ApiOutlined />}
                  </span>
                  <div>
                    <Text>{task.title}</Text>
                    <Text type="secondary">
                      {task.kind === 'endpoint' ? `${task.meta} ${task.endpointPath}` : task.meta}
                    </Text>
                  </div>
                  <span
                    className={cx('next-development-guide-item-status')}
                    data-status={developmentDisplayStatus(task.progress)}
                  >
                    {developmentStatusText(task.progress)}
                  </span>
                  {/* 本轮已删除或未变更的产物不提供入口，与开发入口页的禁用判定保持一致。 */}
                  {task.progress &&
                  !quickTaskBlocked(task) &&
                  ['pending', 'changed', 'unavailable'].includes(developmentDisplayStatus(task.progress)) ? (
                    <Button
                      className={cx('next-development-guide-item-action')}
                      size="small"
                      type="text"
                      aria-label={`开始开发「${task.title}」`}
                      disabled={blocked}
                      loading={startingId === task.id}
                      onClick={() => void onStart(task)}
                    >
                      开始开发 <ArrowRightOutlined />
                    </Button>
                  ) : null}
                </div>
              ))}
            </div>
          </section>
        ) : null
      })}
      {!filtered.length ? (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有匹配的页面或 API" />
      ) : null}
    </div>
  )
}
