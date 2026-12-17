import { PlusOutlined } from '@ant-design/icons'
import { Select } from 'antd'
import type { ReactElement } from 'react'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { ExternalApiDataSource } from '../../typings'
import { requestDataSources } from '../../service/dataSources'
import { subscribeDataSourcesChanged } from '../../service/dataSourceEvents'
import { cx } from '../../utils'
import './FrontendBackendDomainSelect.less'

/** 提取接口域的展示主机名（含非默认端口），解析失败时回退原始地址。 */
export function formatExternalApiDomainHost(baseUrl: string): string {
  const trimmed = baseUrl.trim()
  if (!trimmed) return ''
  try {
    const parsed = new URL(trimmed)
    return parsed.host || trimmed
  } catch {
    return trimmed
  }
}

/** 格式化下拉菜单展示文案：优先显示外部 API 接口域名称，名称为空时再回退主机名。 */
export function formatExternalApiDomainLabel(source: Pick<ExternalApiDataSource, 'name' | 'baseUrl'>): string {
  const name = source.name.trim()
  return name || formatExternalApiDomainHost(source.baseUrl)
}

/** 校验纯前端代理使用的 HTTP/HTTPS 后端接口域地址，与后端 Schema 保持一致。 */
export function isValidFrontendProxyUrl(value: string): boolean {
  const trimmed = value.trim()
  if (!trimmed || trimmed.length > 2048 || /\s/u.test(trimmed)) return false
  try {
    const parsed = new URL(trimmed)
    return (
      /^https?:\/\//iu.test(trimmed) &&
      ['http:', 'https:'].includes(parsed.protocol) &&
      Boolean(parsed.hostname) &&
      !parsed.username &&
      !parsed.password &&
      !parsed.hash &&
      parsed.port !== '0'
    )
  } catch {
    return false
  }
}

type Props = {
  workspaceRoot: string
  value?: string
  onChange?: (sourceId: string) => void
  disabled?: boolean
  sourcesOpen?: boolean
  placeholder?: string
  onOpenExternalApis?: () => void
  onDomainResolved?: (domain: ExternalApiDataSource | undefined) => void
}

/** 从外部 API 目录加载可选后端接口域；为空或列表末尾提供“+ 添加接口域”快捷入口。 */
export default function FrontendBackendDomainSelect({
  workspaceRoot,
  value,
  onChange,
  disabled = false,
  sourcesOpen = false,
  placeholder = '请选择接口域',
  onOpenExternalApis,
  onDomainResolved
}: Props): ReactElement {
  const [domains, setDomains] = useState<ExternalApiDataSource[]>([])
  const [loading, setLoading] = useState(false)
  const [open, setOpen] = useState(false)
  const requestIdRef = useRef(0)
  const onDomainResolvedRef = useRef(onDomainResolved)
  onDomainResolvedRef.current = onDomainResolved

  /** 重新拉取当前工作区的非孺牛外部 API 域列表，丢弃过期响应。 */
  const loadDomains = useCallback(async (): Promise<void> => {
    if (!workspaceRoot) {
      setDomains([])
      return
    }
    const id = ++requestIdRef.current
    setLoading(true)
    try {
      const catalog = await requestDataSources(workspaceRoot)
      if (id !== requestIdRef.current) return
      const externalDomains = catalog.sources.filter(
        (source): source is ExternalApiDataSource => source.type === 'external_api' && !source.runiuRelatedKey
      )
      setDomains(externalDomains)
    } catch {
      if (id === requestIdRef.current) setDomains([])
    } finally {
      if (id === requestIdRef.current) setLoading(false)
    }
  }, [workspaceRoot])

  useEffect(() => {
    void loadDomains()
    if (!workspaceRoot) return undefined
    const unsubscribe = subscribeDataSourcesChanged(workspaceRoot, () => {
      void loadDomains()
    })
    return () => {
      requestIdRef.current += 1
      unsubscribe()
    }
  }, [workspaceRoot, loadDomains])

  // 左侧外部 API 抽屉关闭后再同步一次，确保新增或编辑域后立即反映到下拉列表。
  useEffect(() => {
    if (!sourcesOpen && workspaceRoot) {
      void loadDomains()
    }
  }, [sourcesOpen, workspaceRoot, loadDomains])

  // 将当前选中域对象同步给父表单，便于展示域名地址或做即时 URL 校验。
  useEffect(() => {
    const matched = value ? domains.find((item) => item.id === value) : undefined
    onDomainResolvedRef.current?.(matched)
  }, [domains, value])

  /** 选择已有外部 API 域后回写对应 sourceId。 */
  const handleSelectChange = (nextValue: string): void => {
    onChange?.(nextValue)
  }

  /** 点击下拉内的“+ 添加接口域”时不修改表单值，仅关闭下拉并打开左侧外部 API 面板。 */
  const handleAddExternalApi = (): void => {
    setOpen(false)
    onOpenExternalApis?.()
  }

  const matchedValue = value && domains.some((item) => item.id === value) ? value : undefined

  return (
    <Select<string>
      aria-label="后端接口域"
      className={cx('frontend-backend-domain-select')}
      disabled={disabled}
      dropdownRender={(menu) => (
        <div className={cx('frontend-backend-domain-dropdown')}>
          {domains.length > 0 ? menu : null}
          {onOpenExternalApis && (
            <button
              className={cx('frontend-backend-domain-add-action', domains.length > 0 && 'with-divider')}
              disabled={disabled}
              onClick={handleAddExternalApi}
              onMouseDown={(event) => event.preventDefault()}
              type="button"
            >
              <PlusOutlined />
              <span>添加接口域</span>
            </button>
          )}
        </div>
      )}
      loading={loading}
      // 有添加入口时传入非空节点，避免 rc-select 在无选项时因 emptyListContent 阻止下拉弹层打开。
      notFoundContent={onOpenExternalApis ? <></> : undefined}
      onChange={handleSelectChange}
      onDropdownVisibleChange={setOpen}
      open={open}
      placeholder={placeholder}
      value={matchedValue}
    >
      {domains.map((domain) => (
        <Select.Option key={domain.id} title={domain.baseUrl || domain.name} value={domain.id}>
          {formatExternalApiDomainLabel(domain)}
        </Select.Option>
      ))}
    </Select>
  )
}
