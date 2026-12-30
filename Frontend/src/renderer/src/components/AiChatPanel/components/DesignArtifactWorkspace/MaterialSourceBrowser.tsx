import {
  CaretDownOutlined,
  CaretRightOutlined,
  CheckOutlined,
  CodeOutlined,
  CopyOutlined,
  FileOutlined,
  FileTextOutlined,
  FolderOpenOutlined,
  FolderOutlined,
  Html5Outlined,
  PictureOutlined
} from '@ant-design/icons'
import { Alert, Button, Empty, Spin, message } from 'antd'
import type { ReactElement } from 'react'
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  readRequirementMaterialAsset,
  type RequirementMaterialAssetContent,
  type RequirementMaterialContent,
  type RequirementMaterialProjectFile
} from '../../../../service/requirementMaterials'
import { cx } from '../../../../utils'

type Props = {
  applicationId: string
  workspaceRoot?: string
  material: RequirementMaterialContent
}

export type ProjectTreeNode =
  | { type: 'dir'; name: string; path: string; children: ProjectTreeNode[] }
  | { type: 'file'; name: string; path: string; size: number; mediaType: string }

/** 将扁平的 POSIX 工程文件列表构造成按「目录在前、文件在后」排序的目录树。 */
export function buildProjectFileTree(files: RequirementMaterialProjectFile[]): ProjectTreeNode[] {
  type MutableDir = { name: string; path: string; dirs: Map<string, MutableDir>; files: ProjectTreeNode[] }
  const root: MutableDir = { name: '', path: '', dirs: new Map(), files: [] }

  for (const file of files) {
    const segments = file.path.split('/').filter(Boolean)
    if (!segments.length) continue
    let current = root
    let prefix = ''
    for (let index = 0; index < segments.length - 1; index += 1) {
      const segment = segments[index]
      prefix = prefix ? `${prefix}/${segment}` : segment
      let child = current.dirs.get(segment)
      if (!child) {
        child = { name: segment, path: prefix, dirs: new Map(), files: [] }
        current.dirs.set(segment, child)
      }
      current = child
    }
    current.files.push({
      type: 'file',
      name: segments[segments.length - 1],
      path: file.path,
      size: file.size,
      mediaType: file.mediaType
    })
  }

  /** 递归将目录节点转换为已排序的只读树数组。 */
  const finalize = (dir: MutableDir): ProjectTreeNode[] => {
    const dirNodes: ProjectTreeNode[] = Array.from(dir.dirs.values())
      .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN', { sensitivity: 'base' }))
      .map((child) => ({ type: 'dir', name: child.name, path: child.path, children: finalize(child) }))
    const fileNodes = [...dir.files].sort((a, b) => a.name.localeCompare(b.name, 'zh-CN', { sensitivity: 'base' }))
    return [...dirNodes, ...fileNodes]
  }

  return finalize(root)
}

/** 按文件扩展名返回源码树中的语义图标。 */
function renderFileIcon(path: string, mediaType: string): ReactElement {
  const lower = path.toLowerCase()
  if (lower.endsWith('.html') || lower.endsWith('.htm')) return <Html5Outlined className={cx('source-file-icon--html')} />
  if (lower.endsWith('.css') || lower.endsWith('.js') || lower.endsWith('.mjs') || lower.endsWith('.cjs') || lower.endsWith('.json')) {
    return <CodeOutlined className={cx('source-file-icon--code')} />
  }
  if (mediaType.startsWith('image/') || /\.(png|jpe?g|gif|webp|svg|ico)$/.test(lower)) {
    return <PictureOutlined className={cx('source-file-icon--image')} />
  }
  if (lower.endsWith('.md') || lower.endsWith('.txt')) return <FileTextOutlined className={cx('source-file-icon--doc')} />
  return <FileOutlined className={cx('source-file-icon--other')} />
}

/** 将字节数格式化为易读的文件体积文案。 */
function formatByteSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

/** 展示单文件 HTML 源码或 HTML 工程 ZIP 的目录树与只读代码浏览器。 */
export default function MaterialSourceBrowser({ applicationId, workspaceRoot, material }: Props): ReactElement {
  const projectFiles = material.projectFiles && material.projectFiles.length > 1 ? material.projectFiles : undefined
  const tree = useMemo(() => (projectFiles ? buildProjectFileTree(projectFiles) : []), [projectFiles])

  const defaultSelected = useMemo(() => {
    if (!projectFiles) return material.name
    return projectFiles.some((item) => item.path === material.name) ? material.name : projectFiles[0].path
  }, [projectFiles, material.name])

  const [selectedPath, setSelectedPath] = useState<string>(defaultSelected)
  const [collapsedDirs, setCollapsedDirs] = useState<Record<string, boolean>>({})
  const [assetCache, setAssetCache] = useState<Record<string, RequirementMaterialAssetContent>>({})
  const [loadingPath, setLoadingPath] = useState<string>()
  const [errorMessage, setErrorMessage] = useState<string>()
  const [retryToken, setRetryToken] = useState(0)
  const [copied, setCopied] = useState(false)
  const copiedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => () => {
    if (copiedTimerRef.current) clearTimeout(copiedTimerRef.current)
  }, [])

  // 切换材料时重置选中文件、折叠状态与文件缓存，并预置当前入口 HTML 内容避免重复请求。
  useEffect(() => {
    setSelectedPath(defaultSelected)
    setCollapsedDirs({})
    setErrorMessage(undefined)
    setLoadingPath(undefined)
    setCopied(false)
    setAssetCache(
      material.content !== undefined
        ? {
            [material.name]: {
              path: material.name,
              size: material.size,
              mediaType: material.mediaType,
              content: material.content
            }
          }
        : {}
    )
  }, [material.materialId, material.name, material.size, material.mediaType, material.content, defaultSelected])

  // 按需读取工程目录中尚未缓存的单个文件，支持切换取消与失败重试。
  useEffect(() => {
    if (!projectFiles || !workspaceRoot || !selectedPath) return
    if (assetCache[selectedPath]) {
      setErrorMessage(undefined)
      setLoadingPath(undefined)
      return
    }
    const controller = new AbortController()
    setLoadingPath(selectedPath)
    setErrorMessage(undefined)
    void readRequirementMaterialAsset(
      { workspaceRoot, applicationId, materialId: material.materialId, assetPath: selectedPath },
      controller.signal
    ).then((asset) => {
      if (!controller.signal.aborted) {
        setAssetCache((prev) => ({ ...prev, [selectedPath]: asset }))
      }
    }).catch((reason) => {
      if (!controller.signal.aborted) {
        setErrorMessage(reason instanceof Error ? reason.message : '工程文件读取失败')
      }
    }).finally(() => {
      if (!controller.signal.aborted) setLoadingPath((current) => (current === selectedPath ? undefined : current))
    })
    return () => controller.abort()
  }, [projectFiles, workspaceRoot, applicationId, material.materialId, selectedPath, assetCache, retryToken])

  /** 复制当前正在查看的文本源码到剪贴板。 */
  const copyText = async (text: string): Promise<void> => {
    if (!text) return
    try {
      const electronClipboard = window.devAgentStudio?.clipboard
      if (electronClipboard?.writeText) {
        await electronClipboard.writeText(text)
      } else if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text)
      } else {
        throw new Error('剪贴板不可用')
      }
      setCopied(true)
      message.success('源码已复制')
      if (copiedTimerRef.current) clearTimeout(copiedTimerRef.current)
      copiedTimerRef.current = setTimeout(() => setCopied(false), 2000)
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : '复制失败，请重试')
    }
  }

  // 单文件 HTML：直接展示该 HTML 源码，不显示多余目录树。
  if (!projectFiles) {
    if (!material.content) return <Empty description="源码内容为空" />
    const lineCount = material.content.split(/\r\n|\r|\n/).length
    return (
      <div className={cx('requirement-material-source-wrap')}>
        <div className={cx('requirement-material-source-toolbar')}>
          <span>{`共 ${lineCount} 行`}</span>
          <Button
            className={cx('requirement-material-source-copy')}
            icon={copied ? <CheckOutlined /> : <CopyOutlined />}
            onClick={() => void copyText(material.content || '')}
            size="small"
            type="text"
          >
            {copied ? '已复制' : '复制源码'}
          </Button>
        </div>
        <pre className={cx('requirement-material-source-code')}>{material.content}</pre>
      </div>
    )
  }

  const activeAsset = assetCache[selectedPath]
  const activeLines = activeAsset?.content !== undefined
    ? activeAsset.content.split(/\r\n|\r|\n/).length
    : 0

  /** 递归渲染工程目录树节点。 */
  const renderNodes = (nodes: ProjectTreeNode[], depth: number): ReactElement[] =>
    nodes.map((node) => {
      if (node.type === 'dir') {
        const collapsed = Boolean(collapsedDirs[node.path])
        return (
          <div key={node.path} className={cx('requirement-material-tree-group')}>
            <button
              type="button"
              className={cx('requirement-material-tree-folder')}
              style={{ paddingLeft: 10 + depth * 14 }}
              aria-expanded={!collapsed}
              title={node.path}
              onClick={() => setCollapsedDirs((prev) => ({ ...prev, [node.path]: !prev[node.path] }))}
            >
              <span className={cx('requirement-material-tree-caret')}>
                {collapsed ? <CaretRightOutlined /> : <CaretDownOutlined />}
              </span>
              {collapsed ? <FolderOutlined /> : <FolderOpenOutlined />}
              <span className={cx('requirement-material-tree-label')}>{node.name}</span>
            </button>
            {!collapsed ? <div>{renderNodes(node.children, depth + 1)}</div> : null}
          </div>
        )
      }
      const selected = node.path === selectedPath
      return (
        <button
          key={node.path}
          type="button"
          className={cx('requirement-material-tree-file', selected && 'is-active')}
          style={{ paddingLeft: 24 + depth * 14 }}
          aria-current={selected ? 'true' : undefined}
          title={node.path}
          onClick={() => {
            setCopied(false)
            setSelectedPath(node.path)
          }}
        >
          {renderFileIcon(node.path, node.mediaType)}
          <span className={cx('requirement-material-tree-label')}>{node.name}</span>
        </button>
      )
    })

  return (
    <div className={cx('requirement-material-source-explorer')}>
      <aside className={cx('requirement-material-source-tree')} aria-label="工程文件目录">
        <div className={cx('requirement-material-source-tree-header')}>
          <span>{`工程文件（${projectFiles.length}）`}</span>
        </div>
        <div className={cx('requirement-material-source-tree-body')}>
          {renderNodes(tree, 0)}
        </div>
      </aside>

      <div className={cx('requirement-material-source-viewer')}>
        <div className={cx('requirement-material-source-toolbar')}>
          <span className={cx('requirement-material-source-path')} title={selectedPath}>
            {selectedPath}
          </span>
          <div className={cx('requirement-material-source-meta')}>
            {activeAsset?.content !== undefined ? (
              <span>{`共 ${activeLines} 行`}</span>
            ) : activeAsset ? (
              <span>{formatByteSize(activeAsset.size)}</span>
            ) : null}
            {activeAsset?.content ? (
              <Button
                className={cx('requirement-material-source-copy')}
                icon={copied ? <CheckOutlined /> : <CopyOutlined />}
                onClick={() => void copyText(activeAsset.content || '')}
                size="small"
                type="text"
              >
                {copied ? '已复制' : '复制源码'}
              </Button>
            ) : null}
          </div>
        </div>

        <div className={cx('requirement-material-source-viewer-body')}>
          {loadingPath === selectedPath ? (
            <div className={cx('requirement-material-loading')} role="status">
              <Spin />
              <span>正在读取文件…</span>
            </div>
          ) : errorMessage ? (
            <div className={cx('requirement-material-source-state')}>
              <Alert
                type="error"
                showIcon
                message="工程文件读取失败"
                description={errorMessage}
                action={(
                  <Button size="small" onClick={() => setRetryToken((value) => value + 1)}>
                    重新读取
                  </Button>
                )}
              />
            </div>
          ) : activeAsset?.dataUrl ? (
            <div className={cx('requirement-material-asset-image-wrap')}>
              <img
                className={cx('requirement-material-asset-image')}
                src={activeAsset.dataUrl}
                alt={activeAsset.path}
              />
            </div>
          ) : activeAsset?.binary ? (
            <div className={cx('requirement-material-source-state')}>
              <Empty description={`该文件为二进制资源（${formatByteSize(activeAsset.size)}），暂不支持文本查看`} />
            </div>
          ) : activeAsset?.content !== undefined ? (
            <pre className={cx('requirement-material-source-code')}>{activeAsset.content}</pre>
          ) : (
            <div className={cx('requirement-material-source-state')}>
              <Empty description="请选择左侧工程文件查看内容" />
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
