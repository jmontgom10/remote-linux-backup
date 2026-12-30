"""Validate schedules without installing units or enabling the real timer."""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import tomllib

from schedule import BASE, DEFAULT, owned, render

# Use the example and an old-style file to cover both installation paths.
example = tomllib.loads((BASE / 'backup.example.toml').read_text())
assert render(example) == render({})
assert 'OnCalendar=' + DEFAULT in render({})

# Check the parser and the complete rendered unit independently. The stub
# service prevents this test from depending on a prior installation.
with TemporaryDirectory() as folder:
    timer = Path(folder) / 'backup.timer'
    timer.with_suffix('.service').write_text('[Service]\nExecStart=/bin/true\n')
    for expression in ('hourly', '*-*-* *:00/15:00', '*-*-* 00/6:00:00',
                       '*-*-* 02:00:00', 'Mon..Fri 18:30:00', '*-*-* 02:00:00 UTC'):
        timer.write_text(render({'schedule': {'on_calendar': expression}}))
        assert 'OnCalendar=' + expression in timer.read_text().splitlines()
        assert owned(timer)
        subprocess.run(['systemd-analyze', 'verify', timer], check=True)
    timer.write_text(timer.read_text() + 'Alias=other.timer\n')
    assert not owned(timer)

# Catch typos, syntax errors and attempts to insert other unit directives.
for section in ({}, {'calendar': 'daily'}, True, *({'on_calendar': value}
                for value in (15, '', '  ', 'bad time', 'daily\nUnit=other.service'))):
    try:
        render({'schedule': section})
    except SystemExit:
        continue
    raise AssertionError(section)
print('Schedule tests passed')
