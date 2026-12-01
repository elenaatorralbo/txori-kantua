"""Documentation must point at things that exist (issue #30).

Checks relative Markdown links in README, CONTRIBUTING and docs/, and the
repository paths and Python modules named in the operations guide. It does
not check that a command works on the Raspberry Pi.
"""
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = sorted([ROOT / 'README.md', ROOT / 'CONTRIBUTING.md', *ROOT.glob('docs/**/*.md'),
                    *ROOT.glob('contracts/*.md')])
LINK = re.compile(r'\[[^\]]*\]\(([^)\s]+)\)')
FENCE = re.compile(r'```.*?```', re.S)


def relative_links(path):
    text = FENCE.sub('', path.read_text(encoding='utf-8'))
    for target in LINK.findall(text):
        if re.match(r'[a-z][a-z0-9+.-]*:', target) or target.startswith('#'):
            continue  # external URL or anchor in the same file
        yield target.split('#')[0]


@pytest.mark.parametrize('document', DOCUMENTS, ids=lambda p: str(p.relative_to(ROOT)))
def test_relative_links_resolve(document):
    missing = [t for t in relative_links(document) if t and not (document.parent / t).exists()]
    assert not missing, f'{document.relative_to(ROOT)} links to missing files: {missing}'


OPERATIONS = (ROOT / 'docs' / 'operations.md').read_text(encoding='utf-8')


def test_operations_guide_names_only_existing_paths_modules_and_scripts():
    paths = set(re.findall(r'(?<![\w/.-])((?:deploy|tools|dashboards|contracts|tests|docs)/[\w./-]+\.\w+)', OPERATIONS))
    assert paths, 'the guide should name repository files'
    assert not [p for p in paths if not (ROOT / p).exists()]
    modules = set(re.findall(r'python3? -m (txori_kantua[\w.]*)', OPERATIONS))
    assert modules
    for module in modules:
        relative = Path('src', *module.split('.'))
        assert (ROOT / relative).with_suffix('.py').exists() or (ROOT / relative / '__main__.py').exists(), module
    scripts = (ROOT / 'pyproject.toml').read_text()
    for command in set(re.findall(r'\b(txori-(?:sensors|lcd|ingest|api|storage))\b', OPERATIONS)):
        assert f'{command} =' in scripts, command


def test_operations_guide_documents_every_runtime_variable():
    used = set()
    for source in (ROOT / 'src').rglob('*.py'):
        used |= set(re.findall(r'TXORI_[A-Z_]+[A-Z]', source.read_text(encoding='utf-8')))
    assert used and not sorted(v for v in used if v not in OPERATIONS)
