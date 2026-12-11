import {
  ArrowRightOutlined,
  ApiOutlined,
  AppstoreOutlined,
  CheckCircleOutlined,
  DownOutlined,
  FileTextOutlined,
  InfoCircleOutlined
} from '@ant-design/icons'
import { Button, Switch, Typography } from 'antd'
import { useRef, useState, type ReactElement } from 'react'
import { cx } from '../../../../utils'
import { developmentDisplayStatus } from '../../../../developmentArtifacts'
import {
  developmentTargetTaskId,
  nextDevelopmentTask,
  type DevelopmentNextStep
} from '../../developmentNextStep'
import type { QuickTaskItem } from '../QuickTaskGuide/quickTasks'
import DevelopmentTargetPicker from './DevelopmentTargetPicker'
import { allDevelopmentTargetsCompleted } from './pickerTasks'
import './NextDevelopmentGuide.less'

const { Text } = Typography

type Props = {
  step: DevelopmentNextStep
  tasks: QuickTaskItem[]
  disabled: boolean
  disabledHint?: string
  /** 与空白会话的快捷任务共用同一仅前端选择。 */
  frontendOnly?: boolean
  loading: boolean
  catalogError?: string | null
  onFrontendOnlyChange?: (checked: boolean) => void
  onStart: (task: QuickTaskItem) => Promise<void>
  onOpenCompletedTarget?: () => void
}

/** 在当前对话末尾提供开发完成/主动结束后的下一步，并让用户显式选择后才启动新任务。 */
export default function NextDevelopmentGuide({
  step,
  tasks,
  disabled,
  disabledHint,
  frontendOnly = false,
  loading,
  catalogError,
  onFrontendOnlyChange,
  onStart,
  onOpenCompletedTarget
}: Props): ReactElement | null {
  const [expanded, setExpanded] = useState(false)
  const [startingId, setStartingId] = useState('')
  const startingRef = useRef(false)
  const currentId = developmentTargetTaskId(step.target)
  const currentTask = tasks.find((task) => task.id === currentId)
  const currentTitle = currentTask?.title || step.target?.label || '当前产物'
  const targets = tasks.filter(
    (task) => task.kind !== 'entity' && (!frontendOnly || task.kind === 'page')
  )
  const nextTask = nextDevelopmentTask(targets, step.target)
  const remaining = targets.filter(
    (task) => developmentDisplayStatus(task.progress) !== 'completed'
  )
  const pendingPages = remaining.filter((task) => task.kind === 'page').length
  const pendingApis = remaining.filter((task) => task.kind === 'endpoint').length
  const statusLabel =
    step.reason === 'selection'
      ? '等待选择开发目标'
      : step.reason === 'completed'
      ? `${currentTitle}初次开发已完成`
      : '本次开发已结束'
  const completedTarget = step.reason === 'completed' && (!frontendOnly || step.target?.type === 'page')
    ? step.target
    : undefined
  const completionLabel = completedTarget?.type === 'endpoint' ? '调试接口' : '页面预览'
  const blocked = disabled || loading || Boolean(catalogError) || Boolean(startingId)
  /** 即时锁住双击；启动失败时保留原引导卡，成功后由新 Workflow 取代旧完成事实。 */
  const handleStart = async (task: QuickTaskItem): Promise<void> => {
    if (blocked || startingRef.current || !task.progress || !['pending', 'changed', 'unavailable'].includes(developmentDisplayStatus(task.progress)))
      return
    startingRef.current = true
    setStartingId(task.id)
    try {
      await onStart(task)
    } finally {
      startingRef.current = false
      setStartingId('')
    }
  }

  const allCompleted = allDevelopmentTargetsCompleted(targets, loading, catalogError)
  return (
    <section className={cx('next-development-guide')} aria-label="继续开发引导" aria-live="polite">
      <header className={cx('next-development-guide-heading')}>
        <span className={cx('next-development-guide-heading-icon')} aria-hidden="true">
          <CheckCircleOutlined />
        </span>
        <div className={cx('next-development-guide-heading-copy')}>
          <Text strong>{step.reason === 'selection' ? '你想开发哪个页面或 API？' : step.reason === 'completed' ? '本轮开发已完成' : '本轮开发已结束'}</Text>
          <Text type="secondary">{step.reason === 'selection'
            ? step.message || 'API 配置检测已通过，请选择一个具体目标开始开发。'
            : '继续完善应用，或在下方描述下一步修改。'}</Text>
        </div>
        <span className={cx('next-development-guide-status')}>
          {step.reason === 'completed' ? <CheckCircleOutlined aria-hidden="true" /> : null}
          <span>{statusLabel}</span>
        </span>
      </header>
      {onFrontendOnlyChange ? (
        <div className={cx('next-development-guide-mode')}>
          <div>
            <Text strong>仅开发前端</Text>
            <Text type="secondary">不开发后端任务，预览时也不检查或启动后端服务。</Text>
          </div>
          <Switch
            aria-label="仅开发前端"
            checked={frontendOnly}
            disabled={disabled || loading || Boolean(startingId)}
            onChange={onFrontendOnlyChange}
          />
        </div>
      ) : null}
      {!loading && !catalogError && targets.length ? (
        <div className={cx('next-development-guide-overview')} aria-label="应用开发进度">
          <div>
            <AppstoreOutlined aria-hidden="true" />
            <span>
              已完成 / 全部目标
              <strong>
                {targets.length - remaining.length}
                <small> / {targets.length}</small>
              </strong>
            </span>
          </div>
          <div>
            <FileTextOutlined aria-hidden="true" />
            <span>
              应用页面<strong>{targets.filter((task) => task.kind === 'page').length}</strong>
            </span>
          </div>
          <div>
            <ApiOutlined aria-hidden="true" />
            <span>
              应用 API<strong>{targets.filter((task) => task.kind === 'endpoint').length}</strong>
            </span>
          </div>
        </div>
      ) : null}
      {completedTarget && onOpenCompletedTarget ? (
        <div className={cx('next-development-guide-row')}>
          <div className={cx('next-development-guide-target')}>
            <Text type="secondary">当前已完成 · {completedTarget.type === 'page' ? '页面' : 'API'}</Text>
            <Text strong>{currentTitle}</Text>
          </div>
          <Button
            type="primary"
            aria-label={`${completionLabel}「${currentTitle}」`}
            onClick={onOpenCompletedTarget}
          >
            {completionLabel} <ArrowRightOutlined aria-hidden="true" />
          </Button>
        </div>
      ) : null}
      {loading || catalogError ? (
        <div className={cx('next-development-guide-notice')}>
          <Text type={catalogError ? 'danger' : 'secondary'}>
            {catalogError || '正在读取页面与 API…'}
          </Text>
        </div>
      ) : nextTask ? (
        <div className={cx('next-development-guide-row')}>
          <div className={cx('next-development-guide-target')}>
            <Text type="secondary">推荐下一项 · {nextTask.kind === 'page' ? '页面' : 'API'}</Text>
            <Text strong>{nextTask.title}</Text>
          </div>
          <Button
            type="primary"
            aria-label={`开发「${nextTask.title}」`}
            disabled={blocked}
            loading={startingId === nextTask.id}
            onClick={() => void handleStart(nextTask)}
          >
            开始开发
            {startingId !== nextTask.id ? <ArrowRightOutlined aria-hidden="true" /> : null}
          </Button>
        </div>
      ) : (
        <div className={cx('next-development-guide-notice')}>
          <Text>
            {allCompleted || !targets.length ? '暂无可开发任务' : '选择一个目标，继续完善应用'}
          </Text>
        </div>
      )}
      <footer className={cx('next-development-guide-footer')}>
        <span className={cx('next-development-guide-counts')}>
          {loading || catalogError
            ? '页面与 API'
            : !remaining.length
              ? '暂无开发目标'
              : [
                  pendingPages ? `${pendingPages} 个页面` : '',
                  pendingApis ? `${pendingApis} 个 API` : ''
                ]
                  .filter(Boolean)
                  .join(' · ') + '未完成'}
        </span>
        <Button
          type="text"
          className={cx('next-development-guide-picker-toggle')}
          disabled={loading || Boolean(startingId)}
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          {expanded ? '收起全部目标' : '查看全部页面 / API'}
          <DownOutlined rotate={expanded ? 180 : 0} />
        </Button>
      </footer>
      {disabled && disabledHint ? (
        <div className={cx('next-development-guide-lock')}>
          <InfoCircleOutlined aria-hidden="true" />
          <Text type="secondary">{disabledHint}</Text>
        </div>
      ) : null}
      {expanded ? (
        <DevelopmentTargetPicker
          tasks={targets}
          blocked={blocked}
          startingId={startingId}
          onStart={handleStart}
        />
      ) : null}
    </section>
  )
}
