import { ArrowUpOutlined, CodeOutlined, FolderOpenOutlined, RightOutlined } from '@ant-design/icons'
import { useId, useState, type ReactElement } from 'react'
import type { PageArtifactOverview } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import './PageArtifactFiles.less'

/** 文件模块默认收起，展开状态仅在当前页面内存中保留，文件点击沿原代码面板定位。 */
export default function PageArtifactFiles({ files, error, onShowFiles }: {
  files: PageArtifactOverview['files']
  error?: string
  onShowFiles: (path?: string) => void
}): ReactElement {
  const [expanded, setExpanded] = useState(false)
  const contentId = useId()
  return (
    <section aria-label="关联文件">
      <div className={cx('page-artifact-section-heading')}>
        <h3>
          <button type="button" className={cx('page-artifact-files-toggle')}
            aria-label={expanded ? '收起关联文件' : '展开关联文件'}
            aria-expanded={expanded} aria-controls={contentId}
            onClick={() => setExpanded((current) => !current)}>
            <FolderOpenOutlined className={cx('page-artifact-section-icon')} aria-hidden="true" />
            关联文件
            {!error && files.length > 0 && <small>{files.length}</small>}
            <RightOutlined className={cx('page-artifact-files-chevron')} rotate={expanded ? 90 : 0} aria-hidden="true" />
          </button>
        </h3>
        <button className={cx('page-artifact-text-link')} type="button" onClick={() => onShowFiles()}>
          浏览代码 <ArrowUpOutlined />
        </button>
      </div>
      <div id={contentId} hidden={!expanded}>
        {expanded && (error ? (
          <p className={cx('page-artifact-empty')}>任务来源读取失败，无法确认关联文件。</p>
        ) : files.length ? (
          <>
            <ul className={cx('page-artifact-files')}>
              {files.map((file) => (
                <li key={file.path}>
                  <button type="button" className={cx('page-artifact-file-link')}
                    aria-label={`查看文件：${file.path}`} title={file.path}
                    onClick={() => onShowFiles(file.path)}>
                    <CodeOutlined className={cx('page-artifact-file-icon')} aria-hidden="true" />
                    <span className={cx('page-artifact-file-copy')}>
                      <strong>{file.path.split('/').pop()}</strong>
                      <small>{file.path}</small>
                    </span>
                    <ArrowUpOutlined className={cx('page-artifact-file-open')} aria-hidden="true" />
                  </button>
                </li>
              ))}
            </ul>
            <p className={cx('page-artifact-caption')}>仅展示任务已声明且工作区内实际存在的文件。</p>
          </>
        ) : (
          <p className={cx('page-artifact-empty')}>暂无已登记且存在的关联文件。</p>
        ))}
      </div>
    </section>
  )
}
