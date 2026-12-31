"""Render the same timer for installation, preview and later schedule changes."""
from pathlib import Path
import re
import subprocess
import sys

from settings import BASE, DATA, integrity_calendar

TEMPLATE = (BASE / 'systemd/backup.timer').read_text()
AUDIT_TEMPLATE = (BASE / 'systemd/backup-audit.timer').read_text()
DEFAULT = '*-*-* *:00,30:00'


def calendar(data):
    """Read the sync schedule and apply the default only when absent."""
    # Only an absent section opts into compatibility mode. Reject misspelled
    # keys and blank values so a typo cannot silently select the old schedule.
    if 'schedule' not in data:
        return DEFAULT
    section = data['schedule']
    if not isinstance(section, dict) or set(section) != {'on_calendar'}:
        raise SystemExit('Expected exactly on_calendar under [schedule]')
    return validate(section['on_calendar'])


def validate(value):
    """Restrict calendar input to a single literal directive."""
    # Insert one literal directive. No control characters, continuation lines
    # or systemd specifier expansion may enter the privileged unit file.
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9 :*,./_+~-]+', value) or not value.strip():
        raise SystemExit('Use a nonempty single-line systemd calendar expression')
    return value.strip()


def render(data, preview=False, audit=False):
    """Validate the calendar with systemd and populate the chosen template."""
    # Let the installed systemd parse its own calendar dialect. This works
    # while the timer is disabled and does not start or change any service.
    if audit:
        value = integrity_calendar(data)
        if value is None:
            if preview:
                print('Integrity: every sync (no separate timer)')
            # A disabled unit still needs a valid time directive. A manual
            # change to periodic mode re-renders it before activation.
            return AUDIT_TEMPLATE.replace('@CALENDAR@', 'weekly')
        value = validate(value)
    else:
        value = calendar(data)
    label = 'Full SHA-256 audit' if audit else 'Sync'
    result = subprocess.run(
        ['systemd-analyze', 'calendar', '--iterations=5', '--', value],
        text=True, stdout=subprocess.PIPE)
    if result.returncode:
        raise SystemExit(f'Invalid calendar for {label}: {value}')
    if preview:
        print(f'{label} (preview only):', value)
        print(result.stdout, end='')
    return (AUDIT_TEMPLATE if audit else TEMPLATE).replace('@CALENDAR@', value)


def owned(path):
    """Recognize managed templates without taking ownership of custom units."""
    # Support the exact previous release during upgrades. For current units
    # ignore only the calendar value, keeping the installer collision check
    # for custom services, added directives and unrelated timers.
    text = Path(path).read_text()
    if Path(path).name == 'backup-audit.timer':
        return re.sub(r'^OnCalendar=[^\n]*$', 'OnCalendar=@CALENDAR@', text,
                      count=1, flags=re.MULTILINE) == AUDIT_TEMPLATE
    legacy = TEMPLATE.replace('Mirror configured backup pairs', 'Mirror Windows every half hour')
    if text == legacy.replace('@CALENDAR@', DEFAULT):
        return True
    return re.sub(r'^OnCalendar=[^\n]*$', 'OnCalendar=@CALENDAR@', text,
                  count=1, flags=re.MULTILINE) == TEMPLATE


if __name__ == '__main__':
    match sys.argv[1:]:
        case ['preview']:
            render(DATA, preview=True)
            render(DATA, preview=True, audit=True)
        case ['render']:
            print(render(DATA), end='')
        case ['render-audit']:
            print(render(DATA, audit=True), end='')
        case ['timers']:
            print('backup.timer' + (' backup-audit.timer' if integrity_calendar(DATA) else ''))
        case ['owned', path]:
            sys.exit(0 if owned(path) else 1)
        case _:
            raise SystemExit('Usage: schedule.py preview | render | render-audit | timers | owned FILE')
