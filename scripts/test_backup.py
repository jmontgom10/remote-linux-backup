from backup import *
from tempfile import TemporaryDirectory
from contextlib import contextmanager

@contextmanager
def blocked():
    try:
        yield
    except (RuntimeError, subprocess.CalledProcessError, BlockingIOError):
        return
    raise AssertionError('Expected refusal')

with TemporaryDirectory() as tmp:
    root = Path(tmp)/'dest'
    src = Path(tmp)/'src'
    root.mkdir()
    with blocked(): drive(root)
    def job(mode='sync'): run(root,str(src),mode)
    with blocked(): job('copy')
    src.mkdir()
    with blocked(): job('copy')
    for i in range(30): (src/str(i)).write_text('original')
    job('copy')
    with blocked(): job()
    current = root/'current'
    (current/'1').write_text('corrupt!')
    with blocked(): job('verify')
    (current/'1').write_text('original')
    job('verify')
    with (root/'.lock').open() as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        with blocked(): job()
    (src/'0').unlink()
    (src/'1').unlink()
    with blocked(): job()
    assert (current/'0').exists()
    (src/'1').write_text('replacement')
    (src/'new').write_text('added')
    job()
    assert not (current/'0').exists() and (current/'1').read_text()=='replacement'
    assert (current/'new').read_text()=='added'
    history = root/'history'
    archived = next(history.glob('*/0'))
    shutil.copy2(archived,root/'restored')
    assert (root/'restored').read_text()==(archived.parent/'1').read_text()=='original'
    old = history/'20000101T000000.000000Z'
    old.mkdir()
    os.utime(old,(1,1))
    expire(history)
    assert not old.exists() and archived.exists()
    print('PASS')
