import {
  FullscreenExitOutlined,
  FullscreenOutlined,
  ReloadOutlined,
  WarningOutlined
} from '@ant-design/icons'
import { Alert, Button, Empty, Spin } from 'antd'
import type { ReactElement } from 'react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { cx } from '../../../../utils'
import { MATERIAL_HTML_FRAME_URL, injectHtmlSandboxPrelude } from './materialHtmlSandbox'

type Props = {
  materialId: string
  name: string
  html?: string
}

type PreviewStatus = 'loading' | 'ready' | 'error'

/** 生成符合沙盒帧校验规则的随机通信 nonce。 */
function createFrameNonce(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `nonce_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`
}

/** 在离线隔离沙盒 iframe 中渲染用户上传的 HTML 原型，支持重新加载与全屏预览。 */
export default function MaterialHtmlPreview({ materialId, name, html }: Props): ReactElement {
  const [reloadToken, setReloadToken] = useState(0)
  const [fullscreen, setFullscreen] = useState(false)
  const [status, setStatus] = useState<PreviewStatus>('loading')
  const [fatalError, setFatalError] = useState<string>()
  const [runtimeErrors, setRuntimeErrors] = useState<string[]>([])
  const [showErrors, setShowErrors] = useState(false)
  const iframeRef = useRef<HTMLIFrameElement | null>(null)

  const frameKey = `${materialId}:${reloadToken}`
  const nonce = useMemo(() => createFrameNonce(), [frameKey])
  const frameUrl = `${MATERIAL_HTML_FRAME_URL}#${new URLSearchParams({ nonce })}`

  // 全屏模式下按 Esc 快捷退出。
  useEffect(() => {
    if (!fullscreen) return
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') setFullscreen(false)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [fullscreen])

  // 切换材料时退出全屏并复位错误展开态。
  useEffect(() => {
    setFullscreen(false)
    setShowErrors(false)
  }, [materialId])

  // 与离线沙盒宿主帧完成握手并下发预处理后的 HTML 原型。
  useEffect(() => {
    if (!html) return
    let cancelled = false
    let sent = false
    let settled = false
    let pingTimer: ReturnType<typeof setTimeout> | null = null
    let timeoutTimer: ReturnType<typeof setTimeout> | null = null

    setStatus('loading')
    setFatalError(undefined)
    setRuntimeErrors([])
    setShowErrors(false)

    const preparedHtml = injectHtmlSandboxPrelude(html, nonce)

    const dispatchRender = (targetWindow: Window): void => {
      if (sent || cancelled) return
      sent = true
      if (pingTimer) {
        clearTimeout(pingTimer)
        pingTimer = null
      }
      targetWindow.postMessage({ type: 'material-html-render', nonce, html: preparedHtml }, '*')
    }

    const onMessage = (event: MessageEvent): void => {
      const targetWindow = iframeRef.current?.contentWindow
      if (!targetWindow || event.source !== targetWindow) return
      const data = (event.data || {}) as Record<string, unknown>
      if (data.nonce !== nonce) return

      if (data.type === 'material-html-frame-ready') {
        dispatchRender(targetWindow)
        return
      }
      if (data.type === 'material-html-rendered') {
        settled = true
        if (timeoutTimer) {
          clearTimeout(timeoutTimer)
          timeoutTimer = null
        }
        if (data.ok === false) {
          setStatus('error')
          setFatalError(String(data.error || 'HTML 原型渲染失败'))
        } else {
          setStatus('ready')
        }
        return
      }
      if (data.type === 'material-html-runtime-error') {
        const messageText = String(data.error || '').trim()
        if (messageText) {
          setRuntimeErrors((prev) => (prev.includes(messageText) ? prev : [...prev.slice(-4), messageText]))
        }
      }
    }

    window.addEventListener('message', onMessage)

    // 轮询发送 ping，避免 iframe 就绪消息早于监听器注册时出现漏接。
    const ping = (): void => {
      if (cancelled || sent) return
      const targetWindow = iframeRef.current?.contentWindow
      if (targetWindow) {
        targetWindow.postMessage({ type: 'material-html-frame-ping', nonce }, '*')
      }
      pingTimer = setTimeout(ping, 60)
    }
    pingTimer = setTimeout(ping, 30)

    timeoutTimer = setTimeout(() => {
      if (cancelled || settled) return
      settled = true
      setFatalError('HTML 预览容器加载超时，请点击「重新加载」，或在客户端重启后重试。')
      setStatus('error')
    }, 10000)

    return () => {
      cancelled = true
      if (pingTimer) clearTimeout(pingTimer)
      if (timeoutTimer) clearTimeout(timeoutTimer)
      window.removeEventListener('message', onMessage)
    }
  }, [html, nonce])

  if (!html) return <Empty description="HTML 原文为空" />

  return (
    <div className={cx('requirement-material-preview-wrap', fullscreen && 'is-fullscreen')}>
      <div className={cx('requirement-material-preview-toolbar')}>
        <div className={cx('requirement-material-preview-meta')}>
          <span>离线沙盒预览 · 已屏蔽网络请求与外链跳转</span>
          {runtimeErrors.length ? (
            <button
              type="button"
              className={cx('requirement-material-preview-warn-toggle')}
              onClick={() => setShowErrors((value) => !value)}
            >
              <WarningOutlined />
              {`原型脚本提示 (${runtimeErrors.length})`}
            </button>
          ) : null}
        </div>
        <div className={cx('requirement-material-preview-actions')}>
          <Button
            className={cx('requirement-material-source-copy')}
            icon={<ReloadOutlined />}
            onClick={() => setReloadToken((value) => value + 1)}
            size="small"
            type="text"
          >
            重新加载
          </Button>
          <Button
            className={cx('requirement-material-source-copy')}
            icon={fullscreen ? <FullscreenExitOutlined /> : <FullscreenOutlined />}
            onClick={() => setFullscreen((value) => !value)}
            size="small"
            type="text"
          >
            {fullscreen ? '缩小' : '全屏预览'}
          </Button>
        </div>
      </div>

      {showErrors && runtimeErrors.length ? (
        <div className={cx('requirement-material-preview-errors')}>
          <Alert
            type="warning"
            showIcon
            message="该 HTML 原型在离线沙盒运行期间抛出脚本提示（外部接口或浏览器受限能力已被屏蔽）"
            description={runtimeErrors.join('\n')}
          />
        </div>
      ) : null}

      <div className={cx('requirement-material-preview-body')}>
        <iframe
          key={frameKey}
          ref={iframeRef}
          className={cx('requirement-material-html-frame')}
          src={frameUrl}
          title={`HTML 原型预览：${name}`}
          sandbox="allow-scripts allow-forms"
        />
        {status === 'loading' ? (
          <div className={cx('requirement-material-preview-overlay')} role="status">
            <Spin />
            <span>正在渲染 HTML 原型…</span>
          </div>
        ) : null}
        {status === 'error' ? (
          <div className={cx('requirement-material-preview-overlay')}>
            <Alert
              type="error"
              showIcon
              message="HTML 原型未能完成渲染"
              description={fatalError}
              action={(
                <Button size="small" onClick={() => setReloadToken((value) => value + 1)}>
                  重新加载
                </Button>
              )}
            />
          </div>
        ) : null}
      </div>
    </div>
  )
}
