"""Render the same timer for installation, preview and later schedule changes."""
from pathlib import Path
import re
import subprocess
import sys

from settings import BASE, DATA

TEMPLATE = (BASE / 'systemd/backup.timer').read_text()
DEFAULT = '*-*-* *:00,30:00'


def calendar(data):
    # Only an absent section opts into compatibility mode. Reject misspelled
    # keys and blank values so a typo cannot silently select the old schedule.
    if 'schedule' not in data:
        return DEFAULT
    section = data['schedule']
    if not isinstance(section, dict) or set(section) != {'on_calendar'}:
        raise SystemExit('Expected exactly on_calendar under [schedule]')
    value = section['on_calendar']
    # Insert one literal directive. No control characters, continuation lines
    # or systemd specifier expansion may enter the privileged unit file.
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9 :*,./_+~-]+', value) or not value.strip():
        raise SystemExit('Use a nonempty single-line systemd calendar expression')
    return value.strip()


def render(data, preview=False):
    # Let the installed systemd parse its own calendar dialect. This works
    # while the timer is disabled and does not start or change any service.
    value = calendar(data)
    result = subprocess.run(
        ['systemd-analyze', 'calendar', '--iterations=5', '--', value],
        text=True, stdout=subprocess.PIPE)
    if result.returncode:
        raise SystemExit(f'Invalid schedule.on_calendar: {value}')
    if preview:
        print('Configured schedule (preview only):', value)
        print(result.stdout, end='')
    return TEMPLATE.replace('@CALENDAR@', value)


def owned(path):
    # Support the exact previous release during upgrades. For current units
    # ignore only the calendar value, keeping the installer collision check
    # for custom services, added directives and unrelated timers.
    text = Path(path).read_text()
    legacy = TEMPLATE.replace('Mirror configured backup pairs', 'Mirror Windows every half hour')
    if text == legacy.replace('@CALENDAR@', DEFAULT):
        return True
    return re.sub(r'^OnCalendar=[^\n]*$', 'OnCalendar=@CALENDAR@', text,
                  count=1, flags=re.MULTILINE) == TEMPLATE


if __name__ == '__main__':
    match sys.argv[1:]:
        case ['preview']:
            render(DATA, preview=True)
        case ['render']:
            print(render(DATA), end='')
        case ['owned', path]:
            sys.exit(0 if owned(path) else 1)
        case _:
            raise SystemExit('Usage: schedule.py preview | render | owned FILE')
