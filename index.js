import { win32 as path } from 'node:path'
import { homedir } from 'node:os'
import { existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

export const name = 'deadking8-workspace-trust'
export const inject = ['tools', 'shell', 'sandboxPolicy', 'workingDirectory', 'userQuestions']
const python = ['312', '313', '314', '311'].flatMap(version => [
  path.join(homedir(), 'AppData', 'Local', 'Programs', 'Python', `Python${version}`, 'python.exe'),
  `C:\\Program Files\\Python${version}\\python.exe`,
]).find(existsSync)
const helper = fileURLToPath(new URL('./workspace.py', import.meta.url))
const sameRoot = (dir, root) => typeof dir === 'string' && path.normalize(dir).toLowerCase() === root.toLowerCase()
const quote = text => `'${text.replaceAll("'", "''")}'`
const approve = '创建独立副本', reject = '取消'

function policyFor(ctx, agent, prepare, root) {
  const session = agent?.session
  if (process.platform !== 'win32' || !session || ctx.workingDirectory.host(session) ||
      !/^[A-Za-z]:\\[^\\]/.test(root) || !sameRoot(ctx.workingDirectory.get(session), root))
    throw Error('请在本机 Windows 项目的上一级工作区使用，不能以整个盘符为根。')
  if (!python) throw Error('未找到默认安装位置的 Python 3.11–3.14。')
  const policy = ctx.sandboxPolicy.resolve({ session })
  if (ctx.shell.sandboxMode === undefined || !sameRoot(policy.workspaceRoot, root) || policy.additionalWritableRoots?.length)
    throw Error('未找到仅限当前工作区的沙箱，已停止。')
  if (policy.mode !== 'workspace-write' && !(policy.mode === 'danger-full-access' && !prepare))
    throw Error('请先把本会话权限切换为「工作区写入」，再试一次。')
  // A check in a full-access session still measures the restricted token.
  return { ...policy, mode: 'workspace-write' }
}

async function run(ctx, exec, root, project, prepare, head) {
  const sandboxPolicy = policyFor(ctx, exec.agent, prepare, root)
  const command = `& ${[python, '-I', '-B', helper, project, ...(head ? [head] : [])].map(quote).join(' ')}; exit $LASTEXITCODE`
  const spec = ctx.shell.resolve({ command, workdir: root, sandboxPolicy, timeoutMs: 90000, onExpiry: 'kill', signal: exec.signal })
  if (spec.sandboxPolicy?.mode !== 'workspace-write' || !sameRoot(spec.sandboxPolicy.workspaceRoot, root) || !sameRoot(spec.workdir, root))
    throw Error('执行器未保留工作区限制。')
  const result = await (await ctx.shell.execute({ ...spec, signal: exec.signal })).result()
  if (result.aborted || result.timedOut || result.exitCode !== 0 || result.sandbox?.mode !== 'workspace-write' ||
      result.sandbox.runnerFailed || result.sandbox.denied || result.stdout.truncated)
    throw Error('沙箱或 Python 检查未完成，请核对运行环境。')
  const data = JSON.parse(result.stdout.text.trim())
  if (data.error) throw Error(data.error)
  return data
}

async function confirm(ctx, exec, root, project, head) {
  const dest = path.join(root, project + '-DSH')
  const question = `从 ${project} 的提交 ${head.slice(0, 12)} 创建 ${dest}？`
  const detail = '仅复制此提交和本地可达历史，保留浅克隆边界。不含未提交改动、未跟踪文件或远程配置。不修改原仓库，也不自动切换工作目录。'
  const reply = await ctx.userQuestions.ask({ agent: exec.agent, signal: exec.signal, questions: [{
    id: 'copy', question, detail, options: [{ label: reject }, { label: approve }],
    intent: { kind: 'approval', approve, reject, subject: { name: '工作区写入助手' }, display: {
      question: { zh: question, en: `Create ${dest} from ${project} at ${head.slice(0, 12)}?` },
      detail: { zh: detail, en: 'Local committed history only, preserving shallow boundaries. No uncommitted or untracked files, remote settings, source changes or directory switch.' },
      approve: { zh: approve, en: 'Create copy' },
    } },
  }] })
  const item = reply?.answers?.[0]
  return reply?.answers?.length === 1 && item?.id === 'copy' && !item.custom && item.selected?.length === 1 && item.selected[0] === approve
}

export function apply(ctx) {
  ctx.effect(() => ctx.tools.register({
    name: 'workspace_trust',
    description: 'Check Windows workspace-write access without changing project ACLs. Optionally create an independent local Git copy after human confirmation.',
    parameters: {
      project: { type: 'string', required: true, description: 'Direct child directory name, e.g. Demo.' },
      prepare: { type: 'boolean', description: 'Only when requested: offer <project>-DSH from committed HEAD history, excluding local changes and remote settings.' },
    },
    output: { schema: { type: 'string' }, render: (_, text) => [{ type: 'text', text }] },
    async execute({ project, prepare = false }, exec) {
      if (typeof project !== 'string' || !/^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}$/.test(project) || project.endsWith('.') ||
          /^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(project))
        return '请输入单个项目名（1–64 个英文字母、数字、下划线、点或连字符），不能用路径、设备名、开头的点或连字符、末尾的点。'
      const dest = project + '-DSH'
      let started = false
      try {
        const root = exec.agent && ctx.workingDirectory.get(exec.agent.session)
        const state = await run(ctx, exec, root, project, prepare)
        const access = value => value ? '可写' : '不可写'
        const summary = `新增文件权限：工作区根目录${access(state.root)}，${project} 目录${access(state.project)}，.git ${state.git == null ? '不可用' : access(state.git)}；上级目录已拒绝。未检查所有旧文件。` +
          (state.shallow ? '这是浅克隆，副本仅保留本地可达历史。' : '')
        const stop = state.reason || (!state.root ? '根目录不可写，无法创建副本。'
          : project.length > 60 ? '创建副本时源名不能超过 60 个字符。'
          : /-DSH$/i.test(project) ? '当前目录已使用副本后缀，仅检查，不再嵌套复制。'
          : state.exists ? `${dest} 已存在，不会覆盖。可单独检查该目录。` : '')
        if (stop || !/^[a-f0-9]{40}$/.test(state.head)) return summary + (stop || '未找到可用提交。')
        if (!prepare) return summary + `当前提交 ${state.head.slice(0, 12)}。如需独立副本，请说「为 ${project} 创建 DSH 开发副本」。`
        if (!await confirm(ctx, exec, root, project, state.head)) return '未确认，未创建副本。'
        exec.signal?.throwIfAborted()
        policyFor(ctx, exec.agent, true, root)
        started = true
        const copy = await run(ctx, exec, root, project, true, state.head)
        if (copy.created !== state.head) throw Error('提交校验未通过。')
        return `已创建并复验 ${path.join(root, dest)}，提交 ${state.head.slice(0, 12)}，${copy.count} 个文件。后续在当前根会话中以 ${dest} 为工作目录；未配置远程，不会与原库自动同步。`
      } catch (err) {
        if (exec.signal?.aborted) throw err
        return `操作停止：${String(err.message).slice(0, 220)}` + (started ? ` 如有残留 ${dest}，请人工核对；不会自动删除或覆盖。` : '')
      }
    },
  }))
}
