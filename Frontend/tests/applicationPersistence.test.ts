import assert from 'node:assert/strict'
import { test } from 'node:test'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { buildApplicationSchema } from '../src/renderer/src/components/Welcome/utils'
import { initialApplicationDraft } from '../src/renderer/src/components/Welcome/constants'
import { assertCurrentApplicationSchema } from '../src/main/managedWorkspace'
import { saveApplication } from '../src/renderer/src/components/Welcome/applicationService'
import { saveWorkspaceApplicationConfig } from '../src/renderer/src/service/applicationStorage'
import type { ApplicationConfig, ApplicationDraft, ApplicationLifecycle } from '../src/renderer/src/typings'

/** 构造当前版本新建应用，并使用无真实含义的测试凭据。 */
function schema(login: boolean, authorization: boolean) {
  const draft = structuredClone(initialApplicationDraft) as ApplicationDraft
  draft.auth.enable = login
  Object.assign(draft.auth.yht, { clientId: 'test-client', privateKey: 'test-private', publicKey: 'test-public', centerPublicKey: 'test-center' })
  draft.authorization.enabled = authorization
  draft.authorization.initialAdministratorSubjects = authorization ? ['00123456/张三'] : []
  return buildApplicationSchema(draft)
}

for (const [login, authorization] of [[false, false], [true, false], [true, true]]) {
  test(`新建配置同时满足 Electron 和 Python 当前合同：login=${login},authorization=${authorization}`, () => {
    const current = schema(login, authorization)
    assert.doesNotThrow(() => assertCurrentApplicationSchema(current as unknown as Record<string, unknown>))
    const backend = path.resolve(process.cwd(), '../Backend')
    const result = spawnSync(path.join(backend, '.venv/bin/python'), ['-c', 'import json,sys; from app.services.application_config.schema import validate_application_configuration; validate_application_configuration(json.load(sys.stdin))'], {
      cwd: backend, input: JSON.stringify(current), encoding: 'utf8'
    })
    assert.equal(result.status, 0, result.stderr)
  })
}

test('普通保存以磁盘受管字段和技术配置为准，不回退修订、权限、工程类型与数据源', async () => {
  const originalWindow = globalThis.window
  const stale = schema(false, false)
  const disk = {
    ...schema(true, true),
    engineering: { type: 'frontend' as const, backendSourceId: 'ext-main', backendUrl: 'http://localhost:9000' },
    runiu: { enabled: true },
    datasource: { ...schema(true, true).datasource, db: { useBuiltin: true } },
    configRevision: 5
  }
  let written: unknown
  Object.assign(globalThis, { window: { devAgentStudio: { workspace: {
    readApplication: async () => ({ application: disk }),
    writeApplication: async (payload: { application: unknown }) => { written = payload.application; return { application: payload.application } }
  } } } })
  try {
    const saved = await saveWorkspaceApplicationConfig('/tmp/new-config', stale)
    assert.equal(saved.configRevision, 5)
    assert.deepEqual(saved.auth, disk.auth)
    assert.deepEqual(saved.authorization, disk.authorization)
    assert.deepEqual(saved.engineering, disk.engineering)
    assert.deepEqual(saved.runiu, disk.runiu)
    assert.deepEqual(saved.datasource, disk.datasource)
    assert.ok(written)

    // 磁盘为默认前后端（无 engineering 字段）时，旧内存里残留的 engineering 不得被写回。
    const { engineering: _removed, ...fullstackDisk } = disk
    let fullstackWritten: Record<string, unknown> | undefined
    Object.assign(globalThis, { window: { devAgentStudio: { workspace: {
      readApplication: async () => ({ application: fullstackDisk }),
      writeApplication: async (payload: { application: Record<string, unknown> }) => {
        fullstackWritten = payload.application
        return { application: payload.application }
      }
    } } } })
    const savedFullstack = await saveWorkspaceApplicationConfig('/tmp/new-config', {
      ...stale,
      engineering: { type: 'frontend', backendSourceId: 'ext-main', backendUrl: 'http://localhost:9000' }
    })
    assert.equal('engineering' in (fullstackWritten ?? {}), false)
    assert.equal(savedFullstack.engineering, undefined)
  } finally {
    Object.assign(globalThis, { window: originalWindow })
  }
})

test('分支恢复写回显式保留 configRevision', async () => {
  const originalWindow = globalThis.window
  const current = schema(false, false)
  let preserveConfigRevision = false
  Object.assign(globalThis, { window: { devAgentStudio: { workspace: {
    readApplication: async () => ({ application: current }),
    writeApplication: async (payload: {
      application: typeof current
      preserveConfigRevision?: boolean
    }) => {
      preserveConfigRevision = payload.preserveConfigRevision === true
      return { application: payload.application }
    }
  } } } })
  try {
    await saveWorkspaceApplicationConfig('/tmp/branch-recovery', current, {
      preserveConfigRevision: true
    })
    assert.equal(preserveConfigRevision, true)
  } finally {
    Object.assign(globalThis, { window: originalWindow })
  }
})

test('已有工作区读取失败必须中止 saveApplication，不能以旧内存写盘', async () => {
  const originalWindow = globalThis.window
  let writes = 0
  Object.assign(globalThis, { window: { devAgentStudio: { workspace: {
    readApplication: async () => { throw new Error('invalid disk') },
    writeApplication: async () => { writes++; throw new Error('unexpected write') }
  } } } })
  try {
    await assert.rejects(saveApplication({ ...schema(false, false), workspaceRoot: '/tmp/existing-config' } as ApplicationConfig), /读取失败，已中止保存/)
    assert.equal(writes, 0)
  } finally {
    Object.assign(globalThis, { window: originalWindow })
  }
})

test('分支 lifecycle 保存时排除实时目录错误，内存展示不受影响', async () => {
  const originalWindow = globalThis.window
  const current = schema(false, false)
  const lifecycle: ApplicationLifecycle = {
    application: { id: 'catalog', name: '目录测试' }, updatedAt: '', revision: 1,
    activeExecutions: {},
    developmentArtifacts: { pages: {}, entities: {}, endpoints: {}, catalogError: '本机目录读取失败' }
  }
  current.branches = [{ name: 'v1_0', createdAt: 1, lifecycle }]
  let written: typeof current | undefined
  Object.assign(globalThis, { window: { devAgentStudio: { workspace: {
    readApplication: async () => ({ application: current }),
    writeApplication: async (payload: { application: typeof current }) => {
      written = payload.application
      return { application: payload.application }
    }
  } } } })
  try {
    await saveWorkspaceApplicationConfig('/tmp/catalog-projection', current)
    assert.ok(written)
    const saved = written.branches?.[0].lifecycle
    assert.equal('catalogError' in saved!.developmentArtifacts!, false)
    assert.equal(lifecycle.developmentArtifacts?.catalogError, '本机目录读取失败')
    assert.equal(saved?.revision, lifecycle.revision)
    assert.deepEqual(saved?.activeExecutions, lifecycle.activeExecutions)
  } finally {
    Object.assign(globalThis, { window: originalWindow })
  }
})
