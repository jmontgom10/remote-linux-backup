"""Validate calendars and unit ownership without changing the host timer."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import tomllib
from unittest import TestCase

from schedule import BASE, DEFAULT, owned, render


class ScheduleTests(TestCase):
    def test_template_matches_legacy_default(self):
        example = tomllib.loads((BASE/'backup.example.toml').read_text())
        self.assertEqual(render(example), render({}))
        self.assertIn('OnCalendar=' + DEFAULT, render({}).splitlines())

    def test_documented_calendars_and_customized_unit(self):
        # A matching stub service lets systemd check the timer in isolation.
        with TemporaryDirectory() as folder:
            timer = Path(folder)/'backup.timer'
            timer.with_suffix('.service').write_text('[Service]\nExecStart=/bin/true\n')
            for expression in ('hourly', '*-*-* *:00/15:00', '*-*-* 00/6:00:00',
                               '*-*-* 02:00:00', 'Mon..Fri 18:30:00', '*-*-* 02:00:00 UTC'):
                with self.subTest(calendar=expression):
                    timer.write_text(render({'schedule': {'on_calendar': expression}}))
                    self.assertIn('OnCalendar=' + expression, timer.read_text().splitlines())
                    self.assertTrue(owned(timer))
                    subprocess.run(['systemd-analyze', 'verify', timer], check=True)
            timer.write_text(timer.read_text() + 'Alias=other.timer\n')
            self.assertFalse(owned(timer))

    def test_invalid_sections_and_directive_injection(self):
        sections = [{}, {'calendar':'daily'}, True]
        sections.extend({'on_calendar':v} for v in (15, '', '  ', 'bad time', 'daily\nUnit=other.service'))
        for section in sections:
            with self.subTest(section=section), self.assertRaises(SystemExit):
                render({'schedule':section})
