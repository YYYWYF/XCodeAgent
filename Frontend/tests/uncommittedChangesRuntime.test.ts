import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { inspectAllVersionControl } from '../src/renderer/src/service/versionControl'
import { UncommittedChangesContext } from '../src/renderer/src/context/uncommittedChangesState'
import { useCommitBeforeSend } from '../src/renderer/src/components/AiChatPanel/components/MilestoneCommitReminder/useCommitBeforeSend'
import { useMilestoneCommit } from '../src/renderer/src/components/AiChatPanel/components/MilestoneCommitReminder/useMilestoneCommit'
import {
  useUncommittedChangesStore,
  type UncommittedChangesStore
} from '../src/renderer/src/hooks/useUncommittedChangesStore'

type GitRequest = {
  workspace: string
  inspectionSource?: string
  release: (count: number, failed?: boolean) => void
}
type GitHarness = {
  requests: GitRequest[]
  focus: () => void
  state: () => UncommittedChangesStore
  update: (workspace: string, revision: string) => void
}

/** 等待官方 AG-UI 客户端消费完已交付的事件，不用定时重试模拟生产刷新。 */
async function settle(): Promise<void> {
  await act(async () => {
    await new Promise<void>((resolve) => setImmediate(resolve))
  })
}

/** 挂载真实 Hook 和官方 AG-UI 客户端，以受控流重现焦点风暴、慢请求和工作区切换。 */
async function withGitHarness(run: (harness: GitHarness) => Promise<void>): Promise<void> {
  const originalWindow = globalThis.window
  const originalFetch = globalThis.fetch
  const target = new EventTarget()
  Object.assign(target, { devAgentStudio: { agentBaseUrl: 'http://git-status.test' } })
  Object.defineProperty(globalThis, 'window', { configurable: true, value: target })
  const requests: GitRequest[] = []
  let state!: UncommittedChangesStore
  let root: ReactTestRenderer | undefined
  /** 只观察公开 Hook 的角标状态，不替换其刷新实现。 */
  function Probe({ workspace, revision }: { workspace: string; revision: string }): null {
    state = useUncommittedChangesStore(workspace, revision)
    return null
  }
  globalThis.fetch = async (_url, init) => {
    const payload = JSON.parse(String(init?.body))
    const { workspaceRoot, action, inspectionSource } = payload.forwardedProps.versionControl
    assert.equal(action, 'inspect_all')
    return new Promise<Response>((resolve) => {
      requests.push({
        workspace: workspaceRoot,
        inspectionSource,
        /** 交付完整标准流；失败同样正常结束，验证不会触发无条件重试。 */
        release: (count, failed = false): void => {
          const paths = Array.from({ length: count }, (_, index) => `src/file-${index}.ts`)
          const snapshot = {
            workspaceRoot,
            repositoryRoot: workspaceRoot,
            branch: 'main',
            head: 'a'.repeat(40),
            headMessage: 'baseline',
            fingerprint: 'b'.repeat(64),
            dirty: count > 0,
            hasStagedChanges: false,
            files: [],
            requestedPaths: paths,
            eligiblePaths: paths,
            codePaths: paths,
            unavailablePaths: []
          }
          const value = {
            schemaVersion: 1,
            runId: payload.runId,
            threadId: payload.threadId,
            action,
            status: failed ? 'failed' : 'completed',
            snapshot,
            error: failed ? { message: 'Git 暂时不可用' } : undefined
          }
          const events = [
            { type: 'RUN_STARTED', runId: payload.runId, threadId: payload.threadId },
            { type: 'CUSTOM', name: 'version-control', value },
            { type: 'STATE_SNAPSHOT', snapshot: { versionControl: value } },
            {
              type: 'RUN_FINISHED',
              runId: payload.runId,
              threadId: payload.threadId,
              result: { versionControl: value }
            }
          ]
          resolve(
            new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
              headers: { 'Content-Type': 'text/event-stream' }
            })
          )
        }
      })
    })
  }
  try {
    await act(async () => {
      root = create(createElement(Probe, { workspace: '/workspace/a', revision: '1' }))
    })
    await run({
      requests,
      state: () => state,
      focus: () => {
        target.dispatchEvent(new Event('focus'))
      },
      update: (workspace, revision) => {
        root!.update(createElement(Probe, { workspace, revision }))
      }
    })
  } finally {
    await act(async () => {
      root?.unmount()
      requests.forEach((request) => request.release(0))
    })
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: originalWindow })
  }
}

test('打开工作台时角标和发送前预读均标记自动刷新，主动审阅和模板提交仍保留错误', async () => {
  await withGitHarness(async ({ requests, state }) => {
    let gate!: ReturnType<typeof useCommitBeforeSend>
    let root: ReactTestRenderer | undefined
    /** 挂载聊天区实际使用的发送前检查，复现打开应用时的第二条读取路径。 */
    function ChatProbe(): null {
      gate = useCommitBeforeSend('/workspace/a', 'a:commit-before-send', '保存当前改动')
      return null
    }
    /** 模板提交共用同一个 Hook，但其初始化错误必须保留。 */
    function TemplateProbe(): null {
      useMilestoneCommit('/workspace/a', 'template-init', '初始化应用工程')
      return null
    }
    try {
      await act(async () => {
        root = create(createElement(UncommittedChangesContext.Provider, { value: state() }, createElement(ChatProbe)))
      })
      assert.deepEqual(requests.map((r) => r.inspectionSource), [
        'uncommitted_auto_refresh',
        'uncommitted_auto_refresh'
      ])
      requests.forEach((request) => request.release(0, true))
      await settle()
      assert.equal(gate.commit.inspectError, 'Git 暂时不可用')
      await act(async () => gate.handleReview())
      assert.equal(requests[2].inspectionSource, undefined)
      requests[2].release(0, true)
      await settle()
      await act(async () => {
        root!.update(createElement(UncommittedChangesContext.Provider, { value: state() }, createElement(TemplateProbe)))
      })
      assert.equal(requests[3].inspectionSource, undefined)
      requests[3].release(0, true)
      await settle()
    } finally {
      await act(async () => root?.unmount())
    }
  })
})

test('普通全量检查不带角标自动刷新标识，Git 失败仍抛给调用方', async () => {
  await withGitHarness(async (harness) => {
    harness.requests[0].release(0, true)
    await settle()
    const ordinary = inspectAllVersionControl('/workspace/a')
    await settle()
    assert.equal(harness.requests[1].inspectionSource, undefined)
    harness.requests[1].release(0, true)
    await assert.rejects(ordinary, /Git 暂时不可用/)
  })
})

test('Git 角标不因控制台归还焦点循环请求，显式并发刷新共用一次读取', async () => {
  await withGitHarness(async (harness) => {
    assert.equal(harness.requests.length, 1)
    const first = harness.state().refresh()
    assert.equal(harness.state().refresh(), first)
    for (let index = 0; index < 30; index++) harness.focus()
    assert.equal(harness.requests.length, 1)
    harness.requests[0].release(2)
    await settle()
    assert.equal(harness.state().count, 2)
    for (let index = 0; index < 30; index++) harness.focus()
    await settle()
    assert.equal(harness.requests.length, 1)
    const explicit = harness.state().refresh()
    await settle()
    assert.equal(harness.requests.length, 2)
    assert.equal(harness.requests[0].inspectionSource, 'uncommitted_auto_refresh')
    assert.equal(harness.requests[1].inspectionSource, undefined)
    harness.requests[1].release(0)
    await act(async () => {
      await explicit
    })
    assert.equal(harness.state().count, 0)
  })
})

test('Git 读取期间多次构建变化只补读最新状态，仍能更新角标', async () => {
  await withGitHarness(async (harness) => {
    await act(async () => {
      harness.update('/workspace/a', '2')
    })
    await act(async () => {
      harness.update('/workspace/a', '3')
    })
    assert.equal(harness.requests.length, 1)
    harness.requests[0].release(1)
    await settle()
    assert.equal(harness.requests.length, 2)
    assert.equal(harness.requests[1].inspectionSource, 'uncommitted_auto_refresh')
    harness.requests[1].release(4)
    await settle()
    assert.equal(harness.state().count, 4)
    assert.equal(harness.requests.length, 2)
  })
})

test('切换工作区再返回时旧响应不能覆盖角标，返回后重新读取当前现场', async () => {
  await withGitHarness(async (harness) => {
    await act(async () => {
      harness.update('/workspace/b', '1')
    })
    assert.equal(harness.requests.length, 2)
    harness.requests[1].release(3)
    await settle()
    assert.equal(harness.state().count, 3)
    await act(async () => {
      harness.update('/workspace/a', '1')
    })
    assert.equal(harness.state().count, 0)
    harness.requests[0].release(99)
    await settle()
    assert.equal(harness.state().count, 0)
    assert.equal(harness.requests.length, 3)
    harness.requests[2].release(2)
    await settle()
    assert.equal(harness.state().count, 2)
  })
})

test('Git 读取失败后不会因聚焦自动重试，显式刷新仍可恢复', async () => {
  await withGitHarness(async (harness) => {
    harness.requests[0].release(0, true)
    await settle()
    harness.focus()
    await settle()
    assert.equal(harness.requests.length, 1)
    const explicit = harness.state().refresh()
    await settle()
    harness.requests[1].release(5)
    await act(async () => {
      await explicit
    })
    assert.equal(harness.state().count, 5)
  })
})
