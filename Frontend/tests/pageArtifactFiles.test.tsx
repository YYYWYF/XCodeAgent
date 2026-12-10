import assert from 'node:assert/strict'
import { test } from 'node:test'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import PageArtifactFiles from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactFiles'
import SourcePanel from '../src/renderer/src/components/AiChatPanel/components/SourcePanel'
import { installRendererDom } from './rendererDomHarness'

test('关联文件默认隐藏，展开后文件链接传入完整路径，收起不影响浏览代码入口', async () => {
  const restore = installRendererDom()
  const opened: Array<string | undefined> = []
  const files = [
    { path: 'frontend/src/pages/ArticleQuery/index.tsx', taskIds: ['page'] },
    { path: 'backend/src/main/java/com/example/ArticleQueryController.java', taskIds: ['api'] }
  ]
  const props = { files, onShowFiles: (path?: string): void => { opened.push(path) } }
  let mounted: ReactTestRenderer | undefined
  try {
    await act(async () => { mounted = create(<PageArtifactFiles {...props} />) })
    assert.equal(mounted!.root.findByProps({ 'aria-label': '展开关联文件' }).props['aria-expanded'], false)
    assert.equal(mounted!.root.findAllByProps({ title: files[0].path }).length, 0)
    await act(async () => mounted!.root.findByProps({ 'aria-label': '展开关联文件' }).props.onClick())
    await act(async () => mounted!.root.findByProps({ title: files[1].path }).props.onClick())
    assert.deepEqual(opened, [files[1].path])
    await act(async () => mounted!.update(<PageArtifactFiles {...props} files={[...files]} />))
    assert.equal(mounted!.root.findByProps({ 'aria-label': '收起关联文件' }).props['aria-expanded'], true)
    await act(async () => mounted!.root.findByProps({ 'aria-label': '收起关联文件' }).props.onClick())
    assert.equal(mounted!.root.findAllByProps({ title: files[1].path }).length, 0)
    await act(async () => {
      mounted!.root.findAllByType('button').find((button) => button.props['aria-label'] === undefined)!.props.onClick()
    })
    assert.deepEqual(opened, [files[1].path, undefined])
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})

test('链接的深层工程文件未在初始目录树中时仍能直接读取正文', async () => {
  const restore = installRendererDom()
  const originalFetch = globalThis.fetch
  const target = 'backend/src/main/java/com/example/ArticleQueryController.java'
  const readPaths: string[] = []
  let mounted: ReactTestRenderer | undefined
  // Typography 的尺寸观察需要真实 DOM；本测试只验证文件导航及原工具请求。
  Reflect.deleteProperty(globalThis, 'Element')
  try {
    globalThis.fetch = async (url, init) => {
      const request = JSON.parse(String(init?.body)) as { path: string }
      if (String(url).endsWith('/tools/workspace/tree')) {
        return Response.json({ tree: { path: '.', name: '.', kind: 'directory', children: [
          { path: 'backend', name: 'backend', kind: 'directory' }
        ] } })
      }
      assert.ok(String(url).endsWith('/tools/file/read'), String(url))
      readPaths.push(request.path)
      return Response.json({ tool: 'file.read', path: target, content: 'class ArticleQueryController {}',
        start_line: 1, end_line: 1, total_lines: 1, truncated: false })
    }
    await act(async () => { mounted = create(<SourcePanel workspaceRoot="/workspace" initialFilePath={target} />) })
    assert.deepEqual(readPaths, [target])
    assert.ok(JSON.stringify(mounted!.toJSON()).includes('ArticleQueryController'))
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /未选择文件|选择左侧目录树中的文件查看内容/)
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restore()
  }
})
