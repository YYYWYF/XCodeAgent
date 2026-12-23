import assert from 'node:assert/strict'
import { useState } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { developmentServiceStatus, useDevelopmentPreview } from '../src/renderer/src/components/AiChatPanel/hooks/useDevelopmentPreview'
import BrowserPreviewPanel from '../src/renderer/src/components/BrowserPreviewPanel/BrowserPreviewPanel'
import type { ServiceStatusControl } from '../src/renderer/src/components/BrowserPreviewPanel/ServiceStatusDrawer'
import type { ApplicationConfig } from '../src/renderer/src/typings'
import type { PreviewServiceState } from '../src/renderer/src/service/previewRuntime'

/** 使用同一份快照验证开发按钮与预览面板，不实际启动工程。 */
function service(frontend: PreviewServiceState['status'], backend: PreviewServiceState['status']): ServiceStatusControl {
  return {
    open: false, busy: false, error: '', blockedReason: '',
    setOpen: () => {}, onRestart: () => {}, onStop: () => {}, onDiagnose: () => {},
    snapshot: { status: 'completed', runtime: {
      status: frontend === 'running' || backend === 'running' ? 'running' : frontend,
      attemptId: 'test', frontend: { status: frontend, url: 'http://localhost:4200' }, backend: { status: backend }
    } }
  }
}

const idle = service('stopped', 'stopped')
const starting = service('starting', 'running')
const ready = service('running', 'skipped')
const failed = service('stopped', 'failed')
const backendOnly = service('stopped', 'running')
assert.equal(developmentServiceStatus(idle), 'idle')
assert.equal(developmentServiceStatus(starting), 'starting')
assert.equal(developmentServiceStatus(failed), 'failed')
assert.equal(developmentServiceStatus(ready), 'running')
assert.equal(developmentServiceStatus(backendOnly), 'partial')
assert.equal(developmentServiceStatus(service('running', 'stopped')), 'partial')
assert.equal(developmentServiceStatus({ ...idle, snapshot: undefined }), 'checking')
assert.equal(developmentServiceStatus({ ...idle, snapshot: undefined, error: '断线' }), 'unavailable')

/** 预览地址必须取自当前服务，后台单独运行不能沿用历史端口。 */
function panel(control: ServiceStatusControl): string {
  return renderToStaticMarkup(<BrowserPreviewPanel
    application={{ name: '测试', menus: { items: [] }, pages: [] } as unknown as ApplicationConfig}
    serviceControl={control} onOpenPreviewService={() => {}} selectedPagePath="/records"
    previewBaseUrl="http://localhost:3000" />)
}
assert.match(panel(ready), /src="http:\/\/localhost:4200\/records"/)
for (const state of [idle, failed, backendOnly, starting, { ...ready, busy: true, busyLaunchLabel: '重启服务' as const }]) {
  assert.doesNotMatch(panel(state), /<iframe|localhost:3000/)
}

let preview: ReturnType<typeof useDevelopmentPreview>
let launches = 0
const events: string[] = []
/** 挂载真实入口，记录抽屉状态、用户启动次数与工作台跳转。 */
function Harness({ control, scope = 'app:records' }: { control: ServiceStatusControl; scope?: string }) {
  const [open, setOpen] = useState(false)
  preview = useDevelopmentPreview({ ...control, open, setOpen, onRestart: () => { launches++ } },
    scope, (path) => events.push(path), () => events.push('提示'))
  return null
}

let root: ReactTestRenderer
/** 模拟原服务订阅的各次回执。 */
function update(control: ServiceStatusControl, scope?: string): void {
  act(() => root.update(<Harness control={control} scope={scope} />))
}
act(() => { root = create(<Harness control={idle} />) })
act(() => preview.previewPage('/records'))
assert.equal(preview!.drawer.open, true)
assert.equal(launches, 0)
act(() => preview.drawer.setOpen(false))
update(ready)
assert.deepEqual(events, [], '取消后不跳转')
act(() => preview.previewPage('/records'))
assert.deepEqual(events.splice(0), ['/records'])

update(backendOnly)
act(() => preview.previewPage('/orders'))
act(() => preview.drawer.onRestart())
update(starting)
update(failed)
assert.equal(preview!.drawer.open, true)
assert.deepEqual(events, [])
act(() => preview.drawer.onRestart())
update(starting)
update(ready)
update(ready)
assert.equal(launches, 2)
assert.equal(preview!.drawer.open, false)
assert.deepEqual(events.splice(0), ['/orders'], '失败重试成功仅定位一次')

update(idle)
act(() => preview.showService('manage'))
act(() => preview.drawer.onRestart())
update(starting)
update(ready)
assert.equal(preview!.drawer.open, true)
assert.deepEqual(events.splice(0), ['提示'], '顶部启动只提示，保留维护抽屉')
act(() => preview.drawer.setOpen(false))
update(idle)
act(() => preview.showService('preview'))
act(() => preview.drawer.onRestart())
update(starting)
update(ready)
assert.equal(preview!.drawer.open, false)
assert.deepEqual(events, [], '空态启动由预览面板加载选中页面')

update(starting)
act(() => preview.previewPage('/records'))
act(() => preview.drawer.setOpen(false))
update(ready, 'app:other')
assert.deepEqual(events, [], '切走后不抢回焦点')
act(() => root.unmount())
