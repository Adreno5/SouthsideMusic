from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / 'src'
_FRONTEND_DIRS = (_SRC / 'core', _SRC / 'views', _SRC / 'services')
_BACKEND_ADAPTER = _SRC / 'core' / 'netease_backend.py'
_DIRECT_ENDPOINT_MARKERS = ('interface3.music.163.com', "'/eapi/")


def importedModules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


class FrontendBackendSeparationTests(unittest.TestCase):
    def frontendFiles(self) -> list[Path]:
        files: list[Path] = []
        for directory in _FRONTEND_DIRS:
            files.extend(sorted(directory.rglob('*.py')))
        return [path for path in files if path != _BACKEND_ADAPTER]

    def testFrontendNeverImportsBackendImplementation(self) -> None:
        offenders: list[str] = []
        for path in self.frontendFiles():
            for module in importedModules(path):
                if module == 'ncm' or module.startswith('ncm.'):
                    offenders.append(f'{path.relative_to(_ROOT)}: {module}')
                if module == 'core.netease_backend':
                    offenders.append(f'{path.relative_to(_ROOT)}: {module}')
        self.assertEqual(offenders, [])

    def testFrontendNeverCallsInitBackend(self) -> None:
        offenders = [
            str(path.relative_to(_ROOT))
            for path in self.frontendFiles()
            if path != _SRC / 'core' / 'backend.py'
            and 'initBackend(' in path.read_text(encoding='utf-8')
        ]
        self.assertEqual(offenders, [])

    def testFrontendHasNoDirectNeteaseDataEndpoint(self) -> None:
        offenders: list[str] = []
        for path in self.frontendFiles():
            text = path.read_text(encoding='utf-8')
            for marker in _DIRECT_ENDPOINT_MARKERS:
                if marker in text:
                    offenders.append(f'{path.relative_to(_ROOT)}: {marker}')
        self.assertEqual(offenders, [])

    def testMainStartsLocalServerAndUsesHttpBackend(self) -> None:
        text = (_SRC / 'main.py').read_text(encoding='utf-8')
        self.assertIn('ApiServer(NeteaseCloudMusicBackend())', text)
        self.assertIn('api_server.start()', text)
        self.assertIn('HttpBackend(api_server.url, api_server.token)', text)
        self.assertIn('initBackend(backend)', text)
        self.assertIn('api_server_obj.stop()', text)


if __name__ == '__main__':
    unittest.main()
