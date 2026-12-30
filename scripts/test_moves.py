"""Exercise verified reuse with real rclone inventories and disposable files."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
from backup import run
from moves import checked

with TemporaryDirectory() as tmp:
    src = Path(tmp)/'source'
    dst = Path(tmp)/'backup'
    dst.mkdir()
    old = src/'old'/'nested'
    old.mkdir(parents=True)
    for i in range(12):
        (old/str(i)).write_text(str(i % 4))
    (src/'keep').write_text('unchanged')
    (src/'one').write_text('1')
    (src/'two').write_text('2')
    def job(mode):
        run(dst, str(src), mode)
    job('copy')
    job('verify')
    mirror = dst/'current'
    original = {(mirror/'old'/'nested'/str(i)).stat().st_ino for i in range(12)}
    (src/'old').rename(src/'renamed')
    (src/'one').rename(src/'edited')
    (src/'edited').write_text('X')
    os.utime(src/'edited', ns=(0,(mirror/'one').stat().st_mtime_ns))
    (src/'two').rename(src/'changed')
    (src/'changed').write_text('Y')

    # Two real removals exceed the one-file budget. No verified move may
    # be committed until the entire plan passes the deletion check.
    try:
        job('sync')
    except RuntimeError as exc:
        assert 'Deletion limit' in str(exc)
    else:
        raise AssertionError('Expected deletion refusal')
    assert (mirror/'old').exists() and not (mirror/'renamed').exists()
    (src/'changed').rename(src/'two')
    (src/'two').write_text('2')
    # Make contents unique for the unmatched same-size edit test below.
    (src/'one').write_text('1')
    job('sync')
    assert original == {(mirror/'renamed'/'nested'/str(i)).stat().st_ino for i in range(12)}
    assert not (mirror/'old').exists()
    assert (mirror/'edited').read_text()=='X'
    (src/'edited').rename(src/'different')
    (src/'different').write_text('Z')
    os.utime(src/'different', ns=(0,(mirror/'edited').stat().st_mtime_ns))
    job('sync')
    assert (mirror/'different').read_text()=='Z'
    assert next((dst/'history').glob('*/edited')).read_text()=='X'
    job('verify')
    (mirror/'escape').symlink_to(src)
    for name in ('../outside','/absolute','escape/one'):
        try:
            checked(mirror,name)
        except ValueError:
            continue
        raise AssertionError(name)
    print('Move tests passed')
