import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { clearApplicationSessions, closeSessionStorage, mutateSession, reopenSessionStorage, sessionMutationKey } from '../src/main/applicationSessions'
import { readSessionSummary, saveSession } from '../src/main/sessionHistory'

test('Windows 盘符、大小写和分隔符别名共用队列；POSIX 不折叠大小写', () => {
  assert.equal(sessionMutationKey('C:\\中文 工程\\Sessions\\one.json', 'win32'),
    sessionMutationKey('c:/中文 工程/sessions/one.json', 'win32'))
  assert.notEqual(sessionMutationKey('/工程/One.json', 'darwin'), sessionMutationKey('/工程/one.json', 'darwin'))
})

test('真实文件：修改对话可重读，退出仅清理修改对话，保留普通历史与工程成果', async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'application-sessions-'))
  const directory = path.join(root, '中文 工程', 'frontend')
  try {
    await fs.mkdir(directory, { recursive: true })
    const file = path.join(directory, 'modification.json')
    const record = { id: 'temporary', entryKey: 'modification:new', workspaceRoot: root,
      messages: [{ id: 1, role: 'user', content: '修改按钮文字', createdAt: 1 }] }
    await mutateSession(file, () => saveSession(file, record))
    assert.equal((await readSessionSummary(file)).entryKey, 'modification:new')
    await fs.writeFile(`${file}.index`, '派生索引', 'utf8')
    const history = path.join(directory, 'development.json')
    await saveSession(history, { ...record, entryKey: 'session:ordinary' })
    const artifact = path.join(root, 'technical-plan.json')
    await fs.writeFile(artifact, '已确认成果', 'utf8')
    await fs.writeFile(path.join(directory, 'broken.json'), '{', 'utf8')
    await closeSessionStorage()
    await clearApplicationSessions(root, readSessionSummary)
    await assert.rejects(fs.stat(file), { code: 'ENOENT' })
    await assert.rejects(fs.stat(`${file}.index`), { code: 'ENOENT' })
    assert.equal((await readSessionSummary(history)).entryKey, 'session:ordinary')
    assert.equal(await fs.readFile(artifact, 'utf8'), '已确认成果')
    await assert.rejects(mutateSession(file, () => saveSession(file, record)), /正在退出/)
  } finally {
    reopenSessionStorage()
    await fs.rm(root, { recursive: true, force: true })
  }
})

test('关闭排空已接纳的保存，删除排在旧保存之后，迟到保存不能复活已删除会话', async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'application-sessions-order-'))
  const file = path.join(root, 'session.json')
  let release!: () => void
  const gate = new Promise<void>((resolve) => { release = resolve })
  try {
    const save = mutateSession(file, async () => { await gate; await fs.writeFile(file, '旧保存', 'utf8') })
    const deletion = mutateSession(file, () => fs.rm(file))
    const lateSave = mutateSession(file, async () => {
      // 生产保存先核验文件身份；已删除的记录不能重新创建。
      await fs.stat(file)
      await fs.writeFile(file, '迟到保存', 'utf8')
    })
    const rejected = assert.rejects(lateSave, { code: 'ENOENT' })
    let closed = false
    const closing = closeSessionStorage().then(() => { closed = true })
    await Promise.resolve()
    assert.equal(closed, false)
    release()
    await Promise.all([save, deletion, rejected, closing])
    await assert.rejects(fs.stat(file), { code: 'ENOENT' })
  } finally {
    reopenSessionStorage()
    await fs.rm(root, { recursive: true, force: true })
  }
})
