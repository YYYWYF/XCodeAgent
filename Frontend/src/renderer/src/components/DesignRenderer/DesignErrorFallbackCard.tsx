import {
  BugOutlined,
  CheckOutlined,
  CopyOutlined,
  DownOutlined,
  UpOutlined
} from '@ant-design/icons'
import { Button, message } from 'antd'
import { useEffect, useId, useRef, useState } from 'react'
import type { ReactElement, ReactNode } from 'react'
import { cx } from '../../utils'
import './DesignErrorFallbackCard.less'

type Props = {
  /** 面向用户的友好标题，不暴露底层异常或代码片段。 */
  title?: string
  /** 面向用户的温和引导说明。 */
  subtitle?: ReactNode
  /** 原始报错与堆栈详情；默认折叠在「查看错误详情」抽屉内，支持展开查看与一键复制。 */
  errorDetail?: string
  /** 可选操作区（如生成失败态下的「补充建议」「重试生成」按钮）。 */
  actions?: ReactNode
}

/** 与小画师加载动画同系列的卡通“哎呀出错啦”插画，全量继承明暗主题紫色变量。 */
function DesignErrorMascot(): ReactElement {
  return (
    <div aria-hidden="true" className={cx('design-error-mascot')}>
      <svg
        className={cx('design-error-mascot-svg')}
        fill="none"
        viewBox="0 0 184 126"
        xmlns="http://www.w3.org/2000/svg"
      >
        <ellipse className={cx('design-error-mascot-shadow')} cx="92" cy="115" rx="54" ry="7" />

        {/* 右侧微微歪斜的迷你画板与轻提示角标 */}
        <g className={cx('design-error-mascot-board')}>
          <rect className={cx('design-error-mascot-board-bg')} height="66" rx="12" width="74" x="94" y="28" />
          <circle className={cx('design-error-mascot-dot', 'is-d1')} cx="105" cy="38" r="2.5" />
          <circle className={cx('design-error-mascot-dot', 'is-d2')} cx="113" cy="38" r="2.5" />
          <circle className={cx('design-error-mascot-dot', 'is-d3')} cx="121" cy="38" r="2.5" />
          <line className={cx('design-error-mascot-board-divider')} x1="98" x2="164" y1="45" y2="45" />
          {/* 迷你画板里的虚线占位与可爱小警告徽标 */}
          <rect className={cx('design-error-mascot-wire')} height="8" rx="4" width="28" x="104" y="53" />
          <rect className={cx('design-error-mascot-wire')} height="8" rx="4" width="44" x="104" y="66" />
          <circle className={cx('design-error-mascot-alert-bg')} cx="150" cy="76" r="11" />
          <path className={cx('design-error-mascot-alert-mark')} d="M150 70.5 V77" strokeLinecap="round" />
          <circle className={cx('design-error-mascot-alert-dot')} cx="150" cy="81.2" r="1.4" />
        </g>

        {/* 左侧呆萌小画师（挠头 + >< 委屈眼 + 小汗滴） */}
        <g className={cx('design-error-mascot-buddy')}>
          <path
            className={cx('design-error-mascot-beret')}
            d="M42 43 C41 26, 75 21, 84 36 C86 40, 82 45, 76 45 L46 45 C43 45, 42 44, 42 43 Z"
          />
          <path className={cx('design-error-mascot-beret-stem')} d="M62 25 C63 20, 67 18, 70 20" strokeLinecap="round" />
          <path
            className={cx('design-error-mascot-body')}
            d="M45 79 C45 69, 79 69, 79 79 L82 97 C82 104, 42 104, 42 97 Z"
          />
          <circle className={cx('design-error-mascot-badge')} cx="62" cy="88" r="5" />
          <circle className={cx('design-error-mascot-ear')} cx="42" cy="55" r="6" />
          <circle className={cx('design-error-mascot-ear')} cx="82" cy="55" r="6" />
          <rect className={cx('design-error-mascot-head')} height="34" rx="16" width="44" x="40" y="41" />
          <rect className={cx('design-error-mascot-face')} height="22" rx="10" width="34" x="45" y="47" />
          {/* > < 可爱迷糊眼 */}
          <path className={cx('design-error-mascot-eye-line')} d="M52.5 53.5 L57 56.5 L52.5 59.5" strokeLinecap="round" strokeLinejoin="round" />
          <path className={cx('design-error-mascot-eye-line')} d="M71.5 53.5 L67 56.5 L71.5 59.5" strokeLinecap="round" strokeLinejoin="round" />
          <ellipse className={cx('design-error-mascot-blush')} cx="49.5" cy="61.5" rx="2.6" ry="1.5" />
          <ellipse className={cx('design-error-mascot-blush')} cx="74.5" cy="61.5" rx="2.6" ry="1.5" />
          {/* 波浪小嘴巴 */}
          <path className={cx('design-error-mascot-mouth')} d="M58 62.5 Q60 60.5 62 62.5 T66 62.5" strokeLinecap="round" />
          {/* 额角小汗滴 */}
          <path className={cx('design-error-mascot-sweat')} d="M88 41 C88 41 92 46 92 48.5 A4 4 0 1 1 84 48.5 C84 46 88 41 88 41 Z" />
          {/* 小手轻扶脸颊 */}
          <path className={cx('design-error-mascot-hand')} d="M77 81 C83 78, 86 73, 86 67" strokeLinecap="round" />
          <circle className={cx('design-error-mascot-paw')} cx="86" cy="66" r="4" />
        </g>

        {/* 漂浮小问号与小星星点缀 */}
        <circle className={cx('design-error-mascot-spark')} cx="27" cy="40" r="2.8" />
        <circle className={cx('design-error-mascot-spark', 'is-s2')} cx="164" cy="24" r="2.5" />
        <circle className={cx('design-error-mascot-spark', 'is-s3')} cx="34" cy="86" r="2.2" />
      </svg>
    </div>
  )
}

/** 友好卡通风格的设计稿错误兜底卡片：默认隐藏原始报错代码，收拢至「查看错误详情」并支持一键复制。 */
export default function DesignErrorFallbackCard({
  title = '设计稿渲染开了点小差',
  subtitle,
  errorDetail,
  actions
}: Props): ReactElement {
  const renderedSubtitle = subtitle ?? (
    <>
      预览画布暂时没能顺利展开，可点击右上角
      <span className={cx('design-error-card-nowrap')}>「换一换」</span>
      重新生成，或通过
      <span className={cx('design-error-card-nowrap')}>「AI 对话修改」</span>
      修复页面。
    </>
  )
  const [expanded, setExpanded] = useState(false)
  const [copied, setCopied] = useState(false)
  const [copying, setCopying] = useState(false)
  const copiedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const detailPanelId = useId()
  const detailText = (errorDetail || '').trim()

  useEffect(() => () => {
    if (copiedTimerRef.current) clearTimeout(copiedTimerRef.current)
  }, [])

  // 切换不同错误文本时重置展开与已复制态，避免展示上一页残留状态。
  useEffect(() => {
    setExpanded(false)
    setCopied(false)
  }, [detailText])

  /** 优先通过 Electron 宿主剪贴板写入完整错误详情，缺失时平滑回退到浏览器 Clipboard API。 */
  const handleCopy = async (): Promise<void> => {
    if (!detailText || copying) return
    setCopying(true)
    try {
      const electronClipboard = window.devAgentStudio?.clipboard
      if (electronClipboard?.writeText) {
        await electronClipboard.writeText(detailText)
      } else if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(detailText)
      } else {
        throw new Error('剪贴板不可用')
      }
      setCopied(true)
      message.success('错误详情已复制')
      if (copiedTimerRef.current) clearTimeout(copiedTimerRef.current)
      copiedTimerRef.current = setTimeout(() => setCopied(false), 2000)
    } catch (error) {
      message.error(error instanceof Error ? error.message : '复制失败，请手动展开选中复制')
    } finally {
      setCopying(false)
    }
  }

  return (
    <div className={cx('design-error-card')} role="alert">
      <div className={cx('design-error-card-summary')}>
        <DesignErrorMascot />
        <h4 className={cx('design-error-card-title')}>{title}</h4>
        <p className={cx('design-error-card-subtitle')}>{renderedSubtitle}</p>
        {actions ? <div className={cx('design-error-card-actions')}>{actions}</div> : null}
      </div>

      {detailText ? (
        <div className={cx('design-error-detail-drawer', expanded && 'is-expanded')}>
          <div className={cx('design-error-detail-header')}>
            <button
              aria-controls={detailPanelId}
              aria-expanded={expanded}
              className={cx('design-error-detail-toggle')}
              onClick={() => setExpanded((current) => !current)}
              type="button"
            >
              <BugOutlined />
              <span>{expanded ? '收起错误详情' : '查看错误详情'}</span>
              {expanded ? <UpOutlined className={cx('design-error-detail-arrow')} /> : <DownOutlined className={cx('design-error-detail-arrow')} />}
            </button>
            <Button
              className={cx('design-error-detail-copy')}
              icon={copied ? <CheckOutlined /> : <CopyOutlined />}
              loading={copying}
              onClick={() => void handleCopy()}
              size="small"
              type="text"
            >
              {copied ? '已复制' : '复制错误'}
            </Button>
          </div>
          {expanded ? (
            <div
              aria-label="错误详情"
              className={cx('design-error-detail-body')}
              id={detailPanelId}
              role="region"
            >
              <pre className={cx('design-error-detail-pre')}>{detailText}</pre>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}
