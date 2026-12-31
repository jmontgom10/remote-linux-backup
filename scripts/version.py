"""Print the development version without loading backup settings or services."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def describe(root=ROOT):
    """Count ancestors only in this checkout, never in a parent or shallow clone."""
    version = (root / 'VERSION').read_text(encoding='ascii').strip()

    def git(*args):
        """Ask Git for one value without any optional worktree writes."""
        return subprocess.check_output(
            ['git', '-C', str(root), *args], text=True, stderr=subprocess.DEVNULL
        ).strip()

    try:
        if Path(git('rev-parse', '--show-toplevel')).resolve() != root.resolve():
            return version
        # Pin both queries to the same commit. Merges may advance the count
        # by more than one, and the ID distinguishes equal counts on forks.
        commit = git('rev-parse', 'HEAD')
        if git('rev-parse', '--is-shallow-repository') == 'true':
            return f'{version}+g{commit[:12]}'
        revision = int(git('rev-list', '--count', commit))
    except (OSError, subprocess.CalledProcessError):
        return version
    return f'{version}+rev.{revision}.g{commit[:12]}'


if __name__ == '__main__':
    print(describe())
