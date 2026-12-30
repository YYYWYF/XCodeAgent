import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { createHash } from 'node:crypto'
import { test } from 'node:test'
import {
  endpointDesignDocumentExists,
  endpointDesignJsonPath,
  endpointDesignDocumentStatus
} from '../src/main/planningArtifactStatus'
import { readWorkbenchPlanningArtifacts } from '../src/main/workbenchPlanningArtifacts'

/** 验证中文接口、大小写和分隔符不冲突，且固定摘要与后端一致并可用于 Windows 文件名。 */
test('endpoint 文件路径保留完整复合身份且长度固定', () => {
  const contract = 'family_account_record_contract'
  const identities: [string, string][] = [
    ...['查询家庭账目记录', '记录家庭支出', '编辑账目记录', '删除账目记录']
      .map((name): [string, string] => [contract, `${contract}.${name}`]),
    ['a--b', 'c'], ['a', 'b--c'], ['API', 'list'], ['api', 'list'],
    ['a/b', 'c'], ['a:b', 'c'], ['长'.repeat(256), '接口'.repeat(128)]
  ]
  const names = identities.map(([contractId, endpointId]) =>
    path.basename(endpointDesignJsonPath('家庭账目 workspace', contractId, endpointId)))
  assert.equal(new Set(names).size, identities.length)
  assert.equal(names[0], 'endpoint--8533e0d4c4ff8643055b4cc680e9a033094a15ad817e231583b83fb9496a1c7d.json')
  for (const name of names) assert.match(name, /^endpoint--[a-f0-9]{64}\.json$/)
})

/** 创建完整当前正式规划，再替换单项状态以复现修订期间的工作台读取。 */
async function writeWorkbenchPlans(workspaceRoot: string, addNotice = false): Promise<void> {
  const prd = '# 页面规划\r\n## 页面 `help` 帮助页\r\n说明' +
    (addNotice ? '\r\n## 页面 `notice` 公告页\r\n公告说明' : '')
  const stamp = { sourceSha256: createHash('sha256').update(prd).digest('hex'), confirmation_status: 'confirmed' }
  const pages = [{ pageId: 'help', path: '/page/help', sourceRef: 'L2-L3' }]
  if (addNotice) {
    pages.push({ pageId: 'notice', path: '/page/notice', sourceRef: 'L4-L5' })
  }
  const technicalMarkdown = [
    '## 实体', '| 标识 | 名称 | 说明 |', '| --- | --- | --- |', '| article | 文章 | 帮助说明 |',
    '## 接口分组', '| 标识 | 名称 |', '| --- | --- |', '| articles | 帮助 |',
    '## 接口 articles', '| 接口 | 名称 | 说明 |', '| --- | --- | --- |', '| list | 列表 | 获取文章 |'
  ].join('\n')
  const artifacts = {
    'specs/product.md': prd,
    'specs/product.json': JSON.stringify({ ...stamp, pages }),
    'plans/technical-plan.md': technicalMarkdown,
    'plans/technical-plan.json': JSON.stringify({
      artifact_type: 'technical-plan', confirmation_status: 'confirmed',
      sourceSha256: createHash('sha256').update(technicalMarkdown).digest('hex'),
      pages: [{ pageId: 'help' }], entities: [{ id: 'article' }],
      api_contracts: [{ id: 'articles', endpoints: [
        { id: 'list', path: '/articles' }
      ] }]
    })
  }
  for (const [relativePath, content] of Object.entries(artifacts)) {
    const target = path.join(workspaceRoot, '.devagentstudio', relativePath)
    await fs.mkdir(path.dirname(target), { recursive: true })
    await fs.writeFile(target, content)
  }
}

/** 验证目录读取当前技术草稿，确认前保留正式版本，只有 plans 的应用继续走原读取。 */
test('技术草稿优先用于目录浏览，确认后读取正式计划', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const formalPath = path.join(workspaceRoot, '.devagentstudio/plans/technical-plan.json')
    const draftPath = path.join(workspaceRoot, '.devagentstudio/drafts/plans/technical-plan.json')
    const formalSource = formalPath.replace(/\.json$/, '.md')
    const draftSource = draftPath.replace(/\.json$/, '.md')
    const original = await fs.readFile(formalPath, 'utf8')
    const markdown = (await fs.readFile(formalSource, 'utf8')).replace('| article |', '| revised_article |')
    const expected = [{ id: 'revised_article', name: '文章', description: '帮助说明' }]
    const draft = {
      ...JSON.parse(original), confirmation_status: 'pending_user_confirmation', entities: [{ id: 'revised_article' }],
      sourceSha256: createHash('sha256').update(markdown).digest('hex')
    }
    const formalBeforeDraft = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.equal((formalBeforeDraft.technicalPlan?.entities as { id: string }[])[0].id, 'article')
    await fs.mkdir(path.dirname(draftPath), { recursive: true })
    await fs.writeFile(draftSource, markdown)
    assert.equal((await readWorkbenchPlanningArtifacts(workspaceRoot)).technicalPlan, undefined)
    await fs.writeFile(draftPath, JSON.stringify(draft))
    const pending = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(pending.technicalPlan?.entities, expected)
    assert.deepEqual(pending.invalid, ['drafts/plans/technical-plan.json'])
    assert.deepEqual(pending.catalogIssues, [])
    assert.equal(await fs.readFile(formalPath, 'utf8'), original)
    // 首次生成只有草稿时也可正常浏览，不能报告正式计划缺失。
    await fs.rename(formalPath, `${formalPath}.test-backup`)
    const initial = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(initial.technicalPlan?.entities, expected)
    assert.deepEqual(initial.missing, [])
    await fs.writeFile(draftPath, JSON.stringify({ ...draft, confirmation_status: 'confirmed' }))
    const invalidDraft = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.equal(invalidDraft.technicalPlan, undefined)
    assert.deepEqual(invalidDraft.catalogIssues, [{ source: 'technical', reason: 'invalid' }])
    await fs.rename(draftPath, formalPath)
    await fs.rename(draftSource, formalSource)
    const confirmed = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(confirmed.technicalPlan?.entities, expected)
    assert.deepEqual(confirmed.invalid, [])
    assert.deepEqual(confirmed.catalogIssues, [])
  })
})

/** 验证技术规划待确认时页面、接口、实体均可浏览，但正式准入仍被阻止。 */
test('待确认技术规划保留完整接口和实体供目录浏览', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const technicalPath = path.join(workspaceRoot, '.devagentstudio/plans/technical-plan.json')
    const technical = JSON.parse(await fs.readFile(technicalPath, 'utf8'))
    const contracts = [{ id: 'articles', name: '帮助', endpoints: [
      { id: 'list', path: '/articles', name: '列表', summary: '获取文章' }
    ] }]
    technical.confirmation_status = 'pending_user_confirmation'
    await fs.writeFile(technicalPath, JSON.stringify(technical))
    const pending = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(pending.technicalPlan?.api_contracts, contracts)
    assert.deepEqual(pending.technicalPlan?.entities, [{ id: 'article', name: '文章', description: '帮助说明' }])
    assert.equal((pending.productPlan?.pages as unknown[]).length, 1)
    assert.deepEqual(pending.invalid, ['plans/technical-plan.json'])
    assert.deepEqual(pending.catalogIssues, [])
    technical.confirmation_status = 'confirmed'
    await fs.writeFile(technicalPath, JSON.stringify(technical))
    const confirmed = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(confirmed.technicalPlan?.api_contracts, contracts)
    assert.deepEqual(confirmed.invalid, [])
  })
})

test('首个迭代只展示最终有效目录，真实代码删除仍保留清理目标', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const technicalPath = path.join(workspaceRoot, '.devagentstudio/plans/technical-plan.json')
    const productPath = path.join(workspaceRoot, '.devagentstudio/specs/product.json')
    const snapshotPath = path.join(workspaceRoot, '.devagentstudio/development-change-snapshot.json')
    const technical = JSON.parse(await fs.readFile(technicalPath, 'utf8'))
    technical.entities.push({ id: 'draft_only', _change_status: 'deleted' })
    technical.api_contracts.push({ id: 'draft_api', _change_status: 'deleted', endpoints: [
      { id: 'draft_api.get', path: '/draft', _change_status: 'deleted' }
    ] })
    const product = JSON.parse(await fs.readFile(productPath, 'utf8'))
    product.deletedPages = [{ pageId: 'draft_page', name: '撤回页', path: '/draft' }]
    await fs.writeFile(technicalPath, JSON.stringify(technical))
    await fs.writeFile(productPath, JSON.stringify(product))
    await fs.writeFile(snapshotPath, JSON.stringify({ pages: { help: 'added' }, entities: {}, endpoints: {} }))
    const initial = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual((initial.technicalPlan?.entities as Record<string, unknown>[]).map((item) => item.id), ['article'])
    assert.deepEqual((initial.technicalPlan?.api_contracts as Record<string, unknown>[]).map((item) => item.id), ['articles'])
    assert.deepEqual((initial.productPlan?.pages as Record<string, unknown>[]).map((item) => item.pageId), ['help'])

    technical.entities[0]._change_status = 'deleted'
    await fs.writeFile(technicalPath, JSON.stringify(technical))
    await fs.writeFile(snapshotPath, JSON.stringify({
      pages: { help: 'added', draft_page: 'deleted' }, entities: { article: 'deleted' },
      endpoints: { draft_api: { 'draft_api.get': 'deleted' } }
    }))
    const cleanup = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual((cleanup.technicalPlan?.entities as Record<string, unknown>[]).map((item) => item.id), ['article'])
    assert.deepEqual((cleanup.technicalPlan?.api_contracts as Record<string, unknown>[]).map((item) => item.id),
      ['articles', 'draft_api'])
    assert.deepEqual((cleanup.productPlan?.pages as Record<string, unknown>[]).map((item) => item.pageId),
      ['help', 'draft_page'])
  })
})

/** 验证技术规划缺失、损坏或状态未知时，产品目录保持可读，整体准入仍报告该错误。 */
test('技术规划异常不会遮蔽已确认的产品页面，也不会通过正式产物准入', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const technicalPath = path.join(workspaceRoot, '.devagentstudio/plans/technical-plan.json')
    for (const content of [
      JSON.stringify({ artifact_type: 'technical-plan', confirmation_status: 'unknown' }),
      '{invalid-json',
      JSON.stringify({ artifact_type: 'wrong-contract', confirmation_status: 'confirmed' })
    ]) {
      await fs.writeFile(technicalPath, content)
      const result = await readWorkbenchPlanningArtifacts(workspaceRoot)
      assert.deepEqual(result.productPlan?.pages, [{ pageId: 'help', name: '帮助页', path: '/page/help', sourceRef: 'L2-L3' }])
      assert.equal(result.technicalPlan, undefined)
      assert.deepEqual(result.invalid, ['plans/technical-plan.json'])
      assert.deepEqual(result.catalogIssues, [{ source: 'technical', reason: 'invalid' }])
    }
    await fs.rename(technicalPath, `${technicalPath}.test-backup`)
    const missing = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.equal((missing.productPlan?.pages as unknown[]).length, 1)
    assert.deepEqual(missing.missing, ['plans/technical-plan.json'])
    assert.deepEqual(missing.catalogIssues, [{ source: 'technical', reason: 'missing' }])
  })
})

/** 验证缺失数组与合法空数组严格区分，只有后者代表真实没有目录内容。 */
test('损坏的目录数组不能被当成真实空目录', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const technicalPath = path.join(workspaceRoot, '.devagentstudio/plans/technical-plan.json')
    const technical = JSON.parse(await fs.readFile(technicalPath, 'utf8'))
    await fs.writeFile(technicalPath, JSON.stringify({ ...technical, api_contracts: null }))
    const invalid = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.equal(invalid.technicalPlan, undefined)
    assert.deepEqual(invalid.catalogIssues, [{ source: 'technical', reason: 'invalid' }])
    await fs.writeFile(technicalPath, JSON.stringify({ ...technical, pages: [], api_contracts: [], entities: [] }))
    const empty = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(empty.technicalPlan?.api_contracts, [])
    assert.deepEqual(empty.technicalPlan?.entities, [])
    assert.deepEqual(empty.catalogIssues, [])
  })
})

/** 验证待确认产品页仍可浏览但不通过正式准入，技术契约也独立读取。 */
test('产品规划与技术规划独立校验，确认后重新读取最新目录', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const productPath = path.join(workspaceRoot, '.devagentstudio/specs/product.json')
    const product = JSON.parse(await fs.readFile(productPath, 'utf8'))
    await fs.writeFile(productPath, JSON.stringify({ ...product, confirmation_status: 'pending_user_confirmation' }))
    const pending = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(pending.productPlan?.pages, [{ ...product.pages[0], name: '帮助页', path: '/page/help' }])
    assert.equal((pending.technicalPlan?.api_contracts as unknown[]).length, 1)
    assert.deepEqual(pending.invalid, ['specs/product.json'])
    await writeWorkbenchPlans(workspaceRoot, true)
    const confirmed = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.equal((confirmed.productPlan?.pages as unknown[]).length, 2)
    assert.deepEqual(confirmed.missing, [])
    assert.deepEqual(confirmed.invalid, [])
  })
})

/** 下游清理依赖已删除页面的名称和路由，这些内容已从当前 Markdown 中移除。 */
test('工作台保留本轮待删除的页面', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const requirementPath = path.join(workspaceRoot, '.devagentstudio/specs/product.json')
    const spec = JSON.parse(await fs.readFile(requirementPath, 'utf8'))
    const page = { pageId: 'notice', name: '公告页', path: '/page/notice' }
    await fs.writeFile(requirementPath, JSON.stringify({ ...spec, deletedPages: [page] }))
    const result = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual((result.productPlan?.pages as unknown[])[1], { ...page, _change_status: 'deleted' })
    assert.deepEqual(result.invalid, [])
  })
})

/** 页面索引必须指向同一 ID 的二级页面标题，不能误读下一级内容。 */
test('页面目录拒绝标题层级或标识错误的索引', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const specs = path.join(workspaceRoot, '.devagentstudio', 'specs')
    const productPath = path.join(specs, 'product.json')
    const product = JSON.parse(await fs.readFile(productPath, 'utf8'))
    for (const heading of ['### 页面 `help` 帮助页', '## 页面 `other` 帮助页']) {
      const prd = `# 页面规划\n${heading}\n说明`
      const sourceSha256 = createHash('sha256').update(prd).digest('hex')
      await fs.writeFile(path.join(specs, 'product.md'), prd)
      await fs.writeFile(productPath, JSON.stringify({ ...product, sourceSha256 }))
      const result = await readWorkbenchPlanningArtifacts(workspaceRoot)
      assert.equal(result.productPlan, undefined)
      assert.deepEqual(result.catalogIssues, [{ source: 'product', reason: 'invalid' }])
      assert.ok(result.technicalPlan)
    }
  })
})

/** 无页面或同一页面出现多次都不能通过目录校验。 */
test('原文指纹正确也不能接受空白或重复的产品页索引', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const productPath = path.join(workspaceRoot, '.devagentstudio/specs/product.json')
    const product = JSON.parse(await fs.readFile(productPath, 'utf8'))
    for (const pages of [[], [...product.pages, ...product.pages]]) {
      await fs.writeFile(productPath, JSON.stringify({ ...product, pages }))
      const result = await readWorkbenchPlanningArtifacts(workspaceRoot)
      assert.equal(result.productPlan, undefined)
      assert.deepEqual(result.invalid, ['specs/product.json'])
    }
  })
})

/** 外部修改原稿后不得把过期的页面索引当作当前目录。 */
test('原文和索引不一致会阻止产品准入', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    await fs.appendFile(path.join(workspaceRoot, '.devagentstudio/specs/product.md'), '\n已编辑')
    const result = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.equal(result.productPlan, undefined)
    assert.deepEqual(result.invalid, ['specs/product.json'])
    assert.ok(result.technicalPlan)
  })
})

/** 目录对使用的两份规划都核对原文和索引。 */
test('产品和技术目录均校验原文与索引', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const result = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(result.invalid, [])
    for (const plan of [result.productPlan, result.technicalPlan]) {
      assert.ok(plan)
      assert.ok(!('schema_version' in plan) && !('version' in plan))
    }
    await fs.writeFile(path.join(workspaceRoot, '.devagentstudio/plans/technical-plan.md'), '额外文件')
    assert.equal((await readWorkbenchPlanningArtifacts(workspaceRoot)).technicalPlan, undefined)
    await fs.writeFile(path.join(workspaceRoot, '.devagentstudio/plans/technical-plan.json'), '{}')
    const changed = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.equal(changed.technicalPlan, undefined)
    assert.deepEqual(changed.catalogIssues, [{ source: 'technical', reason: 'invalid' }])
    assert.ok(changed.productPlan)
  })
})

/** 创建隔离工作区并在用例结束后清理。 */
async function withTemporaryWorkspace(
  run: (workspaceRoot: string) => Promise<void>
): Promise<void> {
  const workspaceRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'devagentstudio-endpoint-status-'))
  try {
    await run(workspaceRoot)
  } finally {
    await fs.rm(workspaceRoot, { force: true, recursive: true })
  }
}

/** 验证 TechnicalPlan 中声明 endpoint 但没有独立文档时仍保持待设计。 */
test('没有 endpoint JSON 时接口保持待设计', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    assert.equal(
      await endpointDesignDocumentExists(workspaceRoot, 'employee-api', 'employee.list'),
      false
    )
  })
})

/** 验证空文件不属于已产出的有效 endpoint 设计文档。 */
test('空 endpoint JSON 不会标记为已设计', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    const documentPath = endpointDesignJsonPath(
      workspaceRoot,
      'employee-api',
      'employee.list'
    )
    await fs.mkdir(path.dirname(documentPath), { recursive: true })
    await fs.writeFile(documentPath, '   \n', 'utf8')

    assert.equal(
      await endpointDesignDocumentExists(workspaceRoot, 'employee-api', 'employee.list'),
      false
    )
  })
})

/** 验证只有当前版 JSON 与 TechnicalPlan 指纹一致时才标记为已设计。 */
test('当前版 endpoint JSON 和指纹有效时接口标记为已设计', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeCurrentEndpointDesign(workspaceRoot)

    assert.equal(
      await endpointDesignDocumentExists(workspaceRoot, 'employee-api', 'employee.list'),
      true
    )
  })
})

/** 验证旧正式产物明确要求重新配置。 */
test('v4 endpoint 产物需重新配置', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeCurrentEndpointDesign(workspaceRoot, { schemaVersion: 'endpoint-field-mapping.v4' })
    const status = await endpointDesignDocumentStatus(workspaceRoot, 'employee-api', 'employee.list')
    assert.equal(status.status, 'stale')
    assert.match(status.reason, /重新配置/)
  })
})


/** 只有整份规划指纹变化时不判定映射失效，也不直接授予通过状态。 */
test('技术规划排版或内容变化时等待接口前置检查', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeCurrentEndpointDesign(workspaceRoot)
    const technicalPlanPath = path.join(
      workspaceRoot,
      '.devagentstudio',
      'plans',
      'technical-plan.json'
    )
    for (const revision of [1, 2]) {
      await fs.writeFile(technicalPlanPath, JSON.stringify({ revision, artifact_type: 'technical-plan' }, null, 2))
      const status = await endpointDesignDocumentStatus(workspaceRoot, 'employee-api', 'employee.list')
      assert.equal(status.status, 'awaiting_check')
      assert.equal(status.designed, false)
      assert.doesNotMatch(status.reason, /失效|重新配置/)
    }
  })
})

/** 验证无效 JSON 会被识别为 stale。 */
test('endpoint JSON 结构不完整时需重新设计', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    const jsonPath = endpointDesignJsonPath(
      workspaceRoot,
      'employee-api',
      'employee.list'
    )
    await fs.mkdir(path.dirname(jsonPath), { recursive: true })
    await fs.writeFile(jsonPath, '{"status":"confirmed"}\n', 'utf8')

    const status = await endpointDesignDocumentStatus(workspaceRoot, 'employee-api', 'employee.list')
    assert.equal(status.status, 'stale')
    assert.equal(status.designed, false)
    assert.equal(await endpointDesignDocumentExists(workspaceRoot, 'employee-api', 'employee.list'), false)
  })
})

/** 验证确认产物不能保留草稿态的未配置字段。 */
test('正式 Endpoint 产物含未配置字段时需重新设计', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeCurrentEndpointDesign(workspaceRoot, {
      fieldMappings: [{
        endpointField: {
          side: 'response', location: 'response_body', path: 'id', type: 'string', required: false
        },
        mappingType: 'unconfigured'
      }]
    })
    const status = await endpointDesignDocumentStatus(workspaceRoot, 'employee-api', 'employee.list')
    assert.equal(status.status, 'stale')
    assert.equal(status.designed, false)
  })
})

/** 验证确认产物不能缺少 Endpoint 字段映射集合。 */
test('正式 Endpoint 产物缺少字段映射时需重新设计', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeCurrentEndpointDesign(workspaceRoot, { omitFieldMappings: true })
    const status = await endpointDesignDocumentStatus(workspaceRoot, 'employee-api', 'employee.list')
    assert.equal(status.status, 'stale')
    assert.equal(status.designed, false)
  })
})

/** Endpoint 实现描述属于可选指导，缺失或为空不影响当前版设计状态。 */
test('缺少 Endpoint 实现描述仍保持已确认', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeCurrentEndpointDesign(workspaceRoot)
    const status = await endpointDesignDocumentStatus(workspaceRoot, 'employee-api', 'employee.list')
    assert.equal(status.status, 'confirmed')
    assert.equal(status.designed, true)
  })
})

/** Endpoint 实现描述存在时必须满足当前文本长度约束。 */
test('过长 Endpoint 实现描述需重新设计', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeCurrentEndpointDesign(workspaceRoot, { implementationDescription: 'x'.repeat(4001) })
    const status = await endpointDesignDocumentStatus(workspaceRoot, 'employee-api', 'employee.list')
    assert.equal(status.status, 'stale')
    assert.equal(status.designed, false)
  })
})

/** 写入满足当前版 Endpoint API 设计契约的完整测试产物。 */
async function writeCurrentEndpointDesign(
  workspaceRoot: string,
  options: {
    technicalPlan?: Record<string, unknown>
    fieldMappings?: unknown[]
    implementationDescription?: unknown
    schemaVersion?: string
    omitFieldMappings?: boolean
  } = {}
): Promise<void> {
  const jsonPath = endpointDesignJsonPath(workspaceRoot, 'employee-api', 'employee.list')
  const technicalPlanPath = path.join(
    workspaceRoot,
    '.devagentstudio',
    'plans',
    'technical-plan.json'
  )
  await fs.mkdir(path.dirname(jsonPath), { recursive: true })
  const technicalPlan = Buffer.from(JSON.stringify(options.technicalPlan || {
    artifact_type: 'technical-plan', revision: 1
  }) + '\n')
  await fs.writeFile(technicalPlanPath, technicalPlan)
  const artifactRevision = '0123456789abcdef0123456789abcdef'
  await fs.writeFile(
    jsonPath,
    JSON.stringify({
      schemaVersion: options.schemaVersion || 'endpoint-field-mapping.v7',
      artifactType: 'endpoint-field-mapping',
      status: 'confirmed',
      confirmationStatus: 'confirmed',
      artifactRevision,
      apiContractId: 'employee-api',
      endpointId: 'employee.list',
      confirmedAt: new Date().toISOString(),
      ...(!options.omitFieldMappings ? { fieldMappings: options.fieldMappings || [{
        endpointField: {
          side: 'response', location: 'response_body', path: 'id', type: 'string', required: false
        },
        mappingType: 'business_description',
        businessDescription: '返回员工标识'
      }] } : {}),
      databaseWrites: [],
      ...(options.implementationDescription !== undefined
        ? { implementationDescription: options.implementationDescription }
        : {}),
      basedOn: [
        {
          artifactKey: 'technical-plan',
          sha256: createHash('sha256').update(technicalPlan).digest('hex')
        }
      ]
    }),
    'utf8'
  )
}

/** 原文只含存活接口，索引中的删除记录不抢占表格行。 */
test('技术规划删除记录不占原文行，缺少索引时不沿用旧确认', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const target = path.join(workspaceRoot, '.devagentstudio/plans/technical-plan.json')
    const plan = JSON.parse(await fs.readFile(target, 'utf8'))
    plan.api_contracts[0].endpoints.push({ id: 'old', path: '/old', _change_status: 'deleted' })
    await fs.writeFile(target, JSON.stringify(plan))
    const catalog = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(catalog.catalogIssues, [])
    assert.ok(catalog.technicalPlan)
    await fs.rename(target, target.replace('.json', '.moved'))
    const missing = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.equal(missing.technicalPlan, undefined)
    assert.deepEqual(missing.catalogIssues, [{ source: 'technical', reason: 'missing' }])
  })
})

/** 旧应用只读完整 JSON，首次修订只切换对应产物，残缺新版不借用旧数据。 */
test('旧 JSON、单项升级、草稿与新版缺件分开判断', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    const root = path.join(workspaceRoot, '.devagentstudio')
    const specs = path.join(root, 'specs')
    const plans = path.join(root, 'plans')
    await fs.mkdir(specs, { recursive: true })
    await fs.mkdir(plans, { recursive: true })
    const pages = [{ pageId: 'legacy', name: '旧页面', path: '/original' }]
    const product = { pages, confirmation_status: 'confirmed' }
    const technical = { ...product, artifact_type: 'technical-plan', architecture: {},
      entities: [{ id: 'record', name: '记录' }], api_contracts: [] }
    await fs.writeFile(path.join(specs, 'requirement-spec.json'), JSON.stringify(product))
    await fs.writeFile(path.join(plans, 'product-plan.json'), JSON.stringify(product))
    const techPath = path.join(plans, 'technical-plan.json')
    await fs.writeFile(techPath, JSON.stringify(technical))
    const initial = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(initial.productPlan?.pages, pages)
    assert.deepEqual(initial.technicalPlan, technical)
    assert.deepEqual(initial.catalogIssues, [])
    assert.deepEqual([...initial.invalid, ...initial.missing], [])
    assert.deepEqual((await fs.readdir(plans)).sort(), ['product-plan.json', 'technical-plan.json'])
    assert.deepEqual(await fs.readdir(specs), ['requirement-spec.json'])
    await writeWorkbenchPlans(workspaceRoot)
    const index = await fs.readFile(techPath)
    await fs.writeFile(techPath, JSON.stringify(technical))
    const mixed = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(mixed.technicalPlan, technical)
    assert.notDeepEqual(mixed.productPlan?.pages, pages)
    await fs.writeFile(techPath, index)
    await fs.rename(path.join(specs, 'product.md'), path.join(specs, 'moved.md'))
    await fs.rename(techPath, path.join(plans, 'moved.json'))
    const broken = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.equal(broken.productPlan, undefined)
    assert.equal(broken.technicalPlan, undefined)
    assert.ok(broken.missing.includes('specs/product.md'))
  })
})

/** 旧版草稿只供浏览，带原文摘要的索引丢失 Markdown 时不能当作旧版或退回正式版。 */
test('技术规划旧草稿保留接口目录，新版缺件和损坏的旧稿仍报告错误', async () => {
  await withTemporaryWorkspace(async (workspaceRoot) => {
    await writeWorkbenchPlans(workspaceRoot)
    const draft = path.join(workspaceRoot, '.devagentstudio/drafts/plans/technical-plan.json')
    await fs.mkdir(path.dirname(draft), { recursive: true })
    const endpoint = { id: 'list', name: '查询记录', path: '/records' }
    const plan = {
      artifact_type: 'technical-plan', confirmation_status: 'pending_user_confirmation',
      architecture: {}, pages: [{ pageId: 'help' }], entities: [],
      api_contracts: [{ id: 'records', name: '记录', endpoints: [endpoint] }]
    }
    const content = JSON.stringify(plan, null, 2).replace(/\n/g, '\r\n')
    await fs.writeFile(draft, content, 'utf8')
    const pending = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.deepEqual(pending.technicalPlan, plan)
    assert.deepEqual(pending.catalogIssues, [])
    assert.deepEqual(pending.invalid, ['drafts/plans/technical-plan.json'])
    assert.equal(await fs.readFile(draft, 'utf8'), content)
    for (const change of [
      { confirmation_status: 'confirmed' }, { architecture: null },
      { api_contracts: [{ id: 'records', endpoints: [endpoint, endpoint] }] }
    ]) {
      await fs.writeFile(draft, JSON.stringify({ ...plan, ...change }))
      const broken = await readWorkbenchPlanningArtifacts(workspaceRoot)
      assert.equal(broken.technicalPlan, undefined)
      assert.deepEqual(broken.catalogIssues, [{ source: 'technical', reason: 'invalid' }])
    }
    await fs.writeFile(draft, JSON.stringify({ ...plan, sourceSha256: '0'.repeat(64) }))
    const missing = await readWorkbenchPlanningArtifacts(workspaceRoot)
    assert.equal(missing.technicalPlan, undefined)
    assert.deepEqual(missing.catalogIssues, [{ source: 'technical', reason: 'missing' }])
  })
})
