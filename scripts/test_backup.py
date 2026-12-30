from backup import *
from tempfile import TemporaryDirectory
from contextlib import contextmanager

# --- 1. Specify what a refused operation looks like ---
# Each negative case must raise one of the expected application, subprocess or
# lock errors. Silently continuing would turn a missing safety check into a
# false pass.
@contextmanager
def blocked():
    try:
        yield
    except (RuntimeError, subprocess.CalledProcessError, BlockingIOError):
        return
    raise AssertionError('Expected refusal')

# --- 2. Keep destructive tests inside a disposable directory ---
# Invoke run directly with local paths. This exercises real rclone operations
# without contacting Windows or editing the configured mirror. First model a
# missing mount, an absent source and an empty folder.
with TemporaryDirectory() as tmp:
    root = Path(tmp)/'dest'
    src = Path(tmp)/'src'
    root.mkdir()
    with blocked(): drive(root)
    def job(mode='sync'): run(root,str(src),mode)
    with blocked(): job('copy')
    src.mkdir()
    with blocked(): job('copy')

    # --- 3. Prove that comparison reads content ---
    # Thirty files give a deletion limit of one. The replacement below has the
    # same length as the original, so a size-only comparison would miss the
    # deliberate corruption. Repair the fixture before testing sync.
    for i in range(30): (src/str(i)).write_text('original')
    job('copy')
    with blocked(): job()
    current = root/'current'
    (current/'1').write_text('corrupt!')
    with blocked(): job('verify')
    (current/'1').write_text('original')
    job('verify')

    # --- 4. Test exclusion and deletion boundaries ---
    # Hold the same lock a competing worker would use. Then remove two source
    # files and confirm the mirror survives. Reintroduce one with new content to
    # bring the deletion count back within the permitted range.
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

    # --- 5. Recover data and exercise retention ---
    # Restore the deleted file somewhere outside the mirror and check both
    # original versions. Age a separate generation by changing its directory
    # time as well as its name. Only the old generation should disappear.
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
