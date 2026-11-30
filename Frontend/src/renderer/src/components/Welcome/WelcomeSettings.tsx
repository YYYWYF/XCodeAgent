import { FileTextOutlined, SettingOutlined } from '@ant-design/icons'
import { Button, Drawer, Dropdown } from 'antd'
import { useState } from 'react'
import type { ReactElement } from 'react'
import { cx } from '../../utils'
import AgentFilesPage from '../AgentFilesPage/AgentFilesPage'

/** 从欢迎页打开当前环境共享的核心文件。 */
export default function WelcomeSettings({ theme }: { theme: 'light' | 'dark' }): ReactElement {
  const [filesOpen, setFilesOpen] = useState(false)

  // 抽屉的遮罩、Esc 和编辑器关闭按钮共用关闭动作。
  const closeFiles = (): void => setFilesOpen(false)

  return (
    <>
      <Dropdown
        trigger={['click']}
        placement="bottomRight"
        overlayClassName={cx('welcome-settings-dropdown', theme)}
        menu={{
          items: [{ key: 'coreFiles', icon: <FileTextOutlined />, label: '核心文件' }],
          onClick: () => setFilesOpen(true)
        }}
      >
        <Button
          aria-haspopup="menu"
          aria-label="设置"
          icon={<SettingOutlined />}
          title="设置"
          type="text"
        />
      </Dropdown>
      <Drawer
        className={cx('agent-files-drawer')}
        closable={false}
        destroyOnClose
        onClose={closeFiles}
        open={filesOpen}
        placement="right"
        width="min(720px, 100vw)"
      >
        <AgentFilesPage onClose={closeFiles} />
      </Drawer>
    </>
  )
}
