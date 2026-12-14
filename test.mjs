// Windows, Node 22+. Use a mock DSH context; no real session writes or prompts.
import assert from 'node:assert/strict'
import { apply } from './index.js'

let tool, disposed = false, cleanup, calls, prompts, answer, mode, root, remote, fail
const hash = 'd'.repeat(40)
const ctx = {
  effect: fn => { cleanup = fn() },
  tools: { register(def) { tool = def; return () => { disposed = true } } },
  workingDirectory: { get: () => root, host: () => remote },
  sandboxPolicy: { resolve: () => ({ mode, workspaceRoot: root }) },
  userQuestions: { ask: async req => {
    prompts++
    const q = req.questions[0]
    assert(q.question.includes(hash.slice(0, 12)))
    assert.equal(q.intent.kind, 'approval')
    if (answer === 'switch') root = 'D:\\Other'
    if (answer === 'deny') mode = 'read-only'
    return { answers: [{ id: q.id, selected: [q.intent[answer === 'reject' ? 'reject' : 'approve']], custom: answer === 'custom' ? 'yes' : '' }] }
  } },
  shell: {
    sandboxMode: 'read-only', resolve: spec => spec,
    execute: async spec => {
      assert.equal(spec.sandboxPolicy.mode, 'workspace-write')
      calls++
      if (calls === 2) assert(spec.command.includes(hash))
      const data = calls === 1 ? { head: hash, root: true, project: false, git: false, exists: fail === 'exists' } : { created: hash, count: 2 }
      return { result: async () => ({ exitCode: 0, sandbox: { mode: 'workspace-write', denied: fail === 'sandbox' }, stdout: { text: JSON.stringify(data) } }) }
    },
  },
}
apply(ctx)
async function run(opts, expectedCalls, expectedPrompts, contains) {
  calls = prompts = 0
  mode = opts.mode || 'workspace-write'; answer = opts.answer; remote = opts.remote; fail = opts.fail
  root = 'D:\\Projects'
  const msg = await tool.execute({ project: opts.project || 'Demo', prepare: opts.prepare ?? true }, { agent: { session: {} } })
  assert.equal(calls, expectedCalls, msg); assert.equal(prompts, expectedPrompts, msg); assert(msg.includes(contains), msg)
}
for (const project of ['../test', 'C:\\Windows', 'aux.txt', 'not.', "x'; dir"]) await run({ project }, 0, 0, '单个项目名')
for (const mode of ['read-only', 'danger-full-access']) await run({ mode }, 0, 0, '工作区写入')
await run({ remote: 'server' }, 0, 0, '本机')
await run({ prepare: false, mode: 'danger-full-access' }, 1, 0, '不可写')
await run({ fail: 'exists' }, 1, 0, '已存在')
await run({ project: 'a'.repeat(61) }, 1, 0, '60')
await run({ project: 'Demo-DSH' }, 1, 0, '仅检查')
await run({ fail: 'sandbox' }, 1, 0, '未完成')
for (const answer of ['custom', 'reject']) await run({ answer }, 1, 1, '未确认')
for (const answer of ['switch', 'deny']) await run({ answer }, 1, 1, '停止')
await run({}, 2, 1, '已创建并复验')
cleanup(); assert(disposed)
console.log('18 cases passed; registration disposed')
