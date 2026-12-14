"""Windows helper. Invoked with -I -B inside the DSH shell sandbox only."""
import ctypes as ct
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


class Stop(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Stop(message)


def plain(path, directory=True):
    s = path.lstat()
    require(not s.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            '拒绝链接、联接点或重解析点。')
    valid = stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink == 1
    require(valid, '路径类型不受支持，或遇到硬链接。')
    return s


def present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def writable(path):
    # FILE_ADD_FILE on directories / FILE_WRITE_DATA on files. OPEN_EXISTING,
    # never create, truncate or write a probe file, including outside the root.
    k = ct.WinDLL('kernel32', use_last_error=True)
    k.CreateFileW.argtypes = [ct.c_wchar_p, ct.c_uint32, ct.c_uint32, ct.c_void_p,
                              ct.c_uint32, ct.c_uint32, ct.c_void_p]
    k.CreateFileW.restype = ct.c_void_p
    h = k.CreateFileW(str(path), 2, 7, None, 3, 0x02200000, None)
    if h == ct.c_void_p(-1).value:
        error = ct.get_last_error()
        require(error == 5, f'无法判断写入权限，Windows 错误 {error}。')
        return False
    k.CloseHandle(ct.c_void_p(h))
    return True


def small_file(path):
    require(plain(path, False).st_size <= 1024 * 1024, 'Git 引用文件过大。')
    return path.read_bytes().strip()


def resolve_head(db):
    # Never run Git against the source config, hooks, index, or working tree.
    value = small_file(db / 'HEAD')
    if value.startswith(b'ref: '):
        ref = value[5:]
        require(re.fullmatch(rb'refs/heads/[A-Za-z0-9._/-]{1,128}', ref), '不支持该分支名。')
        current = db
        parts = ref.decode('ascii').split('/')
        for i, component in enumerate(parts):
            require(component and not component.endswith('.') and not re.fullmatch(
                r'(?i)(con|prn|aux|nul|lpt\d|com\d)(\..*)?', component), '无效的 Git 引用。')
            current /= component
            if not present(current):
                break
            if i < len(parts) - 1:
                plain(current)
        if current == db / ref.decode('ascii') and present(current):
            value = small_file(current)
        else:
            lines = small_file(db / 'packed-refs').splitlines()
            value = next((line[:40] for line in lines if line[40:] == b' ' + ref), b'')
    require(re.fullmatch(rb'[0-9a-f]{40}', value), '只支持已有提交的 SHA-1 仓库。')
    return value.decode('ascii')


def shallow_boundary(db):
    path = db / 'shallow'
    if not present(path):
        return []
    lines = small_file(path).splitlines()
    require(0 < len(lines) <= 4096 and all(re.fullmatch(rb'[a-f0-9]{40}', line) for line in lines),
            '浅克隆边界格式不受支持。')
    return lines


def validate_store(db):
    objects = db / 'objects'
    plain(objects)
    total = 0
    count = 0
    for folder in objects.iterdir():
        require(re.fullmatch(r'[a-f0-9]{2}|info|pack', folder.name), 'Git 对象库布局不受支持。')
        plain(folder)
        for item in folder.iterdir():
            allowed = {'info': r'packs|commit-graph', 'pack': r'pack-[a-f0-9]{40}\.(pack|idx|rev|bitmap|keep)'}.get(folder.name, r'[a-f0-9]{38}')
            require(re.fullmatch(allowed, item.name), '不支持外部对象库、部分克隆或特殊 Git 对象。')
            total += plain(item, False).st_size
            count += 1
            require(count <= 30000 and total <= 512 * 1024 * 1024, '仅支持 512 MiB、3 万个对象文件以内的小型仓库。')
    return objects


def create_copy(db, dest, head):
    objects = validate_store(db)
    boundary = shallow_boundary(db)
    require(';' not in str(objects), '对象库路径不能包含分号。')
    git = Path(r'C:\Program Files\Git\cmd\git.exe')
    require(git.is_file(), '需要默认安装位置的 Git for Windows。')
    env = {k: v for k, v in os.environ.items() if k.upper() in ('SYSTEMROOT', 'WINDIR', 'TMP', 'TEMP')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='NUL', GIT_ATTR_NOSYSTEM='1',
               GIT_TERMINAL_PROMPT='0', GIT_ALLOW_PROTOCOL='', GIT_NO_LAZY_FETCH='1',
               GIT_OPTIONAL_LOCKS='0', GIT_NO_REPLACE_OBJECTS='1')

    # Exclusive creation, no automatic deletion of a failed or raced directory.
    dest.mkdir()
    plain(dest)

    def run(*args, alternate=False):
        # Git for Windows can fail to create a pipe with a restricted token.
        # Use real files in the freshly created directory; do not shell out.
        extra = {'GIT_ALTERNATE_OBJECT_DIRECTORIES': str(objects)} if alternate else {}
        scratch = dest if args[0] == 'init' else dest / '.git'
        with tempfile.TemporaryFile(dir=scratch) as inp, tempfile.TemporaryFile(dir=scratch) as out:
            if alternate:
                inp.write((head + '\n').encode('ascii'))
                inp.seek(0)
            cmd = [git, '-c', 'core.hooksPath=NUL', '-c', 'core.fsmonitor=false',
                   '-c', 'core.protectNTFS=true', '-c', 'core.autocrlf=false', *args]
            proc = subprocess.run(cmd, cwd=dest, env=env | extra, stdin=inp, stdout=out,
                                  stderr=subprocess.DEVNULL, timeout=45, check=False)
            require(proc.returncode == 0, f'Git {args[0]} 失败（{proc.returncode}），请检查对象完整性和空间。')
            require(out.tell() <= 4 * 1024 * 1024, 'Git 输出超过限制。')
            out.seek(0)
            return out.read()

    run('init', '-q', '--template=', '--initial-branch=dsh-dev')
    # The new repository must stop traversal at the same missing parents,
    # without asking a remote or changing the source shallow file.
    if boundary:
        with (dest / '.git/shallow').open('xb') as shallow:
            shallow.write(b'\n'.join(boundary) + b'\n')
    run('pack-objects', '--revs', '--threads=1', '--no-progress', '.git/objects/pack/pack', alternate=True)
    require(run('cat-file', '-t', head).strip() == b'commit', 'HEAD 不是有效提交。')
    run('fsck', '--strict', '--no-reflogs', head)
    files = []
    total = 0
    for record in run('ls-tree', '-rlz', head).split(b'\0'):
        if not record:
            continue
        meta, raw = record.split(b'\t', 1)
        mode, kind, _, size = meta.split()
        require(kind == b'blob' and mode in (b'100644', b'100755'), '拒绝符号链接或子模块。')
        parts = raw.decode('utf-8').split('/')
        require(all(p and p.casefold() != '.git' and not p.endswith((' ', '.')) and
                    not re.search(r'[\\:\x00-\x1f]', p) for p in parts), '拒绝不安全的文件路径。')
        files.append(dest.joinpath(*parts))
        total += int(size)
        require(len(files) <= 20000 and total <= 1024**3, '检出上限为 2 万个文件、1 GiB。')
    require(len({str(p).casefold() for p in files}) == len(files), '文件名存在大小写冲突。')
    run('update-ref', 'refs/heads/dsh-dev', head)
    run('read-tree', head)
    run('checkout-index', '-a')
    require(run('rev-parse', 'HEAD').strip().decode() == head and not run('status', '--porcelain'), '副本与提交不一致。')
    for path in [dest, dest / '.git', dest / '.git/index', *files]:
        plain(path, path in (dest, dest / '.git'))
        require(writable(path), '副本存在不可写文件或目录。')
    return {'created': head, 'count': len(files)}


def main(args):
    require(len(args) in (1, 2) and re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}', args[0])
            and not args[0].endswith('.') and not re.match(r'(?i)(con|prn|aux|nul|com\d|lpt\d)(\.|$)', args[0]), '项目名无效。')
    # Pseudo-handle for the current process token (Windows 8+).
    require(ct.windll.advapi32.IsTokenRestricted(ct.c_void_p(-4)), '没有受限令牌，请通过 DSH 沙箱运行。')
    root = Path.cwd()
    require(root.parent != root and re.fullmatch('[A-Za-z]:', root.drive), '工作区必须位于本地盘的子目录。')
    for path in (*reversed(root.parents), root):
        plain(path)
    require(not writable(root.parent), '上级目录可写，无法确认工作区边界。')
    source, dest = root / args[0], root / (args[0] + '-DSH')
    plain(source)
    db = source / '.git'
    state = dict(root=writable(root), project=writable(source), git=None, exists=present(dest))
    try:
        plain(db)
        state['git'] = writable(db)
        state['head'] = resolve_head(db)
        state['shallow'] = bool(shallow_boundary(db))
        validate_store(db)
    except (OSError, Stop) as e:
        state['reason'] = str(e) if isinstance(e, Stop) else '未找到可读的本地 Git 目录或提交。'
    if len(args) == 1:
        return state
    require(len(args[0]) <= 60 and not args[0].lower().endswith('-dsh'), '源目录名过长或已使用副本后缀。')
    require(state['root'] and not state['exists'], '根不可写或目标已存在。')
    require(not state.get('reason') and state.get('head') == args[1], '源提交或对象库已变化或不可读，请重新确认。')
    return create_copy(db, dest, args[1])


if __name__ == '__main__':
    try:
        result = main(sys.argv[1:])
    except Stop as exc:
        result = {'error': str(exc)}
    except subprocess.TimeoutExpired:
        result = {'error': 'Git 操作超时。'}
    except (OSError, ValueError) as exc:
        result = {'error': f'请检查项目名称、目录权限和仓库格式（{type(exc).__name__} / {getattr(exc, "winerror", None)}）。'}
    print(json.dumps(result, ensure_ascii=True))
