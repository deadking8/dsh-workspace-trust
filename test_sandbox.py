"""Run only from the parent workspace in DSH workspace-write. No real project input."""
import ctypes
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
import stat
import subprocess
import sys
import uuid

if not __debug__:
    raise RuntimeError('Tests require assertions; do not use -O')
api = runpy.run_path(str(Path(__file__).with_name('workspace.py')))
main, writable, Stop = (api[x] for x in ('main', 'writable', 'Stop'))
root = Path.cwd().resolve(strict=True)
assert ctypes.windll.advapi32.IsTokenRestricted(ctypes.c_void_p(-4))
assert not writable(root.parent) and writable(root)
token = 'TrustTest_' + uuid.uuid4().hex
source, target = root / token, root / (token + '-DSH')
assert not os.path.lexists(source) and not os.path.lexists(target)
git = Path(r'C:\Program Files\Git\cmd\git.exe')
env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
env.update(GIT_CONFIG_GLOBAL='NUL', GIT_CONFIG_NOSYSTEM='1', GIT_ALLOW_PROTOCOL='')


def run(repo, *args):
    subprocess.run([git, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                    '-c', 'core.hooksPath=NUL', '-c', 'core.autocrlf=false', *args],
                   cwd=repo, env=env, check=True, timeout=15)


def blocked(*args):
    try:
        main(args)
    except Stop:
        return
    raise AssertionError('expected refusal')


def clean(path):
    if not path.exists():
        return
    assert path.name in (token, token + '-DSH') and path.resolve() == root / path.name
    for file in [path, *path.rglob('*')]:
        s = file.lstat()
        assert not s.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        if file.is_file():
            assert s.st_nlink == 1
            if s.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
                file.chmod(stat.S_IWRITE)
    shutil.rmtree(path)


source.mkdir()
try:
    run(source, 'init', '-q', '--template=', '-b', 'main')
    text = source / 'demo.txt'
    for value in ('older', 'first', 'second'):
        text.write_text(value)
        run(source, 'add', 'demo.txt')
        run(source, 'commit', '-qm', value)
        if value == 'first':
            boundary = main([token])['head']
    text.write_text('uncommitted')
    (source / 'local-only').write_text('do not copy')
    run(source, 'remote', 'add', 'origin', 'https://example.invalid/demo')
    info = main([token])
    assert info['root'] and info['project'] and info['git'] and not info['exists'], info
    head = info['head']
    blocked(token, '0' * 40)
    blocked('..')
    alt = source / '.git/objects/info/alternates'
    alt.write_text('invalid')
    blocked(token, head)
    assert alt.resolve() == source / '.git/objects/info/alternates'
    alt.unlink()
    assert not target.exists()
    assert main([token, head]) == {'created': head, 'count': 1}
    blocked(token, head)
    assert not (target / 'local-only').exists() and not (target / '.git/objects/info/alternates').exists()
    assert (target / 'demo.txt').read_text() == 'second' and text.read_text() == 'uncommitted'
    assert 'remote' not in (target / '.git/config').read_text()
    run(target, 'cat-file', '-e', 'HEAD~1')
    (target / 'demo.txt').write_text('third')
    run(target, 'add', 'demo.txt')
    run(target, 'commit', '-qm', 'independent')
    run(target, 'fsck', '--strict')
    assert main([token])['head'] == head and main([target.name])['head'] != head
    assert not main([target.name])['shallow']
    con = sqlite3.connect(target / 'probe.db')
    con.execute('CREATE TABLE probe(id INTEGER)')
    con.close()
    if len(sys.argv) == 2:
        subprocess.run([sys.argv[1], '-e', "require('fs').writeFileSync('node.txt','ok')"], cwd=target, check=True, timeout=10)
    clean(target)
    shallow = source / '.git/shallow'
    shallow.write_bytes(b'invalid\n')
    blocked(token, head)
    assert not target.exists()
    shallow.write_bytes((boundary + '\n').encode('ascii'))
    assert main([token])['shallow']
    assert main([token, head]) == {'created': head, 'count': 1}
    assert (target / '.git/shallow').read_bytes() == shallow.read_bytes()
    assert main([target.name])['shallow']
    run(target, 'cat-file', '-e', 'HEAD~1')
    run(target, 'fsck', '--strict')
    run(target, 'rev-list', '--count', 'HEAD')
    print('PASS: full + shallow history, boundaries, refusals, independent commit, sqlite, source preservation')
finally:
    clean(target)
    clean(source)
