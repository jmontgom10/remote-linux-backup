"""Check revision tracking in disposable local repositories."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase

from version import describe


class RevisionTests(TestCase):
    def test_commit_counts_exports_and_shallow_clones(self):
        """A docs-only commit advances the count without editing VERSION."""
        with TemporaryDirectory() as directory:
            root = Path(directory)/'project'
            root.mkdir()
            (root/'VERSION').write_text('2.0.0-dev\n')

            def git(*args):
                """Limit commit identity and all test history to the temporary tree."""
                return subprocess.check_output(
                    ['git','-C',str(root),'-c','user.name=Test',
                     '-c','user.email=test@example.invalid',*args], text=True).strip()

            git('init','-q')
            for n in (1,2):
                (root/'README.md').write_text(str(n))
                git('add','.')
                git('commit','-qm',f'Document revision {n}')
                short = git('rev-parse','HEAD')[:12]
                self.assertEqual(describe(root),f'2.0.0-dev+rev.{n}.g{short}')

            export = root/'archive'
            export.mkdir()
            shutil.copy(root/'VERSION',export)
            self.assertEqual(describe(export),'2.0.0-dev')
            shallow = root.parent/'shallow'
            git('clone','-q','--depth=1',root.as_uri(),str(shallow))
            self.assertEqual(describe(shallow),f'2.0.0-dev+g{short}')
