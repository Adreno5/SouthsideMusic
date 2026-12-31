from __future__ import annotations

import ctypes
import filecmp
import gzip
import hashlib
import html
import json
import logging
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import override
from urllib.error import URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent / 'src'))
    from core.crash_handler import installCrashHandler, installQtMessageHandler

    installCrashHandler()

from PySide6.QtCore import (
    QEasingCurve,
    QLocale,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QThread,
    QTimer,
    Signal,
)

if __name__ == '__main__':
    installQtMessageHandler()

from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

SCRIPT_DIR = Path(__file__).resolve().parent
PYTHON_EXE = SCRIPT_DIR / 'python' / 'python.exe'
FREE_THREADED_PYTHON_EXE = SCRIPT_DIR / 'freethreaded_python' / 'python.exe'
FULL_REQUIREMENTS = SCRIPT_DIR / 'full_requirements.txt'
MAIN_SCRIPT = SCRIPT_DIR / 'src' / 'main.py'
SITE_PACKAGES = PYTHON_EXE.parent / 'Lib' / 'site-packages'
DATA_DIR = SCRIPT_DIR / 'data'
PIP_CACHE_DIR = DATA_DIR / 'pip-cache'
PIP_WHEELHOUSE = DATA_DIR / 'pip-wheels'

PYSIDE_REQUIREMENT_NAMES = {
    'pyside6',
    'pyside6-addons',
    'pyside6-essentials',
    'shiboken6',
}
PYSIDE_REQUIRED_FILES = [
    Path('PySide6') / 'Qt6WebEngineCore.dll',
    Path('PySide6') / 'Qt6WebEngineWidgets.dll',
    Path('PySide6') / 'QtWebEngineCore.pyd',
    Path('PySide6') / 'QtWebEngineWidgets.pyd',
    Path('PySide6') / 'QtWebEngineProcess.exe',
    Path('PySide6') / 'resources' / 'qtwebengine_resources.pak',
]
MAX_WHEEL_DOWNLOAD_WORKERS = 8
PARALLEL_DOWNLOAD_THRESHOLD = 16
WHEEL_WATCH_INTERVAL = 0.25
DOWNLOAD_EMIT_INTERVAL = 0.25
PIP_RETRIES = '2'
PIP_TIMEOUT = '20'
HEARTBEAT_TICK_MS = 100
MIRROR_LATENCY_TIMEOUT = 3
FREE_THREADED_REQUIREMENT_NAMES = [
    'numpy',
    'scipy',
    'pillow',
    'pydub',
    'audioop-lts',
]
FREE_THREADED_IMPORT_CHECKS = {
    'audioop-lts': 'audioop',
    'numpy': 'numpy',
    'pillow': 'PIL',
    'pydub': 'pydub',
    'scipy': 'scipy',
}
PIP_SIZE_RE = re.compile(r'\((?P<size>\d+(?:\.\d+)?)\s*(?P<unit>bytes?|kB|KB|MB|GB)\)')
PIP_PROGRESS_RE = re.compile(
    r'(?P<downloaded>\d+(?:\.\d+)?)\s*(?P<down_unit>bytes?|kB|KB|MB|GB)'
    r'\s*/\s*'
    r'(?P<total>\d+(?:\.\d+)?)\s*(?P<total_unit>bytes?|kB|KB|MB|GB)'
)

PIP_NAME_RE = re.compile(r'^(?P<name>[A-Za-z0-9_.]+?)(?=-\d)')
PIP_SIZE_UNITS = {
    'byte': 1,
    'bytes': 1,
    'kb': 1000,
    'mb': 1000 * 1000,
    'gb': 1000 * 1000 * 1000,
}
# The native downloader replaces `pip download`; set SOUTHSIDE_NATIVE_DOWNLOAD=0
# to fall back to the pip path without editing code.
NATIVE_DOWNLOAD_ENV = 'SOUTHSIDE_NATIVE_DOWNLOAD'
WHEEL_INDEX_CACHE = DATA_DIR / 'wheel-index.json'
WHEEL_INDEX_TTL = 12 * 3600
NATIVE_DOWNLOAD_WORKERS = 8
INDEX_WORKERS = 8
INDEX_TIMEOUT = 45
MAX_CLOSURE_PACKAGES = 120
MAX_PARALLEL_RESOLVE = 12
# A failed extension import is often a transient DLL load; retry before
# declaring a package broken and blocking startup.
IMPORT_CHECK_ATTEMPTS = 3
IMPORT_CHECK_RETRY_DELAY = 1.0
IMPORT_CHECK_TIMEOUT = 120
# Mirrors that may serve the artifact paths their index advertises. Aliyun and
# Tencent answer those with 404, and Tsinghua/USTC answer many of them with 403,
# so the host actually used is probed once per run.
_ARTIFACT_CANDIDATES = (
    'https://pypi.mirrors.ustc.edu.cn',
    'https://pypi.tuna.tsinghua.edu.cn',
    'https://repo.huaweicloud.com',
    'https://mirrors.aliyun.com',
    'https://mirrors.cloud.tencent.com',
    'https://files.pythonhosted.org',
)
_ARTIFACT_PROBES = (
    'https://pypi.org/packages/44/6f/'
    '7120676b6d73228c96e17f1f794d8ab046fc910d781c8d151120c3f1569e/'
    'toml-0.10.2-py2.py3-none-any.whl',
    'https://pypi.org/packages/d1/d6/'
    '3965ed04c63042e047cb6a3e6ed1a63a35087b6a609aa3a15ed8ac56c221/'
    'colorama-0.4.6-py2.py3-none-any.whl',
    'https://pypi.org/packages/a7/03/'
    '921a3d3c75785aca9ebfbfcabfbc3a1be12e2ab5265deb026d55a5a3f83e/'
    'tqdm-4.70.1-py3-none-any.whl',
)
_ARTIFACT_PROBED = [False]
_WORKING_ARTIFACT_HOSTS: list[str] = []
_DEAD_ARTIFACT_HOSTS: set[str] = set()
_INDEX_HOST: list[str] = ['']
_ARTIFACT_PROBE_LOCK = threading.Lock()


def pickArtifactHost(timeout: float = 6.0) -> str:
    """Find mirrors that actually serve wheels, once per run.

    One probe file is not enough: some mirrors serve pure-python wheels but
    answer others with 403, which used to send every download down the slow
    fallback. Rank the hosts by how many sample wheels they return.
    """
    with _ARTIFACT_PROBE_LOCK:
        if _WORKING_ARTIFACT_HOSTS:
            return _WORKING_ARTIFACT_HOSTS[0]
        _ARTIFACT_PROBED[0] = True
        paths = [probe[probe.index('/packages/') :] for probe in _ARTIFACT_PROBES]

        def probe(host: str, path: str) -> bool:
            try:
                request = Request(
                    host + path,
                    headers={'User-Agent': 'SouthsideMusic'},
                )
                with urlopen(request, timeout=timeout) as response:
                    response.read(512)
                return True
            except (OSError, URLError) as e:
                _logger.debug('artifact host %s failed on a probe: %s', host, e)
                return False

        host_by_future = {}
        scores_by_host = {host: 0 for host in _ARTIFACT_CANDIDATES}
        with ThreadPoolExecutor(
            max_workers=min(24, len(_ARTIFACT_CANDIDATES) * len(paths))
        ) as executor:
            for host in _ARTIFACT_CANDIDATES:
                for path in paths:
                    host_by_future[executor.submit(probe, host, path)] = host
            for future in as_completed(host_by_future):
                if future.result():
                    scores_by_host[host_by_future[future]] += 1

        scores = sorted(
            ((score, host) for host, score in scores_by_host.items() if score > 0),
            reverse=True,
        )
        _WORKING_ARTIFACT_HOSTS.extend(host for _score, host in scores)
        for host in _ARTIFACT_CANDIDATES:
            if host not in _WORKING_ARTIFACT_HOSTS:
                _DEAD_ARTIFACT_HOSTS.add(host)
        if scores:
            _logger.info(
                'wheel downloads will use %s (%d sample wheels served)',
                scores[0][1],
                scores[0][0],
            )
        return _WORKING_ARTIFACT_HOSTS[0] if _WORKING_ARTIFACT_HOSTS else ''


def warmArtifactHost() -> None:
    """Probe the mirrors once, in the background, before the first download."""
    with _ARTIFACT_PROBE_LOCK:
        if _ARTIFACT_PROBED[0]:
            return
        _ARTIFACT_PROBED[0] = True
    threading.Thread(
        target=pickArtifactHost,
        daemon=True,
        name='southside-mirror-probe',
    ).start()


# Dependencies that ship with CPython and must never be fetched from an index.
_STDLIB_NAMES = {
    'argparse',
    'asyncio',
    'collections',
    'concurrent',
    'ctypes',
    'curses',
    'dataclasses',
    'decimal',
    'email',
    'enum',
    'functools',
    'hashlib',
    'html',
    'http',
    'importlib',
    'io',
    'json',
    'logging',
    'math',
    'multiprocessing',
    'os',
    'pathlib',
    'pickle',
    'queue',
    're',
    'select',
    'shutil',
    'signal',
    'socket',
    'sqlite3',
    'ssl',
    'statistics',
    'string',
    'subprocess',
    'sys',
    'tempfile',
    'threading',
    'time',
    'tkinter',
    'typing',
    'unittest',
    'urllib',
    'uuid',
    'warnings',
    'weakref',
    'xml',
    'zipfile',
    'zlib',
    'audioop',
}
SIMPLE_INDEX_ACCEPT = (
    'application/vnd.pypi.simple.v1+json, application/vnd.pypi.simple.v1+html'
)
INSTALLED_PACKAGES_SCRIPT = r"""
import importlib.metadata as metadata
import json
import sys

requested = None
if len(sys.argv) > 1:
    requested = {
        name.lower().replace('_', '-').replace('.', '-')
        for name in json.loads(sys.argv[1])
    }
packages = []
for distribution in metadata.distributions():
    name = distribution.metadata.get('Name') or getattr(distribution, 'name', '')
    normalized = name.lower().replace('_', '-').replace('.', '-') if name else ''
    if name and (requested is None or normalized in requested):
        packages.append({'name': name, 'version': distribution.version})
print(json.dumps(packages))
"""
MISSING_IMPORTS_SCRIPT = r"""
import importlib
import json
import sys

module_map = json.loads(sys.argv[1])
missing = []
for package_name, module_name in module_map.items():
    try:
        importlib.import_module(module_name)
    except Exception as e:
        print(f'{package_name}: {type(e).__name__}: {e}', file=sys.stderr)
        missing.append(package_name)
print(json.dumps(missing))
"""

logging.getLogger().setLevel(logging.DEBUG)
_bootstrap_log_handler = logging.StreamHandler()
_bootstrap_log_handler.setFormatter(
    logging.Formatter(
        '%(asctime)s [%(levelname)s] %(name)s: %(message)s', datefmt='%H:%M:%S'
    )
)
logging.getLogger().addHandler(_bootstrap_log_handler)
_logger = logging.getLogger('bootstrap')

MIRRORS: dict[str, str] = {
    'PyPI': 'https://pypi.org/simple/',
    'Tsinghua': 'https://pypi.tuna.tsinghua.edu.cn/simple/',
    'Aliyun': 'https://mirrors.aliyun.com/pypi/simple/',
    'Tencent': 'https://mirrors.cloud.tencent.com/pypi/simple/',
    'USTC': 'https://pypi.mirrors.ustc.edu.cn/simple/',
    'Huawei': 'https://repo.huaweicloud.com/repository/pypi/simple/',
}

MIRROR_LABELS_ZH: dict[str, str] = {
    'PyPI': 'PyPI 官方源',
    'Tsinghua': '清华大学',
    'Aliyun': '阿里云',
    'Tencent': '腾讯云',
    'USTC': '中国科技大学',
    'Huawei': '华为云',
}


def hideInheritedConsole() -> None:
    if os.name != 'nt' or not PYTHON_EXE.is_file():
        return
    kernel32 = ctypes.windll.kernel32
    hwnd = kernel32.GetConsoleWindow()
    if not hwnd:
        return
    process_ids = (ctypes.c_uint32 * 8)()
    if kernel32.GetConsoleProcessList(process_ids, 8) <= 2:
        ctypes.windll.user32.ShowWindow(hwnd, 0)


def runMain() -> None:
    bwindow.task.emit(bwindow.hide)

    _logger.debug('spawning main: %s %s', PYTHON_EXE, MAIN_SCRIPT)
    creationflags = 0
    if os.name == 'nt':
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    proc = subprocess.Popen(
        [str(PYTHON_EXE), str(MAIN_SCRIPT)],
        # The app root, not src/: main.py reads fonts/, icons/ and data/ through
        # relative paths. MAIN_SCRIPT is absolute and main.py puts its own folder
        # on sys.path, so imports do not depend on this.
        cwd=str(SCRIPT_DIR),
        creationflags=creationflags,
    )
    proc.wait()
    if proc.returncode != 0:
        _logger.error('main.py exited with code %d', proc.returncode)
        bwindow.startupFailed.emit(proc.returncode)
        return
    bwindow.task.emit(app.quit)


class RequirementInfo:
    def __init__(self, name: str, version: str = '', specifier: str = '') -> None:
        self.name = name
        self.version = version
        self.specifier = specifier

    name: str
    version: str
    specifier: str

    def wheelLabel(self, python_exe: Path) -> str:
        if python_exe == FREE_THREADED_PYTHON_EXE:
            return f'{self.name} (no-GIL)'
        return self.name


def stagedWheelPath(wheel: WheelFile) -> Path:
    """Where a wheel downloaded for its metadata is kept for reuse.

    Reading METADATA needs the wheel, and the download phase needs it too, so
    keep one copy instead of fetching everything twice.
    """
    key = hashlib.sha256(wheel.url.encode('utf-8')).hexdigest()[:20]
    directory = DATA_DIR / 'meta-wheels'
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f'{key}-{wheel.filename}'


@dataclass
class WheelFile:
    filename: str
    url: str
    sha256: str
    version: str
    requires_python: str
    size: int = 0
    path: Path | None = None
    staged_path: Path | None = None
    metadata_url: str = ''
    metadata_hash: str = ''
    on_progress: Callable[[int | None], None] | None = None


class WheelIndex:
    """Reads a PEP 691 simple index and resolves pinned requirements to wheels."""

    def __init__(
        self,
        mirror_url: str,
        python_exe: Path,
        env: dict[str, str] | None = None,
    ) -> None:
        self.mirror_url = mirror_url
        self.python_exe = python_exe
        self.env = env
        self._entries: dict[str, dict] = {}
        self._tag_cache: list[tuple[str, str, str]] | None = None
        self._interpreter_tag = 'py3'
        self._version_cache: str | None = None
        self._requirement: RequirementInfo | None = None
        self._cache_lock = threading.Lock()
        self._metadata_cache: dict[str, bytes | None] = {}
        self._metadata_lock = threading.Lock()
        self._metadata_locks: dict[str, threading.Lock] = {}
        self._resolve_cache: dict[tuple[str, str, str], WheelFile] = {}
        self._resolve_lock = threading.Lock()
        self._session_files: dict[str, list[dict]] = {}
        self._fetch_locks: dict[str, threading.Lock] = {}
        self._tag_sets: tuple[frozenset[str], frozenset[str], frozenset[str]] | None = (
            None
        )
        self._tag_sets_lock = threading.Lock()
        self._loadCache()

    def _loadCache(self) -> None:
        self._entries = self._readCacheEntries()

    @staticmethod
    def _readCacheEntries() -> dict[str, dict]:
        try:
            payload = json.loads(WHEEL_INDEX_CACHE.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(payload, dict):
            return {}
        entries = payload.get('entries')
        return entries if isinstance(entries, dict) else {}

    @staticmethod
    def _writeCacheEntries(entries: dict[str, dict]) -> None:
        try:
            WHEEL_INDEX_CACHE.parent.mkdir(parents=True, exist_ok=True)
            WHEEL_INDEX_CACHE.write_text(
                json.dumps({'version': 1, 'entries': entries}),
                encoding='utf-8',
            )
        except OSError as e:
            _logger.debug('could not persist wheel index cache: %s', e)

    def _cachedFiles(self, key: str) -> list[dict] | None:
        entry = self._entries.get(key)
        if not isinstance(entry, dict):
            return None
        stamp = entry.get('time')
        if not isinstance(stamp, (int, float)) or time.time() - stamp > WHEEL_INDEX_TTL:
            return None
        files = entry.get('files')
        return files if isinstance(files, list) else None

    def compatibilityTags(self) -> list[tuple[str, str, str]]:
        if self._tag_cache is not None:
            return self._tag_cache
        script = (
            'import json, sysconfig\n'
            'platform_tag = sysconfig.get_platform()\n'
            'platform_tag = platform_tag.replace("-", "_").replace(".", "_")\n'
            'print(json.dumps({\n'
            '  "py": sysconfig.get_config_var("py_version_nodot"),\n'
            '  "gil": int(bool(sysconfig.get_config_var("Py_GIL_DISABLED"))),\n'
            '  "platform": platform_tag,\n'
            '}))\n'
        )
        interpreter_tag = 'py3'
        platform_tag = 'any'
        gil_disabled = False
        try:
            completed = subprocess.run(
                [str(self.python_exe), '-c', script],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=20,
                env=self.env,
            )
            if completed.returncode == 0:
                data = json.loads(completed.stdout.strip().splitlines()[-1])
                interpreter_tag = f'cp{data.get("py") or "3"}'
                gil_disabled = bool(data.get('gil'))
                raw_platform = str(data.get('platform') or '')
                platform_tag = raw_platform or platform_tag
        except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
            pass
        abi_tag = f'{interpreter_tag}t' if gil_disabled else interpreter_tag
        self._interpreter_tag = interpreter_tag
        tags = [
            (interpreter_tag, abi_tag, platform_tag),
            (interpreter_tag, abi_tag, 'any'),
            ('py3', 'none', platform_tag),
            ('py3', 'none', 'any'),
            ('py2.py3', 'none', 'any'),
        ]
        self._tag_cache = tags
        return tags

    def _fetchFiles(self, package: str) -> list[dict] | None:
        key = f'{_indexCacheKey(self.mirror_url)}:{package}'
        with self._cache_lock:
            if key in self._session_files:
                return self._session_files[key]
            fetch_lock = self._fetch_locks.setdefault(key, threading.Lock())

        with fetch_lock:
            with self._cache_lock:
                if key in self._session_files:
                    return self._session_files[key]
            files = self._fetchFilesUncached(package, key)
            if files is not None:
                with self._cache_lock:
                    self._session_files[key] = files
            return files

    def _fetchFilesUncached(self, package: str, key: str) -> list[dict] | None:
        payload = None
        candidates = [
            urljoin(self.mirror_url, f'{package}/'),
            urljoin(canonicalSimpleUrl(self.mirror_url), f'{package}/'),
        ]
        for candidate in dict.fromkeys(candidates):
            try:
                payload = fetchBytes(
                    candidate,
                    SIMPLE_INDEX_ACCEPT,
                    timeout=INDEX_TIMEOUT,
                )
                break
            except Exception as e:
                _logger.debug(
                    'simple index miss for %s at %s: %s',
                    package,
                    candidate,
                    e,
                )
        if payload is None:
            return self._cachedFiles(key)
        try:
            files = _parseSimpleJson(payload)
        except (ValueError, UnicodeDecodeError):
            # A mirror may answer with HTML even when JSON was requested.
            _logger.debug('simple index for %s is not JSON, using HTML', package)
            files = _parseSimpleHtml(payload)
        except Exception as e:
            _logger.debug('simple index parse failed for %s: %s', package, e)
            return self._cachedFiles(key)
        if not files:
            files = _parseSimpleHtml(payload)
        files = [
            dict(entry, url=_absoluteUrl(self.mirror_url, entry['url']))
            for entry in files
        ]
        if not files:
            return None
        if not any(entry.get('metadata') for entry in files):
            # An old-style simple index carries no PEP 658 metadata, which would
            # force a full wheel download for every dependency read.
            markers = self._canonicalMetadata(package)
            for entry in files:
                marker = markers.get(entry['filename'])
                if marker is not None:
                    entry['metadata'], entry['metadata_from'] = marker
        # Big projects publish megabytes of index; cache only the wheels this
        # interpreter could install so the file stays small and fast to read.
        filtered = self._filterFiles(files)
        with self._cache_lock:
            cached = self._cachedFiles(key) or []
            merged = {entry['filename']: entry for entry in cached}
            for entry in filtered:
                merged[entry['filename']] = entry
            self._entries[key] = {
                'files': list(merged.values()),
                'time': time.time(),
            }
            self._writeCacheEntries(self._entries)
        return filtered

    def _canonicalMetadata(self, package: str) -> dict[str, tuple[str, str]]:
        """PEP 658 markers from the canonical index, keyed by file name.

        A mirror that publishes an old-style simple index advertises no
        dist-info-metadata, so every wheel would have to be downloaded in full
        before its dependencies are known. The canonical index publishes the
        marker for the very same artifact.
        """
        base = canonicalSimpleUrl(self.mirror_url)
        if base == self.mirror_url:
            return {}
        try:
            payload = fetchBytes(
                urljoin(base, f'{package}/'),
                SIMPLE_INDEX_ACCEPT,
                timeout=INDEX_TIMEOUT,
            )
        except Exception as e:
            _logger.debug('canonical metadata index miss for %s: %s', package, e)
            return {}
        try:
            entries = _parseSimpleJson(payload)
        except (ValueError, UnicodeDecodeError):
            entries = _parseSimpleHtml(payload)
        except Exception as e:
            _logger.debug('canonical index parse failed for %s: %s', package, e)
            return {}
        if not entries:
            entries = _parseSimpleHtml(payload)
        return {
            entry['filename']: (
                entry['metadata'],
                _absoluteUrl(base, entry['url']).split('#', 1)[0],
            )
            for entry in entries
            if entry.get('metadata')
        }

    def _filterFiles(self, files: list[dict]) -> list[dict]:
        """Keep only wheels this interpreter can install."""
        return [
            entry
            for entry in files
            if entry.get('filename', '').endswith('.whl')
            and self.matchesTags(entry['filename'])
            and self._matchesPython(entry.get('requires_python') or '')
        ]

    def resolveCached(self, requirement: RequirementInfo) -> WheelFile | None:
        """Resolve using only the on-disk cache, without touching the network."""
        key = (
            f'{_indexCacheKey(self.mirror_url)}:'
            f'{normalizePackageName(requirement.name)}'
        )
        files = self._cachedFiles(key)
        if not files:
            return None
        return self._pick(files, requirement)

    def _pick(
        self,
        files: list[dict],
        requirement: RequirementInfo,
    ) -> WheelFile | None:
        package = normalizePackageName(requirement.name)
        candidates = [
            entry
            for entry in files
            if self._matchesDistribution(entry['filename'], package)
            and self._matchesVersion(entry['filename'], requirement.version)
        ]
        if not candidates:
            return None
        # Prefer the most specific platform tag (cp314-win_amd64 over py3-none-any).
        candidates.sort(key=lambda entry: self._tagScore(entry['filename']))
        best = candidates[-1]
        hashes = best.get('hashes') or {}
        # The hash fragment is metadata, not part of the request URL.
        download_url = best['url'].split('#', 1)[0]
        # PEP 658 publishes the distribution metadata beside the wheel itself, so
        # an entry whose marker came from another index keeps that host's URL.
        metadata_base = str(best.get('metadata_from') or download_url)
        return WheelFile(
            filename=best['filename'],
            url=download_url,
            sha256=str(hashes.get('sha256') or parseHashFragment(best['url'])),
            version=requirement.version,
            requires_python=best.get('requires_python') or '',
            size=int(best.get('size') or 0),
            metadata_url=f'{metadata_base}.metadata' if best.get('metadata') else '',
            metadata_hash=_metadataHash(best.get('metadata')),
        )

    def resolve(self, requirement: RequirementInfo) -> WheelFile | None:
        package = normalizePackageName(requirement.name)
        files = self._fetchFiles(package)
        if files is None:
            return None
        return self._pick(files, requirement)

    def wheelVersions(self, package: str) -> dict[str, str]:
        """Map version -> file name for every wheel this interpreter can use."""
        files = self._fetchFiles(package)
        if files is None:
            return {}
        versions: dict[str, str] = {}
        for entry in files:
            filename = entry.get('filename') or ''
            if not self._matchesDistribution(filename, package):
                continue
            versions.setdefault(_wheelVersion(filename), filename)
        return versions

    def resolveBest(self, requirement: RequirementInfo) -> WheelFile | None:
        """Pick the newest wheel matching a version range, like a resolver."""
        package = normalizePackageName(requirement.name)
        key = (package, requirement.version, requirement.specifier)
        with self._resolve_lock:
            cached = self._resolve_cache.get(key)
        if cached is not None:
            return cached
        versions = self.wheelVersions(package)
        if not versions:
            return None
        usable = [
            version
            for version in versions
            if versionSpecifierAllows(requirement.specifier, version)
        ]
        if not usable:
            return None
        best = max(usable, key=versionKey)
        wheel = self.resolve(RequirementInfo(requirement.name, best))
        if wheel is not None:
            with self._resolve_lock:
                self._resolve_cache[key] = wheel
        return wheel

    def wheelMetadata(self, wheel: WheelFile) -> bytes | None:
        key = wheel.path.as_posix() if wheel.path is not None else wheel.url
        with self._metadata_lock:
            if key in self._metadata_cache:
                return self._metadata_cache[key]
            fetch_lock = self._metadata_locks.setdefault(key, threading.Lock())
        with fetch_lock:
            with self._metadata_lock:
                if key in self._metadata_cache:
                    return self._metadata_cache[key]
            metadata = self._fetchMetadata(wheel)
            with self._metadata_lock:
                self._metadata_cache[key] = metadata
            return metadata

    def _fetchMetadata(self, wheel: WheelFile) -> bytes | None:
        if wheel.metadata_url:
            # PEP 658: a few kilobytes instead of the whole wheel.
            try:
                payload = fetchBytes(
                    wheel.metadata_url,
                    'text/plain',
                    timeout=INDEX_TIMEOUT,
                )
                if not wheel.metadata_hash or _matchesHash(
                    payload, wheel.metadata_hash
                ):
                    return payload
                _logger.debug('metadata hash mismatch for %s', wheel.filename)
            except Exception as e:
                _logger.debug(
                    'metadata fetch failed for %s: %s',
                    wheel.filename,
                    e,
                )
        return self._metadataFromWheel(wheel)

    def _metadataFromWheel(self, wheel: WheelFile) -> bytes | None:
        archive = None
        metadata: bytes | None = None
        source = wheel.path
        reuse = stagedWheelPath(wheel) if source is None else None
        try:
            if source is None:
                if reuse is None:
                    return None
                if (
                    not reuse.exists()
                    or not looksLikeWheel(reuse)
                    or not verifyWheelHash(reuse, wheel.sha256)
                ):
                    downloadWheelTo(wheel, reuse, wheel.filename)
                source = reuse
                wheel.staged_path = reuse
            archive = zipfile.ZipFile(source)
            for entry in archive.namelist():
                if entry.endswith('.dist-info/METADATA'):
                    metadata = archive.read(entry)
                    break
        except Exception as e:
            _logger.debug('could not read metadata for %s: %s', wheel.filename, e)
        finally:
            if archive is not None:
                archive.close()
        return metadata

    def _matchesDistribution(self, filename: str, package: str) -> bool:
        parts = filename.split('-')
        return bool(parts) and normalizePackageName(parts[0]) == package

    def _matchesVersion(self, filename: str, version: str) -> bool:
        if not version:
            return True
        parts = filename.split('-')
        return len(parts) > 1 and parts[1] == version

    def matchesTags(self, filename: str) -> bool:
        stem = filename.removesuffix('.whl')
        parts = stem.split('-')
        if len(parts) < 5:
            return False
        interpreter_tag, abi_tag, platform_tag = parts[-3], parts[-2], parts[-1]
        if not self._interpreterFits(interpreter_tag):
            return False
        if not self._abiFits(abi_tag):
            return False
        return self._platformFits(platform_tag)

    def _interpreterFits(self, tag: str) -> bool:
        allowed, _abi_tags, _platform_tags = self._tagSets()
        if tag in allowed:
            return True
        # Pip accepts older cp3xx tags as candidates; the ABI check below decides
        # whether the wheel actually fits.
        for part in tag.split('.'):
            if part in allowed:
                return True
            if not part.startswith('cp') or not self._interpreter_tag.startswith('cp'):
                continue
            if part.endswith('t') != self._interpreter_tag.endswith('t'):
                continue
            try:
                older = int(part[2:5])
                mine = int(self._interpreter_tag[2:5])
            except ValueError:
                continue
            if older <= mine:
                return True
        return False

    def _abiFits(self, tag: str) -> bool:
        if tag == 'none':
            return True
        # abi3 wheels work on CPython 3.2 and newer.
        if tag == 'abi3':
            return self._interpreter_tag.startswith('cp')
        # Match pip exactly here: a cp39 (or even cp313) wheel does not install
        # on cp314 unless its ABI tag is abi3.
        _interpreter_tags, allowed, _platform_tags = self._tagSets()
        return tag in allowed

    def _platformFits(self, tag: str) -> bool:
        _interpreter_tags, _abi_tags, allowed = self._tagSets()
        for part in tag.split('.'):
            if part == 'any' or part in allowed:
                return True
        return False

    def _tagSets(
        self,
    ) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
        with self._tag_sets_lock:
            if self._tag_sets is None:
                tags = self.compatibilityTags()
                self._tag_sets = (
                    frozenset(want for want, _abi, _platform in tags),
                    frozenset(abi for _want, abi, _platform in tags),
                    frozenset(platform for _want, _abi, platform in tags),
                )
            return self._tag_sets

    def _tagScore(self, filename: str) -> int:
        stem = filename.removesuffix('.whl')
        parts = stem.split('-')
        if len(parts) < 3:
            return 0
        platform_tag = parts[-1]
        if platform_tag != 'any':
            return 2
        return 1

    def _matchesPython(self, requires_python: str) -> bool:
        if not requires_python:
            return True
        return self._versionSatisfies(
            requires_python,
            '.'.join(self._targetVersion().split('.')[:2]),
        )

    @staticmethod
    def _versionSatisfies(spec: str, version: str) -> bool:
        """Minimal check for the >=3.x,<3.y forms mirrors actually publish."""
        target = tuple(int(part) for part in version.split('.') if part.isdigit())
        if not target:
            return True
        for item in spec.split(','):
            item = item.strip()
            match = re.match(r'(==|!=|>=|<=|>|<)\s*(\d+(?:\.\d+)*)', item)
            if match is None:
                continue
            operator, raw = match.group(1), match.group(2)
            bound = tuple(int(part) for part in raw.split('.') if part.isdigit())
            # Compare only the parts the bound specifies.
            left = target[: len(bound)]
            if operator in ('>=', '>=') and not left >= bound:
                return False
            if operator == '>' and not left > bound:
                return False
            if operator == '<=' and not left <= bound:
                return False
            if operator == '<' and not left < bound:
                return False
            if operator == '==' and left != bound:
                return False
            if operator == '!=' and left == bound:
                return False
        return True

    def _targetVersion(self) -> str:
        if self._version_cache is None:
            self._version_cache = '3.14'
            try:
                completed = subprocess.run(
                    [
                        str(self.python_exe),
                        '-c',
                        'import platform; print(platform.python_version())',
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=20,
                    env=self.env,
                )
                if completed.returncode == 0:
                    self._version_cache = completed.stdout.strip().splitlines()[-1]
            except (OSError, subprocess.TimeoutExpired, IndexError):
                pass
        return self._version_cache


def _wheelVersion(filename: str) -> str:
    stem = filename.removesuffix('.whl')
    parts = stem.split('-')
    return parts[1] if len(parts) > 1 else ''


def versionKey(version: str) -> tuple:
    """Sort key that handles the numeric versions mirrors publish.

    The release segments are zero padded three wide so "2.10" sorts after
    "2.9", which plain string comparison gets wrong.
    """
    release: list[int] = []
    suffix = ''
    for part in re.split(r'[.\-_+]', version):
        if not part:
            continue
        if part.isdigit():
            release.append(int(part))
        else:
            suffix = suffix or part
    return (tuple(release), suffix)


def _releaseOf(key: tuple) -> tuple[int, ...]:
    return key[0]


def _sameRelease(left: tuple, right: tuple) -> bool:
    """PEP 440 equality: 1.4 and 1.4.0 are the same version."""
    left_release = list(_releaseOf(left))
    right_release = list(_releaseOf(right))
    width = max(len(left_release), len(right_release))
    left_release += [0] * (width - len(left_release))
    right_release += [0] * (width - len(right_release))
    return left_release == right_release


def versionSpecifierAllows(specifier: str, version: str) -> bool:
    """Check the comma separated specifiers that appear in Requires-Dist."""
    if not specifier:
        return True
    for item in specifier.split(','):
        item = item.strip()
        match = re.match(r'(===|==|!=|>=|<=|~=|>|<)\s*([0-9][0-9A-Za-z.\-_+]*)', item)
        if match is None:
            continue
        operator, bound = match.group(1), match.group(2)
        left, right = versionKey(version), versionKey(bound)
        if operator in ('==', '==='):
            if not _sameRelease(left, right):
                return False
        elif operator == '!=':
            if _sameRelease(left, right):
                return False
        elif (
            operator == '>='
            and left < right
            or operator == '<='
            and left > right
            or operator == '>'
            and left <= right
            or operator == '<'
            and left >= right
        ):
            return False
        elif operator == '~=':
            if left < right:
                return False
            # ~=1.4.2 means >=1.4.2 and ==1.4.*
            prefix = _releaseOf(right)[:-1]
            if _releaseOf(left)[: len(prefix)] != prefix:
                return False
    return True


def versionMatchesPin(pin: str, version: str) -> bool:
    """Match "==1.4" style pins, where 1.4 also means 1.4.0."""
    return _sameRelease(versionKey(version), versionKey(pin))


def requirementNames(requirement: str) -> str:
    """Strip extras, specifiers and markers: "anyio<5,>=3.5 ; extra == 'x'"."""
    return re.split(r'[<>=!~\[;]', requirement.split(';', 1)[0], maxsplit=1)[0].strip()


def parseWheelRequirements(metadata: bytes) -> list[str]:
    """Read Requires-Dist, decoding the metadata's own encoding."""
    text = metadata.decode('utf-8', 'replace')
    requires: list[str] = []
    in_requires = False
    for line in text.splitlines():
        if line.startswith('Requires-Dist:'):
            requires.append(line.split(':', 1)[1].strip())
            in_requires = True
        elif in_requires and line.startswith((' ', '\t')):
            continue
        elif line.strip():
            in_requires = False
    return [item for item in requires if item]


def appliesToThisEnvironment(requirement: str) -> bool:
    """Evaluate a Requires-Dist environment marker.

    Markers like "extra == 'brotli'" or "sys_platform != 'win32'" mean the
    dependency is not wanted; fetching them pulled in brotlicffi and cffi.
    """
    if ';' not in requirement:
        return True
    marker = requirement.split(';', 1)[1].strip().lower()
    if not marker:
        return True
    result = _evaluateMarker(marker)
    # Only drop a dependency when a clause is definitely false.
    return result is not False


def _evaluateMarker(marker: str) -> bool | None:
    """Best effort PEP 508 marker check for the current platform."""
    any_unknown = False
    for part in re.split(r'\bor\b', marker):
        and_result: bool | None = True
        for clause in re.split(r'\band\b', part):
            clause = clause.strip()
            if not clause:
                continue
            evaluated = _evaluateClause(clause)
            if evaluated is False:
                and_result = False
                break
            if evaluated is None and and_result is True:
                and_result = None
        if and_result is True:
            return True
        if and_result is None:
            any_unknown = True
    # Unknown wins over false: dropping a needed dependency breaks the install,
    # while fetching an unneeded one only costs a little bandwidth.
    return None if any_unknown else False


def _evaluateClause(clause: str) -> bool | None:
    clause = clause.strip().strip('()').strip()
    match = re.match(
        r'(?P<left>[a-z_]+)\s*(?P<op>==|!=|<=|>=|<|>|~=)\s*'
        r"[\"'](?P<right>[^\"']*)[\"']",
        clause,
    )
    if match is None:
        # "extra == 'x'" style clauses with no marker on the left.
        match = re.match(
            r"[\"'](?P<right>[^\"']*)[\"']\s*(?P<op>==|!=)\s*(?P<left>[a-z_]+)",
            clause,
        )
        if match is None:
            return None
    variable = match.group('left')
    operator = match.group('op')
    value = match.group('right')
    if variable == 'extra':
        # We never request extras, so an extra clause is simply not satisfied.
        return operator == '!=' and value != ''
    actual = _MARKER_ENVIRONMENT.get(variable)
    if actual is None:
        return None
    if variable == 'python_version':
        actual = '.'.join(actual.split('.')[:2])
    if operator in ('==', '~='):
        return (
            actual == value
            or actual.startswith(value + '.')
            or actual.lower() == value.lower()
        )
    if operator == '!=':
        return not (
            actual == value
            or actual.startswith(value + '.')
            or actual.lower() == value.lower()
        )
    if operator in ('<', '<=', '>', '>='):
        try:
            left = tuple(int(part) for part in actual.split('.') if part.isdigit())
            right = tuple(int(part) for part in value.split('.') if part.isdigit())
        except ValueError:
            return None
        if not left or not right:
            return None
        width = max(len(left), len(right))
        left += (0,) * (width - len(left))
        right += (0,) * (width - len(right))
        if operator == '<':
            return left < right
        if operator == '<=':
            return left <= right
        if operator == '>':
            return left > right
        return left >= right
    return None


_MARKER_ENVIRONMENT: dict[str, str] = {
    'os_name': 'nt' if os.name == 'nt' else 'posix',
    'sys_platform': 'win32' if os.name == 'nt' else 'linux',
    'platform_system': 'Windows' if os.name == 'nt' else 'Linux',
    'platform_machine': platform.machine(),
    'platform_python_implementation': 'CPython',
    'python_version': '.'.join(platform.python_version_tuple()[:2]),
    'python_full_version': platform.python_version(),
    'implementation_name': 'cpython',
}


def requirementSpecifier(requirement: str) -> str:
    """Extract "(>=1,<2)" from "name>=1,<2"."""
    body = requirement.split(';', 1)[0]
    match = re.match(r'^[A-Za-z0-9._\-]+\s*(?P<spec>[<>=!~].*)$', body.strip())
    if match is None:
        return ''
    return match.group('spec').strip()


@dataclass
class _DownloadSpeedState:
    last_bytes: int
    last_time: float
    bytes_per_second: float = 0.0
    last_emit: float = 0.0
    samples: list[tuple[float, int]] = field(default_factory=list)


# Each phase owns a slice of the overall 0-100 bar. The slices are contiguous
# so the top bar always advances from start to finish.
PHASE_LAYOUT: dict[str, tuple[float, float, str, str]] = {
    'prepare': (0.0, 3.0, '正在准备依赖环境…', 'Preparing dependency environment...'),
    'audit': (3.0, 12.0, '正在检查已安装的库…', 'Checking installed packages...'),
    'resolve': (12.0, 30.0, '正在解析依赖…', 'Resolving dependencies...'),
    'download': (30.0, 78.0, '正在下载 wheel…', 'Downloading wheels...'),
    'install': (78.0, 96.0, '正在安装依赖…', 'Installing dependencies...'),
    'verify': (96.0, 99.0, '正在做最后检查…', 'Running a final check...'),
    'start': (99.0, 100.0, '正在启动 SouthsideMusic…', 'Starting SouthsideMusic...'),
}
SLOT_POOL_SIZE = 8
# Phases that measure themselves; the fade ticker must not fight their numbers.
PHASES_WITH_REAL_PROGRESS = frozenset({'resolve', 'download', 'install'})


class FlowLayout(QLayout):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setSpacing(5)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            item = self._items.pop(index)
            self.invalidate()
            return item
        return None

    def expandingDirections(self) -> Qt.Orientations:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._doLayout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._doLayout(rect, False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize(0, 0)
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(
            margins.left() + margins.right(), margins.top() + margins.bottom()
        )
        return size

    def removeWidget(self, widget: QWidget) -> bool:
        for index, item in enumerate(self._items):
            if item.widget() is widget:
                self.takeAt(index)
                widget.setParent(None)
                return True
        return False

    def _doLayout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        x = effective.x()
        y = effective.y()
        line_height = 0
        spacing = self.spacing()
        for item in self._items:
            widget = item.widget()
            if widget is None:
                continue
            next_x = x + item.sizeHint().width() + spacing
            if next_x - spacing > effective.right() and line_height > 0:
                x = effective.x()
                y += line_height + spacing
                next_x = x + item.sizeHint().width() + spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), item.sizeHint()))
            x = next_x
            line_height = max(line_height, item.sizeHint().height())
        return y + line_height - rect.y() + margins.bottom()


class StagePool(QFrame):
    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName('pipelineStage')
        self.setMinimumWidth(136)
        self.setFixedHeight(164)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.title = QLabel(title)
        self.title.setObjectName('stageTitle')
        self.count = QLabel('0')
        self.count.setObjectName('stageCount')
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.title)
        header.addStretch(1)
        header.addWidget(self.count)
        self.flow_widget = QWidget()
        self.flow_widget.setObjectName('pipelineFlow')
        self.flow = FlowLayout(self.flow_widget)
        self.flow.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea(self)
        self.scroll.setObjectName('pipelineScroll')
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.flow_widget)
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(8, 8, 8, 6)
        self.layout.setSpacing(6)
        self.layout.addLayout(header)
        self.layout.addWidget(self.scroll, 1)
        self.chips: dict[str, QLabel] = {}

    def addChip(self, name: str, chip: QLabel) -> None:
        existing = self.chips.get(name)
        if existing is chip:
            self._updateCount()
            return
        if existing is not None:
            self.flow.removeWidget(existing)
        self.chips[name] = chip
        self.flow.addWidget(chip)
        self._updateCount()
        self._updateFlowHeight()

    def removeChip(self, name: str) -> QLabel | None:
        chip = self.chips.pop(name, None)
        if chip is not None:
            self.flow.removeWidget(chip)
            self._updateCount()
            self._updateFlowHeight()
        return chip

    def _updateCount(self) -> None:
        self.count.setText(str(len(self.chips)))

    def _updateFlowHeight(self) -> None:
        width = max(1, self.scroll.viewport().width())
        self.flow_widget.setMinimumHeight(self.flow.heightForWidth(width))

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        QTimer.singleShot(0, self._updateFlowHeight)


class PipelineBoard(QWidget):
    STAGES = ('queue', 'resolve', 'download', 'install', 'done')

    def __init__(
        self, invoke: Callable[..., None], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._invoke = invoke
        self.phase = ''
        self._chips: dict[str, QLabel] = {}
        self._pools: dict[str, StagePool] = {}
        self._animations: dict[str, tuple[QPropertyAnimation, QLabel]] = {}
        self._chip_stages: dict[str, str] = {}
        self._resize_pending = False
        self._height_resize_enabled = True
        if _IS_CHINESE[0]:
            titles = {
                'queue': '排队',
                'resolve': '解析',
                'download': '下载 wheel',
                'install': '安装 wheel',
                'done': '完成',
            }
        else:
            titles = {
                'queue': 'Queue',
                'resolve': 'Resolve',
                'download': 'Download',
                'install': 'Install',
                'done': 'Done',
            }
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        for index, stage in enumerate(self.STAGES):
            pool = StagePool(titles[stage], self)
            self._pools[stage] = pool
            row.addWidget(pool, 1)
            if index != len(self.STAGES) - 1:
                arrow = QLabel('➜')
                arrow.setObjectName('pipelineArrow')
                arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
                row.addWidget(arrow)

    def reset(self, packages: list[str]) -> None:
        self._invoke(self._applyReset, list(dict.fromkeys(packages)))

    def _applyReset(self, packages: list[str]) -> None:
        for animation, ghost in self._animations.values():
            animation.stop()
            animation.deleteLater()
            ghost.deleteLater()
        self._animations.clear()
        self._chip_stages.clear()
        for stage in self._pools.values():
            for name in list(stage.chips):
                chip = stage.removeChip(name)
                if chip is not None:
                    chip.deleteLater()
        self._chips.clear()
        for name in packages:
            self._applyMove(name, 'queue', '')

    def ensurePackage(self, name: str) -> None:
        self._invoke(self._applyEnsure, name)

    def _applyEnsure(self, name: str) -> None:
        if name not in self._chips:
            self._applyMove(name, 'queue', '')

    def movePackage(self, name: str, stage: str, detail: str = '') -> None:
        if stage not in self.STAGES:
            stage = 'done'
        self._invoke(self._applyMove, name, stage, detail)

    def _applyMove(
        self, name: str, stage: str, detail: str, percent: float | None = None
    ) -> None:
        target = self._pools[stage]
        chip = self._chips.get(name)
        new_chip = chip is None
        previous_stage = self._chip_stages.get(name)
        stage_changed = previous_stage is not None and previous_stage != stage
        old_global: QPoint | None = None
        if chip is None:
            chip = QLabel(name)
            chip.setObjectName('packageChip')
            chip.setMinimumHeight(22)
            chip.setMaximumWidth(124)
            chip.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self._chips[name] = chip
        elif stage_changed:
            previous_animation = self._animations.pop(name, None)
            if previous_animation is not None:
                animation, ghost = previous_animation
                old_global = ghost.mapToGlobal(QPoint(0, 0))
                animation.stop()
                animation.deleteLater()
                ghost.deleteLater()
            elif chip.isVisible():
                old_global = chip.mapToGlobal(QPoint(0, 0))
                if previous_stage is not None:
                    source_view = self._pools[previous_stage].scroll.viewport()
                    source_rect = QRect(
                        source_view.mapToGlobal(QPoint(0, 0)), source_view.size()
                    )
                    if not source_rect.contains(old_global):
                        old_global = source_view.mapToGlobal(QPoint(4, 4))
        for pool in self._pools.values():
            if name in pool.chips and pool is not target:
                pool.removeChip(name)
        bar = chip.findChild(QProgressBar)
        if stage == 'download':
            if bar is None:
                bar = QProgressBar(chip)
                bar.setObjectName('wheelProgress')
                bar.setTextVisible(False)
                bar.setFixedHeight(3)
                bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                layout = QVBoxLayout(chip)
                layout.setContentsMargins(0, 0, 0, 0)
                layout.addWidget(bar, 0, Qt.AlignmentFlag.AlignBottom)
            if new_chip or stage_changed:
                chip.setAlignment(
                    Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
                )
                chip.setMinimumWidth(54)
                bar.show()
            bar.setRange(0, 0 if percent is None else 100)
            if percent is not None:
                bar.setValue(int(percent))
                detail = f'{detail} {bar.value()}%'
        elif bar is not None:
            bar.hide()
            chip.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            chip.setMinimumWidth(0)
        chip.setToolTip(f'{name}\n{detail}' if detail else name)
        if stage == 'download' and not new_chip and not stage_changed:
            return
        style_key = (
            'error'
            if stage == 'done'
            and detail
            and detail.lower() not in {'complete', 'cached'}
            else 'normal'
        )
        if new_chip or chip.property('pipelineStyle') != style_key:
            chip.setProperty('pipelineStyle', style_key)
            chip.style().unpolish(chip)
            chip.style().polish(chip)
        target.addChip(name, chip)
        chip.show()
        self._chip_stages[name] = stage
        if new_chip or stage_changed:
            target.flow.activate()
        if old_global is not None:
            ghost = QLabel(chip.text(), self)
            ghost.setObjectName('packageChip')
            ghost.setProperty('pipelineStyle', style_key)
            ghost.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            ghost.setGeometry(
                QRect(self.mapFromGlobal(old_global), chip.geometry().size())
            )
            ghost.show()
            ghost.raise_()
            effect = chip.graphicsEffect()
            if not isinstance(effect, QGraphicsOpacityEffect):
                effect = QGraphicsOpacityEffect(chip)
                chip.setGraphicsEffect(effect)
            effect.setOpacity(0.0)
            animation = QPropertyAnimation(ghost, b'pos', self)
            animation.setDuration(260)
            animation.setStartValue(ghost.pos())
            end_global = chip.mapToGlobal(QPoint(0, 0))
            target_view = target.scroll.viewport()
            target_rect = QRect(
                target_view.mapToGlobal(QPoint(0, 0)), target_view.size()
            )
            if not target_rect.contains(end_global):
                end_global = target_view.mapToGlobal(QPoint(4, 4))
            animation.setEndValue(self.mapFromGlobal(end_global))
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._animations[name] = (animation, ghost)
            animation.finished.connect(
                lambda n=name, current=animation: self._animationFinished(n, current)
            )
            animation.start()

    def _animationFinished(self, name: str, animation: QPropertyAnimation) -> None:
        active = self._animations.get(name)
        if active is None or active[0] is not animation:
            return
        self._animations.pop(name, None)
        active[1].deleteLater()
        animation.deleteLater()
        chip = self._chips.get(name)
        if chip is not None:
            chip.setGraphicsEffect(None)

    def setPhase(self, name: str) -> None:
        self.phase = name

    def endPhase(self) -> None:
        return

    def reportParallel(self, done: int, total: int) -> None:
        return

    def acquireSlot(self, name: str) -> int | None:
        self.movePackage(name, 'download', 'Downloading')
        return 1

    def updateSlot(self, name: str, percent: float | None, text: str = '') -> None:
        self._invoke(self._applyMove, name, 'download', text or 'Downloading', percent)

    def releaseSlot(self, name: str) -> None:
        self.movePackage(name, 'done', 'Complete')

    def hideSlots(self) -> None:
        return

    def applyWindowHeight(self) -> None:
        if not self._height_resize_enabled or self._resize_pending:
            return
        self._resize_pending = True
        QTimer.singleShot(0, self._resizeWindow)

    def requestWindowResize(self) -> None:
        self._height_resize_enabled = True
        self.applyWindowHeight()

    def _resizeWindow(self) -> None:
        self._resize_pending = False
        self._height_resize_enabled = False
        window = self.window()
        if window is None:
            return
        target_height = window.sizeHint().height()
        if abs(window.height() - target_height) > 2:
            window.resize(window.width(), target_height)


_IS_CHINESE: list[bool] = [True]


def getRequirements() -> list[RequirementInfo]:
    result = []
    for line in FULL_REQUIREMENTS.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if '==' not in line:
            continue
        name, version = line.split('==', 1)
        result.append(RequirementInfo(name=name, version=version))
    return result


def getFreeThreadedRequirements() -> list[RequirementInfo]:
    pinned_versions = {
        normalizePackageName(requirement.name): requirement.version
        for requirement in getRequirements()
    }
    return [
        RequirementInfo(
            name=name,
            version=pinned_versions.get(normalizePackageName(name), ''),
        )
        for name in FREE_THREADED_REQUIREMENT_NAMES
    ]


def getTableRequirements() -> list[RequirementInfo]:
    result = getRequirements()
    existing = {normalizePackageName(requirement.name) for requirement in result}
    for requirement in getFreeThreadedRequirements():
        normalized = normalizePackageName(requirement.name)
        if normalized not in existing:
            result.append(requirement)
            existing.add(normalized)
    return result


def normalizePackageName(name: str) -> str:
    return re.sub(r'[-_.]+', '-', name).lower()


def getRequirementSpec(requirement: RequirementInfo) -> str:
    if not requirement.version:
        return requirement.name
    return f'{requirement.name}=={requirement.version}'


def ensurePipCacheDirs() -> None:
    PIP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    PIP_WHEELHOUSE.mkdir(parents=True, exist_ok=True)


def getRuntimeWheelhouse(python_exe: Path) -> Path:
    return PIP_WHEELHOUSE / normalizePackageName(python_exe.parent.name)


def getPipEnv(env: dict[str, str] | None = None) -> dict[str, str]:
    result = os.environ.copy() if env is None else env.copy()
    result.setdefault('PIP_DISABLE_PIP_VERSION_CHECK', '1')
    result.setdefault('PIP_NO_INPUT', '1')
    result.setdefault('PIP_CACHE_DIR', str(PIP_CACHE_DIR))
    result.setdefault('PIP_DEFAULT_TIMEOUT', PIP_TIMEOUT)
    return result


def findCachedWheel(requirement: RequirementInfo, wheelhouse: Path) -> Path | None:
    normalized_name = normalizePackageName(requirement.name)
    for wheel in wheelhouse.glob('*.whl'):
        parts = wheel.name.split('-')
        if len(parts) < 2:
            continue
        if normalizePackageName(parts[0]) != normalized_name:
            continue
        if requirement.version and parts[1] != requirement.version:
            continue
        return wheel
    return None


def parsePipDownloadSize(line: str) -> int | None:
    match = PIP_SIZE_RE.search(line)
    if match is None:
        return None
    unit = match.group('unit').lower()
    multiplier = PIP_SIZE_UNITS.get(unit)
    if multiplier is None:
        return None
    return int(float(match.group('size')) * multiplier)


def _pipSizeToBytes(size_text: str, unit: str) -> int | None:
    multiplier = PIP_SIZE_UNITS.get(unit.lower())
    if multiplier is None:
        return None
    return int(float(size_text) * multiplier)


def nativeDownloadEnabled() -> bool:
    return os.environ.get(NATIVE_DOWNLOAD_ENV, '1').strip() not in {
        '0',
        'false',
        'no',
        'off',
    }


def parseHashFragment(url: str) -> str:
    if '#' not in url:
        return ''
    fragment = url.split('#', 1)[1]
    if not fragment.startswith('sha256='):
        return ''
    return fragment[len('sha256=') :].strip().lower()


def _metadataHash(value: object) -> str:
    text = str(value or '')
    if 'sha256=' not in text:
        return ''
    return text.split('sha256=', 1)[1].strip().lower()


def verifyWheelHash(path: Path, sha256: str) -> bool:
    if not sha256:
        return True
    digest = hashlib.sha256()
    try:
        with path.open('rb') as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(block)
    except OSError:
        return False
    return digest.hexdigest().lower() == sha256


def looksLikeWheel(path: Path) -> bool:
    """A wheel is a zip; mirrors sometimes answer with an HTML error page."""
    try:
        with path.open('rb') as handle:
            return handle.read(2) == b'PK'
    except OSError:
        return False


def _matchesHash(payload: bytes, sha256: str) -> bool:
    return hashlib.sha256(payload).hexdigest().lower() == sha256.lower()


def _indexCacheKey(mirror_url: str) -> str:
    return hashlib.sha256(mirror_url.encode('utf-8')).hexdigest()[:16]


def _metadataUrl(value: object) -> str:
    """Normalise the PEP 658 dist-info metadata marker, which may be true or a hash."""
    if isinstance(value, str) and value:
        return value
    if isinstance(value, dict):
        sha256 = str(value.get('sha256') or '')
        return f'sha256={sha256}' if sha256 else 'true'
    if value:
        return 'true'
    return ''


def _parseSimpleJson(payload: bytes) -> list[dict]:
    data = json.loads(payload.decode('utf-8'))
    files = data.get('files')
    if not isinstance(files, list):
        return []
    result: list[dict] = []
    for entry in files:
        if not isinstance(entry, dict):
            continue
        filename = entry.get('filename')
        url = entry.get('url')
        if not isinstance(filename, str) or not isinstance(url, str):
            continue
        result.append({
            'filename': filename,
            'url': url,
            'hashes': entry.get('hashes') or {},
            'requires_python': entry.get('requires-python') or '',
            'size': entry.get('size') or 0,
            # PEP 658: the METADATA file can be fetched without the wheel.
            'metadata': _metadataUrl(entry.get('dist-info-metadata')),
        })
    return result


def _parseSimpleHtml(payload: bytes) -> list[dict]:
    text = payload.decode('utf-8', 'replace')
    result: list[dict] = []
    # Fallback for mirrors that ignore the JSON accept header.
    for match in re.finditer(r'<a\s+([^>]*)>(.*?)</a>', text, re.DOTALL):
        attributes, label = match.group(1), match.group(2)
        href = re.search(r'href="([^"]+)"', attributes)
        if href is None:
            continue
        raw_url = href.group(1)
        # Take the file name from the href, not the anchor text: mirrors wrap
        # the label over several lines with a leading tag.
        path = raw_url.split('#', 1)[0].split('?', 1)[0]
        filename = path.rstrip('/').rsplit('/', 1)[-1]
        if not filename:
            filename = label.strip().splitlines()[-1].strip()
        if not filename:
            continue
        data_python = re.search(r'data-requires-python="([^"]*)"', attributes)
        data_metadata = re.search(
            r'data-dist-info-metadata="([^"]*)"',
            attributes,
        )
        result.append({
            'filename': filename,
            'url': raw_url,
            'hashes': {},
            # The attribute is HTML escaped in the page ("&gt;=3.9").
            'requires_python': (
                html.unescape(data_python.group(1)) if data_python else ''
            ),
            'size': 0,
            'metadata': _metadataUrl(
                html.unescape(data_metadata.group(1)) if data_metadata else ''
            ),
        })
    return result


def _absoluteUrl(base_url: str, url: str) -> str:
    if url.startswith(('http://', 'https://')):
        return url
    return urljoin(base_url, url)


def pipTimeoutSeconds() -> float:
    try:
        return float(PIP_TIMEOUT)
    except ValueError:
        return 20.0


def canonicalSimpleUrl(mirror_url: str) -> str:
    """Fallback simple index for a mirror.

    Mirrors sometimes reject their own artifact URLs or answer the index with
    an error, so the canonical PyPI index is the reliable second try.
    """
    return 'https://pypi.org/simple/'


def alternateWheelUrls(url: str) -> list[str]:
    """Other hosts that may serve the same artifact path.

    Several mirrors answer their own artifact URLs with 404 (Aliyun and Tencent
    both do), so the same path is retried on mirrors that do serve artifacts.
    """
    stripped = url.split('#', 1)[0]
    marker = '/packages/'
    if marker not in stripped:
        return []
    path = stripped[stripped.index(marker) :]
    # Start with proven hosts and the advertised source before unknown fallbacks.
    dead = _DEAD_ARTIFACT_HOSTS
    working = [host for host in _WORKING_ARTIFACT_HOSTS if host not in dead]
    others = [
        host
        for host in _ARTIFACT_CANDIDATES
        if host not in working and host not in dead
    ]
    alternates: list[str] = []
    for host in working:
        candidate = host + path
        if candidate not in alternates:
            alternates.append(candidate)
    source_host = _hostOf(stripped)
    known_hosts = {_hostOf(item) for item in alternates}
    if source_host not in known_hosts and source_host not in dead:
        alternates.append(stripped)
    known_hosts = {_hostOf(item) for item in alternates}
    for host in others:
        candidate = host + path
        if host not in known_hosts:
            alternates.append(candidate)
            known_hosts.add(host)
    return alternates


def fetchBytes(
    url: str,
    accept: str,
    timeout: float | None = None,
) -> bytes:
    """Fetch a URL, transparently undoing any gzip/deflate encoding.

    urllib does not decompress on its own, and mirrors happily gzip a 1 MB
    index page, which then fails to decode as JSON or HTML.
    """
    request = Request(
        url,
        headers={
            'Accept': accept,
            'User-Agent': 'SouthsideMusic',
            'Accept-Encoding': 'gzip, deflate',
        },
    )
    with urlopen(request, timeout=timeout or pipTimeoutSeconds()) as response:
        payload = response.read()
        encoding = (response.headers.get('Content-Encoding') or '').lower()
    if encoding == 'gzip':
        payload = gzip.decompress(payload)
    elif encoding == 'deflate':
        try:
            payload = zlib.decompress(payload)
        except zlib.error:
            payload = zlib.decompress(payload, -zlib.MAX_WBITS)
    return payload


def downloadWheelTo(
    wheel: WheelFile,
    target: Path,
    package_name: str,
    lock: threading.Lock | None = None,
    current: dict[str, int] | None = None,
) -> None:
    """Stream a wheel to disk, publishing the byte count as it arrives.

    Tries the canonical mirror list as well, because several mirrors refuse the
    artifact URLs their own index advertises.
    """
    url = wheel.url
    sha256 = wheel.sha256
    on_progress = wheel.on_progress
    host = _hostOf(url)
    if host:
        _INDEX_HOST[0] = host
    candidates = alternateWheelUrls(url)
    source_url = url.split('#', 1)[0]
    if source_url not in candidates:
        candidates.append(source_url)
    last_error: Exception | None = None
    attempted: list[str] = []
    for candidate in candidates:
        attempted.append(candidate)
        temporary = target.with_suffix(target.suffix + '.part')
        received = 0
        digest = hashlib.sha256() if sha256 else None
        try:
            request = Request(
                candidate,
                headers={'User-Agent': 'SouthsideMusic'},
            )
            with (
                urlopen(request, timeout=pipTimeoutSeconds()) as response,
                temporary.open('wb') as handle,
            ):
                length = response.headers.get('Content-Length', '')
                total = (int(length) if length.isdigit() else 0) or wheel.size
                percent = 0
                if on_progress:
                    on_progress(0 if total > 0 else None)
                while True:
                    block = response.read(64 * 1024)
                    if not block:
                        break
                    handle.write(block)
                    if digest is not None:
                        digest.update(block)
                    received += len(block)
                    if lock is not None and current is not None:
                        with lock:
                            current[package_name] = received
                    if on_progress and total > 0:
                        progress = min(99, received * 100 // total)
                        if progress != percent:
                            percent = progress
                            on_progress(percent)
            temporary.replace(target)
            candidate_host = _hostOf(candidate)
            if not looksLikeWheel(target):
                # A mirror answered the wheel URL with an HTML page.
                target.unlink(missing_ok=True)
                last_error = ValueError(
                    f'{candidate_host} returned a non-wheel payload'
                )
                if candidate_host:
                    _DEAD_ARTIFACT_HOSTS.add(candidate_host)
                _logger.debug('non-wheel payload from %s', candidate)
                continue
            if digest is not None and digest.hexdigest().lower() != sha256.lower():
                target.unlink(missing_ok=True)
                last_error = ValueError(
                    f'{candidate_host} returned a wheel with a bad hash'
                )
                if candidate_host:
                    _DEAD_ARTIFACT_HOSTS.add(candidate_host)
                continue
            if candidate_host and candidate_host not in _WORKING_ARTIFACT_HOSTS:
                _WORKING_ARTIFACT_HOSTS.insert(0, candidate_host)
                _DEAD_ARTIFACT_HOSTS.discard(candidate_host)
                if candidate_host != _hostOf(url):
                    _logger.info(
                        'downloading wheels through %s',
                        candidate_host,
                    )
            if on_progress:
                on_progress(100)
            return
        except Exception as e:
            last_error = e
            temporary.unlink(missing_ok=True)
            if lock is not None and current is not None:
                with lock:
                    current[package_name] = 0
            failed_host = _hostOf(candidate)
            if failed_host:
                _DEAD_ARTIFACT_HOSTS.add(failed_host)
            _logger.debug('wheel fetch failed from %s: %s', candidate, e)
    if last_error is not None:
        _logger.warning(
            'could not fetch %s from %d mirrors: %s',
            package_name,
            len(attempted),
            last_error,
        )
        raise last_error


def _hostOf(url: str) -> str:
    match = re.match(r'(https?://[^/]+)', url)
    return match.group(1) if match else ''


def parsePipProgress(line: str) -> tuple[int, int] | None:
    """Read pip's live "123 kB/456 kB" download progress line."""
    match = PIP_PROGRESS_RE.search(line)
    if match is None:
        return None
    downloaded = _pipSizeToBytes(match.group('downloaded'), match.group('down_unit'))
    total = _pipSizeToBytes(match.group('total'), match.group('total_unit'))
    if downloaded is None or total is None:
        return None
    return downloaded, total


def parsePipPackageName(line: str, prefix: str) -> str | None:
    match = re.search(rf'{prefix}\s+([a-zA-Z0-9_\-\.]+)', line)
    if match is None:
        return None
    token = match.group(1)
    # Downloading lines carry the file name ("Downloading numpy-2.4.2-...whl"),
    # so only the distribution part belongs in a status label. Hyphens inside a
    # distribution name must survive (pysidesix-frameless-window-0.8.0-...).
    name_match = PIP_NAME_RE.match(token)
    if name_match is not None:
        return name_match.group('name')
    return token


def formatBytes(size: float) -> str:
    if size < 1024:
        return f'{max(0.0, size):.0f} B'
    if size < 1024 * 1024:
        return f'{size / 1024:.1f} KiB'
    return f'{size / (1024 * 1024):.2f} MiB'


def formatSpeed(bytes_per_second: float) -> str:
    return f'{formatBytes(bytes_per_second)}/s'


def parseWheelPackageName(path_text: str) -> str:
    wheel_name = Path(path_text.strip()).name
    if wheel_name.endswith('.whl'):
        return wheel_name.split('-', 1)[0].replace('_', '-')
    return wheel_name


def getInstalledPackages(
    python_exe: Path = PYTHON_EXE,
    env: dict[str, str] | None = None,
    names: list[str] | None = None,
) -> list[RequirementInfo]:
    requested = (
        {normalizePackageName(name) for name in names} if names is not None else None
    )
    site_packages = python_exe.parent / 'Lib' / 'site-packages'
    if not site_packages.is_dir():
        _logger.warning('site-packages not found for %s', python_exe)
        script_args = [str(python_exe), '-c', INSTALLED_PACKAGES_SCRIPT]
        if requested is not None:
            script_args.append(json.dumps(sorted(requested)))
        completed = subprocess.run(
            script_args,
            cwd=str(SCRIPT_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=getPipEnv(env),
        )
        if completed.returncode != 0:
            _logger.warning(
                'importlib metadata check failed for %s: %s',
                python_exe,
                completed.stdout.strip(),
            )
            completed = subprocess.run(
                [str(python_exe), '-m', 'pip', 'list', '--format', 'json'],
                cwd=str(SCRIPT_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=getPipEnv(env),
            )
        if completed.returncode != 0:
            _logger.warning(
                'pip list failed for %s: %s',
                python_exe,
                completed.stdout.strip(),
            )
            return []
        try:
            parsed = json.loads(completed.stdout)
        except json.JSONDecodeError:
            _logger.warning('package list returned invalid JSON for %s', python_exe)
            return []
        return [
            RequirementInfo(name=data['name'], version=data['version'])
            for data in parsed
            if normalizePackageName(data['name']) != 'pip'
            and (requested is None or normalizePackageName(data['name']) in requested)
        ]

    result = []
    try:
        entries = site_packages.iterdir()
        for entry in entries:
            name = entry.name
            if not name.endswith(('.dist-info', '.egg-info')):
                continue
            if requested is not None and name.endswith('.dist-info'):
                stem = name[: -len('.dist-info')].rsplit('-', 1)[0]
                if normalizePackageName(stem) not in requested:
                    continue

            try:
                metadata_path = (
                    entry / ('METADATA' if name.endswith('.dist-info') else 'PKG-INFO')
                    if entry.is_dir()
                    else entry
                )
                package_name = ''
                version = ''
                with metadata_path.open(
                    'r', encoding='utf-8', errors='replace'
                ) as metadata_file:
                    for line in metadata_file:
                        header, separator, value = line.partition(':')
                        if not separator:
                            continue
                        if header.lower() == 'name':
                            package_name = value.strip()
                        elif header.lower() == 'version':
                            version = value.strip()
                        if package_name and version:
                            break
            except (OSError, UnicodeError):
                _logger.warning('invalid package metadata: %s', entry)
                continue
            if (
                not package_name
                or not version
                or normalizePackageName(package_name) == 'pip'
            ):
                continue
            if requested is not None and (
                normalizePackageName(package_name) not in requested
            ):
                continue
            result.append(RequirementInfo(name=package_name, version=version))
    except OSError as e:
        _logger.warning('could not scan packages for %s: %s', python_exe, e)
    return result


def getInstalledVersionSets(
    installed: list[RequirementInfo],
) -> dict[str, set[str]]:
    versions: dict[str, set[str]] = {}
    for requirement in installed:
        versions.setdefault(normalizePackageName(requirement.name), set()).add(
            requirement.version
        )
    return versions


def getUnsatisfiedRequirements(
    installed: list[RequirementInfo], required: list[RequirementInfo]
) -> list[RequirementInfo]:
    installed_versions = getInstalledVersionSets(installed)
    unsatisfied = []
    for requirement in required:
        versions = installed_versions.get(normalizePackageName(requirement.name))
        if not versions:
            unsatisfied.append(requirement)
        elif requirement.version and requirement.version not in versions:
            # A site-packages can hold several versions of one distribution (an
            # installer upgrade that left the old metadata behind does this).
            # Only the pinned version counts as satisfied.
            unsatisfied.append(requirement)
    return unsatisfied


def getConflictingVersions(
    installed: list[RequirementInfo], requirement: RequirementInfo
) -> list[str]:
    versions = getInstalledVersionSets(installed).get(
        normalizePackageName(requirement.name), set()
    )
    if not requirement.version:
        return []
    return sorted(version for version in versions if version != requirement.version)


def mergeRequirements(requirements: list[RequirementInfo]) -> list[RequirementInfo]:
    result: list[RequirementInfo] = []
    seen: set[str] = set()
    for requirement in requirements:
        normalized = normalizePackageName(requirement.name)
        if normalized in seen:
            continue
        result.append(requirement)
        seen.add(normalized)
    return result


def getMissingImports(
    python_exe: Path,
    required: list[RequirementInfo],
    import_checks: dict[str, str],
    env: dict[str, str] | None = None,
    already_unsatisfied: list[RequirementInfo] | None = None,
) -> list[RequirementInfo]:
    requirement_map = {
        normalizePackageName(requirement.name): requirement for requirement in required
    }
    known_unsatisfied = {
        normalizePackageName(requirement.name)
        for requirement in already_unsatisfied or []
    }
    module_map = {
        normalized: module_name
        for normalized, module_name in import_checks.items()
        if normalized in requirement_map and normalized not in known_unsatisfied
    }
    if not module_map:
        return []

    # A single DLL load failure is enough to report scipy as broken for good,
    # so give a package several chances before calling it missing.
    pending = dict(module_map)
    for attempt in range(IMPORT_CHECK_ATTEMPTS):
        missing_names, output_lines, output = _runImportCheck(
            python_exe,
            pending,
            env,
        )
        if missing_names is None:
            # The check itself failed (timeout, crash); retry it too.
            if attempt + 1 < IMPORT_CHECK_ATTEMPTS:
                time.sleep(IMPORT_CHECK_RETRY_DELAY)
                continue
            _logger.warning('import check failed in %s: %s', python_exe, output)
            return list(requirement_map.values())
        if not missing_names:
            return []
        for name in missing_names:
            if name in requirement_map:
                _logger.warning(
                    'import check: %s failed to import (%s)',
                    name,
                    _importFailureReason(output_lines, name),
                )
        if attempt + 1 >= IMPORT_CHECK_ATTEMPTS:
            return [
                requirement_map[name]
                for name in missing_names
                if name in requirement_map
            ]
        _logger.info(
            'retrying import check for: %s',
            ', '.join(sorted(missing_names)),
        )
        pending = {
            name: module_map[name] for name in missing_names if name in module_map
        }
        time.sleep(IMPORT_CHECK_RETRY_DELAY)
    return []


def _runImportCheck(
    python_exe: Path,
    module_map: dict[str, str],
    env: dict[str, str] | None,
) -> tuple[set[str] | None, list[str], str]:
    """Import every module in a worker process.

    Returns the names that failed, or None when the check itself did not run.
    """
    try:
        completed = subprocess.run(
            [
                str(python_exe),
                '-c',
                MISSING_IMPORTS_SCRIPT,
                json.dumps(module_map),
            ],
            cwd=str(SCRIPT_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            timeout=IMPORT_CHECK_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, [], str(e)
    output = completed.stdout.strip()
    if completed.returncode != 0:
        return None, output.splitlines(), output
    output_lines = output.splitlines()
    parsed_missing: list[str] | None = None
    for index in range(len(output_lines) - 1, -1, -1):
        try:
            candidate = json.loads(output_lines[index])
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, list):
            parsed_missing = candidate
            break
    if parsed_missing is None:
        return None, output_lines, output
    return set(parsed_missing), output_lines, output


def _importFailureReason(output_lines: list[str], package_name: str = '') -> str:
    """Pick the exception line that belongs to one package."""
    if not package_name:
        return 'no detail'
    prefix = f'{package_name}:'
    for line in output_lines:
        if line.strip().startswith(prefix):
            return line.strip()[len(prefix) :].strip()[:160]
    # No line for this package: the import died without an exception (a native
    # crash) instead of raising, so do not blame another package's message.
    return 'no output (the import crashed)'


def getWebEngineRequirements(required: list[RequirementInfo]) -> list[RequirementInfo]:
    return [
        requirement
        for requirement in required
        if normalizePackageName(requirement.name) == 'pyside6-addons'
    ]


def isFullPySideInstalled(site_packages: Path = SITE_PACKAGES) -> bool:
    return all((site_packages / path).exists() for path in PYSIDE_REQUIRED_FILES)


def getFreeThreadedEnv() -> dict[str, str]:
    env = os.environ.copy()
    env['PYTHON_GIL'] = '0'
    # The portable runtime copied from uv retains its PEP 668 marker.
    env['PIP_BREAK_SYSTEM_PACKAGES'] = '1'
    return env


def isFreeThreadedPython(python_exe: Path) -> bool:
    if not python_exe.is_file():
        return False
    try:
        completed = subprocess.run(
            [
                str(python_exe),
                '-c',
                (
                    'import sys, sysconfig; '
                    'print(int(not getattr(sys, "_is_gil_enabled", lambda: True)())); '
                    'print(sysconfig.get_config_var("Py_GIL_DISABLED"))'
                ),
            ],
            cwd=str(SCRIPT_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=5,
            env=getFreeThreadedEnv(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if completed.returncode != 0:
        return False
    values = [line.strip() for line in completed.stdout.splitlines()]
    return values[:2] == ['1', '1']


PIPELINE_RESOLVE_WORKERS = 16
PIPELINE_DOWNLOAD_WORKERS = 16
PIPELINE_INSTALL_WORKERS = 4


def _wheelInstallRoot(python_exe: Path) -> Path:
    return python_exe.parent / 'Lib' / 'site-packages'


def _wheelTarget(root: Path, relative: str) -> Path:
    relative_path = Path(relative)
    if (
        relative_path.is_absolute()
        or bool(relative_path.drive)
        or '..' in relative_path.parts
    ):
        raise ValueError(f'wheel path escapes install root: {relative}')
    return root / relative_path


def installWheelArchive(wheel_path: Path, python_exe: Path) -> None:
    root = _wheelInstallRoot(python_exe)
    root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(wheel_path) as archive:
        for info in archive.infolist():
            name = info.filename.replace('\\', '/')
            if not name or name.endswith('/'):
                continue
            parts = tuple(part for part in name.split('/') if part)
            data_index = next(
                (index for index, part in enumerate(parts) if part.endswith('.data')),
                -1,
            )
            install_root = root
            relative_parts = parts
            if data_index >= 0 and data_index + 1 < len(parts):
                category = parts[data_index + 1]
                install_root = {
                    'purelib': root,
                    'platlib': root,
                    'scripts': python_exe.parent / 'Scripts',
                    'data': python_exe.parent,
                    'headers': python_exe.parent / 'Include',
                }.get(category, root)
                relative_parts = parts[data_index + 2 :]
            if not relative_parts:
                continue
            relative = '/'.join(relative_parts)
            target = _wheelTarget(install_root, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f'.{target.name}.{threading.get_ident()}.part')
            try:
                with archive.open(info) as source, temporary.open('wb') as destination:
                    shutil.copyfileobj(source, destination, 1024 * 1024)
                try:
                    os.replace(temporary, target)
                except PermissionError:
                    if not target.is_file() or not filecmp.cmp(
                        temporary, target, shallow=False
                    ):
                        raise
            finally:
                temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class _PipelineTask:
    callback: Callable[[Future[object], object | None], None]
    payload: object | None = None


class WheelPipeline:
    def __init__(
        self,
        window: BootstrapWindow,
        python_exe: Path,
        mirror_url: str,
        requirements: list[RequirementInfo],
        wheelhouse: Path,
        env: dict[str, str] | None,
        reset_pipeline: bool = True,
    ) -> None:
        self.window = window
        self.python_exe = python_exe
        self.index = WheelIndex(mirror_url, python_exe, env=env)
        self.requirements = requirements
        self._installed_qt = getInstalledVersionSets(
            getInstalledPackages(
                python_exe, env=env, names=list(PYSIDE_REQUIREMENT_NAMES)
            )
        )
        self.wheelhouse = wheelhouse
        self.env = env
        self.reset_pipeline = reset_pipeline
        self.resolve_pool = ThreadPoolExecutor(
            max_workers=PIPELINE_RESOLVE_WORKERS,
            thread_name_prefix='southside-resolve',
        )
        self.download_pool = ThreadPoolExecutor(
            max_workers=PIPELINE_DOWNLOAD_WORKERS,
            thread_name_prefix='southside-download',
        )
        self.install_pool = ThreadPoolExecutor(
            max_workers=PIPELINE_INSTALL_WORKERS,
            thread_name_prefix='southside-install',
        )
        self._lock = threading.Lock()
        self._wheel_locks: dict[str, threading.Lock] = {}
        self._seen: set[str] = set()
        self._failed: dict[str, RequirementInfo] = {}
        self._tasks = 0
        self._done = threading.Event()

    def run(self) -> list[RequirementInfo]:
        self.wheelhouse.mkdir(parents=True, exist_ok=True)
        if self.reset_pipeline:
            self.window.resetPipeline([
                requirement.wheelLabel(self.python_exe)
                for requirement in self.requirements
            ])
        for requirement in self.requirements:
            self._submitResolve(requirement)
        self._done.wait()
        self.resolve_pool.shutdown(wait=True)
        self.download_pool.shutdown(wait=True)
        self.install_pool.shutdown(wait=True)
        return list(self._failed.values())

    def _submit(
        self,
        executor: ThreadPoolExecutor,
        operation: Callable[..., object],
        *args: object,
        callback: Callable[[Future[object], object | None], None],
        payload: object | None = None,
    ) -> None:
        with self._lock:
            self._tasks += 1
            self._done.clear()
        task = _PipelineTask(callback, payload)
        try:
            future: Future[object] = executor.submit(operation, *args)
        except Exception:
            with self._lock:
                self._tasks -= 1
                if self._tasks == 0:
                    self._done.set()
            raise
        future.add_done_callback(
            lambda completed, task=task: self._taskFinished(completed, task)
        )

    def _taskFinished(self, future: Future[object], task: _PipelineTask) -> None:
        try:
            task.callback(future, task.payload)
        except Exception:
            _logger.exception('pipeline task failed')
        finally:
            with self._lock:
                self._tasks -= 1
                if self._tasks == 0:
                    self._done.set()

    def _submitResolve(self, requirement: RequirementInfo) -> None:
        package = normalizePackageName(requirement.name)
        with self._lock:
            if package in self._seen:
                return
            self._seen.add(package)
        label = requirement.wheelLabel(self.python_exe)
        self.window.ensurePipelinePackage(label)
        self.window.updatePackageStage(label, 'queue', 'Waiting to resolve')
        self._submit(
            self.resolve_pool,
            self._resolveOne,
            requirement,
            callback=self._resolved,
            payload=requirement,
        )

    def _resolveOne(self, requirement: RequirementInfo) -> WheelFile | None:
        self.window.updatePackageStage(
            requirement.wheelLabel(self.python_exe), 'resolve', 'Resolving'
        )
        cached = findCachedWheel(requirement, self.wheelhouse)
        if cached is not None and self.index.matchesTags(cached.name):
            return WheelFile(
                filename=cached.name,
                url='',
                sha256='',
                version=_wheelVersion(cached.name),
                requires_python='',
                size=cached.stat().st_size,
                path=cached,
            )
        if requirement.version:
            return self.index.resolve(requirement)
        return self.index.resolveBest(requirement)

    def _resolved(self, future: Future[object], payload: object | None) -> None:
        requirement = payload
        if not isinstance(requirement, RequirementInfo):
            return
        try:
            wheel = future.result()
        except Exception as error:
            self._fail(requirement, f'Resolve failed: {error}')
            return
        if not isinstance(wheel, WheelFile):
            self._fail(requirement, 'Wheel not found')
            return
        if wheel.path is None:
            label = requirement.wheelLabel(self.python_exe)

            def reportProgress(percent: int | None) -> None:
                if percent is None or percent == 0:
                    self.window.updateStatusText(f'{label}: Downloading')
                self.window.mwindow.updateSlot(label, percent)

            wheel.on_progress = reportProgress
            self.window.updatePackageStage(label, 'queue', 'Waiting to download')
        self._submit(
            self.resolve_pool,
            self._expandDependencies,
            requirement,
            wheel,
            callback=self._dependenciesReady,
            payload=requirement,
        )
        if wheel.path is not None:
            self._submitInstall(requirement, wheel.path)
        else:
            self._submitDownload(requirement, wheel)

    def _expandDependencies(
        self,
        requirement: RequirementInfo,
        wheel: WheelFile,
    ) -> list[RequirementInfo]:
        with self._wheelLock(wheel):
            metadata = self.index.wheelMetadata(wheel)
        if metadata is None:
            return []
        dependencies: list[RequirementInfo] = []
        for raw in parseWheelRequirements(metadata):
            if not appliesToThisEnvironment(raw):
                continue
            name = requirementNames(raw)
            package = normalizePackageName(name) if name else ''
            if not package or package in _STDLIB_NAMES:
                continue
            specifier = requirementSpecifier(raw)
            if any(
                versionSpecifierAllows(specifier, version)
                for version in self._installed_qt.get(package, ())
            ):
                continue
            dependencies.append(RequirementInfo(name, '', specifier))
        return dependencies

    def _dependenciesReady(
        self, future: Future[object], payload: object | None
    ) -> None:
        requirement = payload
        if not isinstance(requirement, RequirementInfo):
            return
        try:
            dependencies = future.result()
        except Exception as error:
            self._fail(requirement, f'Dependency parsing failed: {error}')
            return
        if not isinstance(dependencies, list):
            self._fail(requirement, 'Dependency parsing returned invalid data')
            return
        for requirement in dependencies:
            if isinstance(requirement, RequirementInfo):
                self._submitResolve(requirement)

    def _submitDownload(self, requirement: RequirementInfo, wheel: WheelFile) -> None:
        self._submit(
            self.download_pool,
            self._downloadOne,
            requirement,
            wheel,
            callback=self._downloaded,
            payload=(requirement, wheel),
        )

    def _downloadOne(self, requirement: RequirementInfo, wheel: WheelFile) -> Path:
        target = self.wheelhouse / wheel.filename
        with self._wheelLock(wheel):
            staged = wheel.staged_path
            if staged is not None and staged.exists():
                target.unlink(missing_ok=True)
                shutil.move(str(staged), str(target))
            elif (
                target.exists()
                and looksLikeWheel(target)
                and (not wheel.sha256 or verifyWheelHash(target, wheel.sha256))
            ):
                pass
            else:
                target.unlink(missing_ok=True)
                self.window.updatePackageStage(
                    requirement.wheelLabel(self.python_exe), 'download', 'Downloading'
                )
                downloadWheelTo(wheel, target, requirement.name)
            wheel.path = target
        return target

    def _wheelLock(self, wheel: WheelFile) -> threading.Lock:
        key = wheel.url or str(wheel.path or wheel.filename)
        with self._lock:
            return self._wheel_locks.setdefault(key, threading.Lock())

    def _downloaded(self, future: Future[object], payload: object | None) -> None:
        if not isinstance(payload, tuple) or len(payload) != 2:
            return
        requirement, wheel = payload
        if not isinstance(requirement, RequirementInfo) or not isinstance(
            wheel, WheelFile
        ):
            return
        try:
            path = future.result()
        except Exception as error:
            self._fail(requirement, f'Download failed: {error}')
            return
        if not isinstance(path, Path):
            self._fail(requirement, 'Download returned an invalid path')
            return
        self._submitInstall(requirement, path)

    def _submitInstall(self, requirement: RequirementInfo, path: Path) -> None:
        self.window.updatePackageStage(
            requirement.wheelLabel(self.python_exe), 'queue', 'Waiting to install'
        )
        self._submit(
            self.install_pool,
            self._installOne,
            requirement,
            path,
            callback=self._installed,
            payload=(requirement, path),
        )

    def _installOne(self, requirement: RequirementInfo, path: Path) -> None:
        self.window.updatePackageStage(
            requirement.wheelLabel(self.python_exe), 'install', 'Installing'
        )
        installWheelArchive(path, self.python_exe)

    def _installed(self, future: Future[object], payload: object | None) -> None:
        if not isinstance(payload, tuple) or len(payload) != 2:
            return
        requirement, _path = payload
        if not isinstance(requirement, RequirementInfo):
            return
        try:
            future.result()
        except Exception as error:
            self._fail(requirement, f'Install failed: {error}')
            return
        self.window.updatePackageStage(
            requirement.wheelLabel(self.python_exe), 'done', 'Complete'
        )

    def _fail(self, requirement: RequirementInfo, detail: str) -> None:
        with self._lock:
            self._failed[normalizePackageName(requirement.name)] = requirement
        self.window.updatePackageStage(
            requirement.wheelLabel(self.python_exe), 'done', detail
        )
        _logger.warning('%s: %s', requirement.name, detail)


class BootstrapWindow(QWidget):
    latencyFinished = Signal(str, str, float)
    allDone = Signal()
    mirrorChoiceRequested = Signal()

    task = Signal(object)
    progressChanged = Signal(int, str)
    elapsedChanged = Signal(str)
    invokeRequested = Signal(object)
    startupFailed = Signal(int)

    def __init__(self):
        super().__init__()
        self.setObjectName('bootstrapWindow')
        self.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.NoTitleBarBackgroundHint
        )
        locale_name = QLocale.system().name().lower()
        self._language = 'zh' if locale_name in {'zh_cn', 'zh_hans_cn'} else 'en'
        self._text_map = {
            'en': {
                'title': 'Setting up Environment',
                'initial_status': 'Preparing dependency environment...',
                'initial_tip': 'Tip: SouthsideMusic will start automatically when setup finishes.',
                'tips': [
                    'Tips: Lyrics, cover art, and playback state are cached for faster startup next time.',
                    "Tips: FFMpeg only needs to be prepared once; it won't be re-downloaded on later launches.",
                    'Tips: Multiple wheels are downloaded in parallel; this part goes by quickly.',
                    'Tips: SouthsideMusic was originally called LyricsStudio.',
                    'Tips: Follow my Bilibili account! @Adreno9135',
                    'Tips: Loudness normalization helps different songs feel closer in volume.',
                    'Tips: The spectrum view gives the music a little visual shadow.',
                    'Tips: You can edit lyrics, translate them, and export lyric videos.',
                    'Tips: Crossfade tries to make the space between two songs less abrupt.',
                    'Tips: The library remembers your collection, sorting, and play counts.',
                    'Tips: Onerad asks for confirmation before performing actions in the app.',
                    'Tips: Private roaming and similar songs are there for moments when search is empty.',
                    'Tips: Cache cleanup protects core data and prefers removing less-used files first.',
                ],
                'mirror': 'Using {mirror} mirror ({latency} ms). Installing dependencies...',
                'mirror_auto': 'Automatic (lowest latency)',
                'mirror_install': 'Install with this mirror',
                'choosing_mirror': 'Pick a download mirror, then click the button.',
                'checking_environment': 'Checking installed packages...',
                'checking_runtime': 'Checking {runtime} package state...',
                'checking_imports': 'Checking {runtime} imports...',
                'checking': 'Environment check complete. Preparing dependencies from {mirror}...',
                'starting': 'Dependencies installed. Starting SouthsideMusic...',
                'download_stage': 'Downloading wheels...',
                'reinstalling': 'Reinstalling {packages}...',
                'resolving_wheels': 'Resolving {count} wheels from the mirror...',
                'batch_download': 'Downloading wheels from the mirror...',
                'downloading': (
                    'Downloading {package} {percent}% '
                    '({done}, {speed}), {current}/{total} packages'
                ),
                'downloading_wheels': (
                    'Downloading {count} wheels (dependencies included)...'
                ),
                'download': 'Downloading {package} ({percent}%)...',
                'downloaded': 'Downloaded {package} ({current}/{total})',
                'cached': 'Using cached wheel {package} ({current}/{total})',
                'finalizing': 'Downloads complete. Finalizing dependencies; finishing up...',
                'checking_install': 'Installation complete. Running a final check...',
                'installing': 'Installing dependencies; finishing up...',
                'installing_package': 'Installing {package}...',
                'offline_install': 'Installing from wheel cache ({count} packages)...',
                'online_install': 'Installing missing packages ({count} packages)...',
                'runtime_install': 'Installing {runtime} requirements...',
                'startup_failed': (
                    'SouthsideMusic exited while starting (code {code}). '
                    'The log above has the details.'
                ),
                'install_failed': (
                    'Dependency setup failed ({packages}). Check your network and '
                    'restart SouthsideMusic to retry.'
                ),
            },
            'zh': {
                'title': '设置环境',
                'initial_status': '正在准备依赖环境…',
                'initial_tip': 'Tips: SouthsideMusic 准备完成后会自动启动。',
                'tips': [
                    'Tips: 歌词、封面和播放状态会缓存，下次启动会更快。',
                    'Tips: FFMpeg 只需首次准备，之后启动不用重新下载。',
                    'Tips: 多个 wheel 会并行下载，这一段很快就好。',
                    'Tips: SouthsideMusic 最开始的名字叫 LyricsStudio',
                    'Tips: 关注我的 Bilibili 账号！@Adreno9135',
                    'Tips: 响度均衡可以让不同歌曲听起来更接近同一个音量。',
                    'Tips: 频谱让声音多了一点可以看见的影子。',
                    'Tips: 你可以编辑歌词、翻译歌词，还能导出歌词视频。',
                    'Tips: 交叉淡化会尽量把两首歌之间生硬的缝隙磨平。',
                    'Tips: 库页面会记住你的收藏、排序方式和播放次数。',
                    'Tips: Onerad 在执行应用内操作前，会先停下来等待确认。',
                    'Tips: 不知道听什么时，可以试试私人漫游和相似歌曲。',
                    'Tips: 缓存清理会保护核心数据，并优先回收较少使用的文件。',
                ],
                'mirror': '正在使用 {mirror} 镜像（{latency} 毫秒），开始安装依赖…',
                'mirror_auto': '自动选择（延迟最低）',
                'mirror_install': '使用此镜像安装',
                'choosing_mirror': '请选择下载镜像，然后点击右侧按钮继续。',
                'checking_environment': '正在检查已经安装的库…',
                'checking_runtime': '正在检查 {runtime} 的库状态…',
                'checking_imports': '正在检查 {runtime} 导入状态…',
                'checking': '环境检查完成，正在从 {mirror} 准备依赖…',
                'starting': '依赖安装完成，正在启动 SouthsideMusic…',
                'download_stage': '正在下载 wheel…',
                'reinstalling': '正在重新安装 {packages}…',
                'resolving_wheels': '正在解析镜像上的 {count} 个 wheel…',
                'batch_download': '正在从镜像下载 wheel…',
                'downloading': (
                    '正在下载 {package} {percent}%'
                    '（{done}，{speed}），共 {current}/{total} 个库'
                ),
                'downloading_wheels': '正在下载 {count} 个 wheel（含子依赖）…',
                'download': '正在下载 {package}（{percent}%）…',
                'downloaded': '已下载 {package}（{current}/{total}）',
                'cached': '使用缓存 wheel {package}（{current}/{total}）',
                'finalizing': '下载完成，正在整理依赖；马上就好…',
                'checking_install': '安装完成，正在做最后检查…',
                'installing': '正在安装依赖，最后整理一下…',
                'installing_package': '正在安装 {package}…',
                'offline_install': '正在从本地 wheel 缓存安装（{count} 个库）…',
                'online_install': '正在安装缺失依赖（{count} 个库）…',
                'runtime_install': '正在安装 {runtime} 依赖…',
                'startup_failed': 'SouthsideMusic 启动时退出了（代码 {code}），具体原因见上方日志。',
                'install_failed': '依赖安装失败（{packages}）。请检查网络后重启 SouthsideMusic 重试。',
            },
        }
        self._tips = self._text_map[self._language]['tips']
        self._tip_index = 0
        self._tip_text = self._tips[0]
        self._tip_phase = 'hold'
        self._tip_timer = QTimer(self)
        self._tip_timer.timeout.connect(self._animateTip)

        self.setWindowTitle(self._text('title'))
        self.setMinimumWidth(420)

        self._layout = QVBoxLayout()
        self._layout.setContentsMargins(16, 14, 16, 12)
        self._layout.setSpacing(9)
        self.status_label = QLabel(self._text('initial_status'))
        self.status_label.setObjectName('statusLabel')
        self.status_label.setWordWrap(True)
        self.status_label.setMinimumHeight(
            self.status_label.fontMetrics().lineSpacing() * 2
        )
        self.busy_bar = QProgressBar()
        self.busy_bar.setObjectName('bootstrapBusy')
        self.busy_bar.setRange(0, 0)
        self.busy_bar.setTextVisible(False)
        self.busy_bar.setFixedHeight(4)
        self.elapsed_label = QLabel()
        self.elapsed_label.setObjectName('secondaryLabel')
        self.elapsed_label.hide()
        self.tip_label = QLabel(self._text('initial_tip'))
        self.tip_label.setObjectName('secondaryLabel')
        self.tip_label.setWordWrap(True)
        self.tip_label.setMinimumHeight(self.tip_label.fontMetrics().lineSpacing() * 2)
        _IS_CHINESE[0] = self._language == 'zh'
        self.mwindow = PipelineBoard(self._invokeOnGui, self)
        self.mwindow.hide()
        self.mirror_choice = QWidget()
        mirror_row = QHBoxLayout(self.mirror_choice)
        mirror_row.setContentsMargins(0, 0, 0, 0)
        labels = MIRROR_LABELS_ZH if self._language == 'zh' else {}
        self.mirror_box = QComboBox()
        self.mirror_box.addItem(self._text('mirror_auto'), '')
        for name in MIRRORS:
            self.mirror_box.addItem(labels.get(name, name), name)
        self.mirror_button = QPushButton(self._text('mirror_install'))
        self.mirror_button.clicked.connect(self._onMirrorPicked)
        mirror_row.addWidget(self.mirror_box)
        mirror_row.addWidget(self.mirror_button)
        self.mirror_choice.hide()
        self._layout.addWidget(self.status_label)
        self._layout.addWidget(self.busy_bar)
        self._layout.addWidget(self.mwindow)
        self._layout.addWidget(self.mirror_choice)
        self._layout.addWidget(self.elapsed_label)
        self._layout.addWidget(self.tip_label)
        self.setLayout(self._layout)
        self.resize(420, self.sizeHint().height())
        self._theme_dark: bool | None = None
        self._theme_timer = QTimer(self)
        self._theme_timer.setInterval(2000)
        self._theme_timer.timeout.connect(self._refreshTheme)
        self._refreshTheme()
        self._theme_timer.start()
        self._scheduleTipHold()

        self._download_total = 0
        self._download_completed = 0
        self._download_progress: dict[str, int] = {}
        self._download_active: dict[str, tuple[str, int, int, float]] = {}
        self._download_speed: dict[str, _DownloadSpeedState] = {}
        self._download_headline = ''
        self._download_progress_lock = threading.Lock()
        self._progress_value = 0
        self._install_stage_start = 10
        self._install_stage_end = 98
        self._check_started = False
        self._active_mirror_url = ''
        self._heartbeat_started_at = time.perf_counter()
        self._heartbeat_last_second = -1
        self._heartbeat_stop = False
        self._gui_heartbeat: QTimer | None = None

        self._gil_installed: list[RequirementInfo] | None = None
        self._gil_unsatisfied: list[RequirementInfo] | None = None
        self._ft_runtime_ok: bool | None = None
        self._ft_installed: list[RequirementInfo] | None = None
        self._ft_unsatisfied: list[RequirementInfo] | None = None

        self.latency_test_threads = []
        self.latency_testing = False
        self.latency_lock = threading.Lock()
        self.latencyFinished.connect(self.latencyTestFinished)
        self.progressChanged.connect(self.updateProgressUi)
        self.elapsedChanged.connect(self.elapsed_label.setText)
        self.invokeRequested.connect(self._runInvoke)
        self.startupFailed.connect(self.reportStartupFailure)
        self.mirrorChoiceRequested.connect(self.showMirrorChoice)

        self.task.connect(self.doTask)

        self.show()
        self.mwindow.applyWindowHeight()

    def _text(self, key: str, **kwargs: object) -> str:
        return self._text_map[self._language][key].format(**kwargs)  # type: ignore

    def _refreshTheme(self) -> None:
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize',
            ) as key:
                light_theme, _ = winreg.QueryValueEx(key, 'AppsUseLightTheme')
            dark = light_theme == 0
        except (ImportError, OSError):
            dark = QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        if self._theme_dark == dark:
            return
        self._theme_dark = dark
        if dark:
            background = '#202020'
            surface = '#292929'
            border = '#383838'
            chip = '#353535'
            text_color = '#e5e5e5'
            muted = '#a0a0a0'
            track = '#393939'
            indicator = '#a0a0a0'
            input_color = '#2d2d2d'
            hover = '#383838'
            error_background = '#3c2d2d'
            error_color = '#e2adad'
        else:
            background = '#fbfbfb'
            surface = '#f5f5f5'
            border = '#e5e5e5'
            chip = '#eaeaea'
            text_color = '#292929'
            muted = '#777777'
            track = '#e9e9e9'
            indicator = '#999999'
            input_color = '#ffffff'
            hover = '#eeeeee'
            error_background = '#f8e8e8'
            error_color = '#975050'
        self.setStyleSheet(
            f'QWidget#bootstrapWindow {{ background: {background}; '
            f'color: {text_color}; }}'
            f'QLabel#statusLabel {{ color: {text_color}; font-size: 9pt; }}'
            f'QLabel#secondaryLabel {{ color: {muted}; font-size: 8pt; }}'
            f'QFrame#pipelineStage {{ background: {surface}; '
            f'border: 1px solid {border}; border-radius: 6px; }}'
            f'QLabel#stageTitle {{ color: {text_color}; font-size: 8pt; '
            'font-weight: 600; }'
            f'QLabel#stageCount {{ color: {muted}; font-size: 8pt; }}'
            f'QLabel#pipelineArrow {{ color: {muted}; font-size: 13pt; }}'
            f'QLabel#packageChip {{ background: {chip}; color: {text_color}; '
            'border: none; border-radius: 4px; padding: 2px 5px; '
            'font-size: 7.5pt; }'
            'QLabel#packageChip[pipelineStyle="error"] { '
            f'background: {error_background}; color: {error_color}; }}'
            'QScrollArea#pipelineScroll, QWidget#pipelineFlow { '
            'background: transparent; border: none; }'
            f'QScrollBar:vertical {{ background: {surface}; width: 5px; margin: 0; }}'
            f'QScrollBar::handle:vertical {{ background: {border}; '
            'border-radius: 2px; min-height: 20px; }'
            'QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { '
            'height: 0; }'
            f'QProgressBar#bootstrapBusy {{ background: {track}; border: none; '
            'border-radius: 2px; }'
            f'QProgressBar#bootstrapBusy::chunk {{ background: {indicator}; '
            'border-radius: 2px; }'
            'QProgressBar#wheelProgress { background: rgba(128, 128, 128, 55); border: none; '
            'border-radius: 1px; }'
            f'QProgressBar#wheelProgress::chunk {{ background: {muted}; '
            'border-radius: 1px; }'
            f'QComboBox, QPushButton {{ background: {input_color}; '
            f'color: {text_color}; border: 1px solid {border}; '
            'border-radius: 4px; min-height: 26px; padding: 0 8px; }'
            f'QPushButton:hover, QComboBox:hover {{ background: {hover}; }}'
            f'QComboBox QAbstractItemView {{ background: {input_color}; '
            f'color: {text_color}; selection-background-color: {hover}; '
            f'border: 1px solid {border}; }}'
        )

    def _scheduleTipHold(self) -> None:
        self._tip_phase = 'hold'
        self._tip_timer.setSingleShot(True)
        self._tip_timer.start(random.randint(2000, 2500))

    def _beginTipErase(self) -> None:
        self._tip_phase = 'erase'
        self._tip_timer.setSingleShot(False)
        self._tip_timer.start(25)

    def _animateTip(self) -> None:
        if self._tip_phase == 'hold':
            self._beginTipErase()
            return
        if self._tip_phase == 'erase':
            self._tip_text = self._tip_text[:-1]
            self.tip_label.setText(self._tip_text)
            if not self._tip_text:
                self._tip_index = (self._tip_index + 1) % len(self._tips)
                self._tip_text = ''
                self._tip_phase = 'write'
        else:
            next_tip = self._tips[self._tip_index]
            self._tip_text += next_tip[len(self._tip_text)]
            self.tip_label.setText(self._tip_text)
            if self._tip_text == next_tip:
                self._scheduleTipHold()
        # A tip that grows past the window width needs another line.
        self.mwindow.applyWindowHeight()

    def doTask(self, content: object):
        if isinstance(content, Callable):
            content()

    def resetPipeline(self, packages: list[str]) -> None:
        self._invokeOnGui(self._showPipeline, packages)

    def _showPipeline(self, packages: list[str]) -> None:
        self.mwindow.reset(packages)
        self.busy_bar.hide()
        self.mwindow.show()
        screen = QApplication.primaryScreen()
        available_width = screen.availableGeometry().width() if screen else 980
        width = max(800, min(940, available_width - 40))
        self.setMinimumWidth(min(800, width))
        self.resize(width, self.height())
        for pool in self.mwindow._pools.values():
            pool._updateFlowHeight()
        self.mwindow.requestWindowResize()

    def ensurePipelinePackage(self, package: str) -> None:
        self.mwindow.ensurePackage(package)

    def updatePackageStage(self, package: str, stage: str, detail: str = '') -> None:
        self.mwindow.movePackage(package, stage, detail)
        self.updateStatusText(f'{package}: {detail}' if detail else package)

    def latencyTestFinished(self, mirror_name: str, mirror_url: str, latency: float):
        _logger.info(f'latency test finished: {mirror_name} {mirror_url} {latency}s')

        # Probe the artifact mirrors now, while the package checks run.
        warmArtifactHost()

        self.progressChanged.emit(
            10,
            self._text('checking', mirror=mirror_name),
        )
        threading.Thread(
            target=self.installRequirements, args=(mirror_name, mirror_url, latency)
        ).start()

    def showMirrorChoice(self) -> None:
        packages = [requirement.name for requirement in self._gil_unsatisfied or []]
        packages.extend(
            requirement.wheelLabel(FREE_THREADED_PYTHON_EXE)
            for requirement in self._ft_unsatisfied or []
        )
        self._showPipeline(list(dict.fromkeys(packages)))
        self.updateStatusText(self._text('choosing_mirror'))
        self.mirror_choice.show()
        self.mwindow.requestWindowResize()

    def _onMirrorPicked(self) -> None:
        self.mirror_button.setEnabled(False)
        self.mirror_choice.hide()
        self.mwindow.requestWindowResize()
        mirror_name = self.mirror_box.currentData()
        if not mirror_name:
            self.startLatencyRace()
            return
        self.useMirror(str(mirror_name), MIRRORS[str(mirror_name)])

    def useMirror(self, mirror_name: str, mirror_url: str) -> None:
        warmArtifactHost()
        self.progressChanged.emit(10, self._text('checking', mirror=mirror_name))
        threading.Thread(
            target=self.installRequirements, args=(mirror_name, mirror_url, 0.0)
        ).start()

    def startLatencyRace(self) -> None:
        for mirror_name, mirror_url in MIRRORS.items():
            thread = threading.Thread(
                target=self.testLatency, args=(mirror_name, mirror_url)
            )
            thread.daemon = True
            self.latency_test_threads.append(thread)
        self.latency_testing = True
        for thread in self.latency_test_threads:
            thread.start()
        threading.Thread(target=self.finishLatencyFallback, daemon=True).start()

    def installRequirements(
        self, mirror_name: str, mirror_url: str, latency: float
    ) -> None:
        self._active_mirror_url = mirror_url
        if latency > 0:
            self.updateStatusText(
                self._text('mirror', mirror=mirror_name, latency=int(latency * 1000))
            )
        self.beginPhase('download')
        gil_requirements = getRequirements()
        runtime_results: list[bool] = []
        with ThreadPoolExecutor(
            max_workers=2,
            thread_name_prefix='southside-runtime',
        ) as executor:
            gil_future = executor.submit(
                self.installRuntimeRequirements,
                'GIL Python',
                PYTHON_EXE,
                gil_requirements,
                mirror_url,
                site_packages=SITE_PACKAGES,
                reinstall_pyside=True,
                installed=self._gil_installed,
                unsatisfied=self._gil_unsatisfied,
                pipeline_reset=False,
            )
            ft_future = executor.submit(
                self.installFreeThreadedRequirements,
                mirror_url,
                pipeline_reset=False,
            )
            for future in (gil_future, ft_future):
                try:
                    runtime_results.append(bool(future.result()))
                except Exception:
                    _logger.exception('runtime dependency pipeline failed')
                    runtime_results.append(False)
        if not all(runtime_results):
            _logger.warning('one or more runtime dependency pipelines reported failure')
        self.beginPhase('verify')
        self.updateStatusText(self._text('checking_install'))
        self.startElapsedTicker()
        missing = self.getMissingRuntimeRequirements()
        if missing:
            # A package can be installed at the right version yet unable to
            # import (an extension whose DLL never loads). Pip calls that
            # "already satisfied", so reinstall exactly those once.
            self.stopElapsedTicker(self._text('checking_install'))
            self._repairMissing(missing)
            self.beginPhase('verify')
            self.updateStatusText(self._text('checking_install'))
            self.startElapsedTicker()
            missing = self.getMissingRuntimeRequirements()
        self.stopElapsedTicker(self._text('checking_install'))
        if missing:
            package_names = ', '.join(requirement.name for requirement in missing)
            _logger.error('dependency setup incomplete: %s', package_names)
            self.progressChanged.emit(
                99,
                self._text('install_failed', packages=package_names),
            )
            return
        self.progressChanged.emit(
            100,
            self._text('starting'),
        )
        self.mwindow.hideSlots()
        self.allDone.emit()

    def installFreeThreadedRequirements(
        self, mirror_url: str, *, pipeline_reset: bool = True
    ) -> bool:
        if self._ft_runtime_ok is False:
            return True
        if self._ft_runtime_ok is None and not FREE_THREADED_PYTHON_EXE.exists():
            _logger.warning(
                'free-threaded Python not found: %s', FREE_THREADED_PYTHON_EXE
            )
            return True
        if self._ft_runtime_ok is None and not isFreeThreadedPython(
            FREE_THREADED_PYTHON_EXE
        ):
            _logger.warning(
                'free-threaded Python failed validation: %s',
                FREE_THREADED_PYTHON_EXE,
            )
            return False

        return self.installRuntimeRequirements(
            'no-GIL Python',
            FREE_THREADED_PYTHON_EXE,
            getFreeThreadedRequirements(),
            mirror_url,
            env=getFreeThreadedEnv(),
            import_checks=FREE_THREADED_IMPORT_CHECKS,
            installed=self._ft_installed,
            unsatisfied=self._ft_unsatisfied,
            pipeline_reset=pipeline_reset,
        )

    def installRuntimeRequirements(
        self,
        runtime_name: str,
        python_exe: Path,
        required: list[RequirementInfo],
        mirror_url: str,
        *,
        site_packages: Path | None = None,
        reinstall_pyside: bool = False,
        install_args: list[str] | None = None,
        env: dict[str, str] | None = None,
        import_checks: dict[str, str] | None = None,
        installed: list[RequirementInfo] | None = None,
        unsatisfied: list[RequirementInfo] | None = None,
        pipeline_reset: bool = True,
    ) -> bool:
        self.updateStatusText(self._text('runtime_install', runtime=runtime_name))
        prechecked_unsatisfied = unsatisfied is not None
        if installed is None:
            self.progressChanged.emit(
                5,
                self._text('checking_runtime', runtime=runtime_name),
            )
            installed = getInstalledPackages(
                python_exe,
                env=env,
                names=[requirement.name for requirement in required],
            )
        if unsatisfied is None:
            unsatisfied = getUnsatisfiedRequirements(installed, required)
        if import_checks is not None and not prechecked_unsatisfied:
            unsatisfied = mergeRequirements(
                unsatisfied
                + getMissingImports(python_exe, required, import_checks, env=env)
            )
        if (
            not prechecked_unsatisfied
            and reinstall_pyside
            and site_packages is not None
            and not isFullPySideInstalled(site_packages)
        ):
            unsatisfied = mergeRequirements(
                unsatisfied + getWebEngineRequirements(required)
            )
        if not unsatisfied:
            return True

        installed_versions = getInstalledVersionSets(installed)
        for requirement in required:
            versions = installed_versions.get(normalizePackageName(requirement.name))
            if versions and (
                requirement.version in versions
                if requirement.version
                else bool(versions)
            ):
                self.updateStatus(requirement.name, 'Installed')
            else:
                self.updateStatus(requirement.name, 'Waiting')

        self.removeConflictingVersions(
            python_exe, unsatisfied, installed, required, env=env
        )
        returncode = self.runFastPipInstall(
            python_exe,
            mirror_url,
            unsatisfied,
            install_args
            if install_args is not None
            else [getRequirementSpec(requirement) for requirement in unsatisfied],
            env=env,
            reset_pipeline=pipeline_reset,
        )
        if returncode == 0:
            for requirement in required:
                self.updateStatus(requirement.name, 'Installed')
        return returncode == 0

    def removeConflictingVersions(
        self,
        python_exe: Path,
        unsatisfied: list[RequirementInfo],
        installed: list[RequirementInfo],
        required: list[RequirementInfo],
        env: dict[str, str] | None = None,
    ) -> None:
        """Drop other versions of a package so pip can install the pinned one.

        Pip treats an already installed newer version as "Requirement already
        satisfied", so without this the install silently does nothing and every
        launch repeats the same check and fails.
        """
        installed_versions = getInstalledVersionSets(installed)
        for requirement in unsatisfied:
            normalized = normalizePackageName(requirement.name)
            conflicts = getConflictingVersions(installed, requirement)
            if not conflicts:
                continue
            if requirement.version and requirement.version in installed_versions.get(
                normalized, set()
            ):
                continue
            names = [
                entry.name
                for entry in required + installed
                if normalizePackageName(entry.name) == normalized
            ]
            unique_names = list(dict.fromkeys(names))
            _logger.warning(
                'removing %s %s to install pinned %s',
                requirement.name,
                ', '.join(conflicts),
                requirement.version,
            )
            self.updateStatus(requirement.name, 'Removing Old Version')
            self.runPipUninstall(python_exe, unique_names, env=env)

    def _repairMissing(self, missing: list[RequirementInfo]) -> None:
        """Reinstall packages that are present but cannot import."""
        free_threaded = set(FREE_THREADED_REQUIREMENT_NAMES)
        for_ft = [
            requirement
            for requirement in missing
            if normalizePackageName(requirement.name) in free_threaded
        ]
        for_gil = [
            requirement
            for requirement in missing
            if normalizePackageName(requirement.name) not in free_threaded
        ]
        if for_gil:
            self.forceReinstallBroken(
                PYTHON_EXE,
                for_gil,
                getRuntimeWheelhouse(PYTHON_EXE),
                None,
                'installed but not importable',
            )
        if for_ft and FREE_THREADED_PYTHON_EXE.exists():
            self.forceReinstallBroken(
                FREE_THREADED_PYTHON_EXE,
                for_ft,
                getRuntimeWheelhouse(FREE_THREADED_PYTHON_EXE),
                getFreeThreadedEnv(),
                'installed but not importable (no-GIL runtime)',
            )

    def forceReinstallBroken(
        self,
        python_exe: Path,
        requirements: list[RequirementInfo],
        wheelhouse: Path | None,
        env: dict[str, str] | None,
        reason: str,
    ) -> bool:
        """Reinstall packages whose files are present but do not import.

        Pip reports a matching version as "already satisfied", so a wheel whose
        files were never fully written (a broken scipy install) stays broken
        forever unless it is reinstalled explicitly.
        """
        if not requirements:
            return True
        names = ', '.join(requirement.name for requirement in requirements)
        _logger.warning('reinstalling %s (%s)', names, reason)
        self.updateStatusText(self._text('reinstalling', packages=names))
        code = self.runPipUninstall(
            python_exe,
            [requirement.name for requirement in requirements],
            env=env,
        )
        if code != 0:
            _logger.warning('uninstall before reinstall returned %d', code)
        returncode = self.runFastPipInstall(
            python_exe,
            self._active_mirror_url or MIRRORS['PyPI'],
            requirements,
            [getRequirementSpec(requirement) for requirement in requirements],
            env=env,
        )
        if returncode != 0:
            _logger.warning('reinstall failed for %s', names)
            return False
        return True

    def getMissingRuntimeRequirements(self) -> list[RequirementInfo]:
        required = getRequirements()
        missing = getUnsatisfiedRequirements(
            getInstalledPackages(
                PYTHON_EXE, names=[requirement.name for requirement in required]
            ),
            required,
        )
        if self._ft_runtime_ok:
            ft_required = getFreeThreadedRequirements()
            ft_missing = getUnsatisfiedRequirements(
                getInstalledPackages(
                    FREE_THREADED_PYTHON_EXE,
                    env=getFreeThreadedEnv(),
                    names=[requirement.name for requirement in ft_required],
                ),
                ft_required,
            )
            ft_missing = mergeRequirements(
                ft_missing
                + getMissingImports(
                    FREE_THREADED_PYTHON_EXE,
                    ft_required,
                    FREE_THREADED_IMPORT_CHECKS,
                    env=getFreeThreadedEnv(),
                )
            )
            missing = mergeRequirements(missing + ft_missing)
        if not isFullPySideInstalled():
            missing = mergeRequirements(missing + getWebEngineRequirements(required))
        return missing

    def emitInstallProgress(self, value: int, text: str) -> None:
        """Report a percentage of the *current phase*'s own progress."""
        self.progressChanged.emit(max(0, min(100, int(value))), text)

    def beginPhase(self, name: str) -> None:
        """Start a phase: the overall slice and the stage bar switch to it."""
        self.mwindow.setPhase(name)

    def endPhase(self) -> None:
        self.mwindow.endPhase()

    def startElapsedTicker(self, start: int = 0, end: int = 100) -> None:
        """Advance the stage bar and the elapsed label for a phase.

        The phase owns the status label for progress messages only; the ticker
        never writes it, so a package line cannot be overwritten every second.
        """
        self._heartbeat_stop = False
        self._heartbeat_last_second = -1
        self._heartbeat_started_at = time.perf_counter()
        self._invokeOnGui(self._startGuiHeartbeat, start, max(0, end - start), None)

    def stopElapsedTicker(self, final_text: str) -> None:
        self._heartbeat_stop = True
        try:
            self.emitInstallProgress(100, final_text)
            self._invokeOnGui(self._hideElapsedLabel)
        except RuntimeError:
            return

    def startDownloadWatch(
        self,
        callback: Callable[[], None],
        interval: float = WHEEL_WATCH_INTERVAL,
    ) -> tuple[threading.Event, threading.Thread]:
        stop_event = threading.Event()

        def watch() -> None:
            while not stop_event.wait(interval):
                try:
                    callback()
                except Exception as e:
                    _logger.debug('download progress watcher failed: %s', e)

        thread = threading.Thread(
            target=watch,
            daemon=True,
            name='southside-download-watch',
        )
        thread.start()
        return stop_event, thread

    def stopDownloadWatch(
        self,
        stop_event: threading.Event,
        thread: threading.Thread,
    ) -> None:
        stop_event.set()
        thread.join(timeout=1)

    def measureDirectory(self, directory: Path) -> tuple[int, int]:
        total = 0
        wheels = 0
        for path in directory.rglob('*'):
            try:
                if not path.is_file():
                    continue
                total += path.stat().st_size
            except OSError:
                continue
            if path.suffix == '.whl':
                wheels += 1
        return total, wheels

    def heartbeatElapsed(self) -> int:
        return int(time.perf_counter() - self._heartbeat_started_at)

    def _hideElapsedLabel(self) -> None:
        # Called on the GUI thread; the timer may already be gone if the tick
        # path cleaned up first.
        self._stopGuiHeartbeat()
        self.elapsed_label.clear()
        self.elapsed_label.hide()
        self.mwindow.requestWindowResize()

    def _invokeOnGui(self, callback: object, *args: object) -> None:
        if QThread.currentThread() is self.thread():
            callback(*args)  # type: ignore
            return
        self.invokeRequested.emit((callback, args))

    def _runInvoke(self, payload: object) -> None:
        callback, args = payload  # type: ignore
        callback(*args)

    def _startGuiHeartbeat(
        self,
        start: int,
        span: int,
        text_factory: Callable[[int], str] | None,
    ) -> None:
        self._stopGuiHeartbeat()
        self.elapsed_label.show()
        self.mwindow.requestWindowResize()
        self._gui_heartbeat = QTimer(self)
        self._gui_heartbeat.setTimerType(Qt.TimerType.PreciseTimer)
        self._gui_heartbeat.setInterval(HEARTBEAT_TICK_MS)
        self._gui_heartbeat.timeout.connect(
            lambda: self._heartbeatTick(start, span, text_factory)
        )
        self._gui_heartbeat.start()

    def _stopGuiHeartbeat(self) -> None:
        heartbeat = self._gui_heartbeat
        self._gui_heartbeat = None
        if heartbeat is None:
            return
        heartbeat.stop()
        heartbeat.deleteLater()

    def _heartbeatTick(
        self,
        start: int,
        span: int,
        text_factory: Callable[[int], str] | None,
    ) -> None:
        if self._heartbeat_stop:
            self._hideElapsedLabel()
            return
        elapsed = self.heartbeatElapsed()
        if span <= 0:
            value = start
        else:
            value = start + int(span * elapsed / (elapsed + 20))
        phase_reports = self.mwindow.phase in PHASES_WITH_REAL_PROGRESS
        if text_factory is None:
            if not phase_reports:
                # Keep the bar moving without touching the status label, which
                # belongs to the per-package download line.
                self.emitInstallProgress(value, self.status_label.text())
        elif elapsed != self._heartbeat_last_second and not phase_reports:
            # Keep the phase text at one update per second; the elapsed label
            # carries the finer ticks.
            self._heartbeat_last_second = elapsed
            self.emitInstallProgress(value, text_factory(elapsed))
        self.elapsedChanged.emit(self._elapsedText(elapsed))

    def _elapsedText(self, elapsed: int) -> str:
        if self._language == 'zh':
            return f'已用 {elapsed} 秒'
        return f'{elapsed}s elapsed'

    def reportStartupFailure(self, returncode: int) -> None:
        _logger.error('main.py exited with code %d', returncode)
        self._stopGuiHeartbeat()
        self.mwindow.hideSlots()
        self.busy_bar.hide()
        self.status_label.setText(self._text('startup_failed', code=returncode))
        self.elapsed_label.hide()
        self.show()
        self.mwindow.requestWindowResize()

    def runFastPipInstall(
        self,
        python_exe: Path,
        mirror_url: str,
        download_requirements: list[RequirementInfo],
        install_args: list[str],
        env: dict[str, str] | None = None,
        reset_pipeline: bool = True,
    ) -> int:
        ensurePipCacheDirs()
        if not download_requirements:
            return self.runPipInstall(python_exe, mirror_url, install_args, env=env)

        wheelhouse = getRuntimeWheelhouse(python_exe)
        wheelhouse.mkdir(parents=True, exist_ok=True)
        pipeline = WheelPipeline(
            self,
            python_exe,
            mirror_url,
            download_requirements,
            wheelhouse,
            env,
            reset_pipeline=reset_pipeline,
        )
        failed = pipeline.run()
        if failed:
            _logger.warning(
                'streaming wheel pipeline failed for: %s',
                ', '.join(getRequirementSpec(requirement) for requirement in failed),
            )
            return self.runPipInstall(
                python_exe,
                mirror_url,
                install_args,
                wheelhouse=wheelhouse,
                no_index=False,
                env=env,
            )
        self.beginPhase('install')
        self.updateStatusText(self._text('installing'))
        return 0

    def downloadRequirementWheels(
        self,
        python_exe: Path,
        mirror_url: str,
        requirements: list[RequirementInfo],
        wheelhouse: Path,
        env: dict[str, str] | None = None,
    ) -> list[RequirementInfo]:
        missing: list[RequirementInfo] = []
        for requirement in requirements:
            if findCachedWheel(requirement, wheelhouse) is not None:
                self.updateStatus(requirement.name, 'Cached')
                self.markDownloadComplete(requirement.name, False)
            else:
                missing.append(requirement)
        if not missing:
            return []

        if nativeDownloadEnabled():
            failed = self.downloadRequirementWheelsNative(
                python_exe,
                mirror_url,
                missing,
                wheelhouse,
                env=env,
            )
            if not failed:
                return []
            _logger.warning(
                'native download missed %s, falling back to pip',
                ', '.join(requirement.name for requirement in failed),
            )
            return self.downloadRequirementWheelsIndividually(
                python_exe,
                mirror_url,
                failed,
                wheelhouse,
                env=env,
            )

        failed = self.downloadRequirementWheelsBatch(
            python_exe,
            mirror_url,
            missing,
            wheelhouse,
            env=env,
        )
        if not failed:
            return []

        _logger.warning('batch wheel download failed, retrying package-by-package')
        return self.downloadRequirementWheelsIndividually(
            python_exe,
            mirror_url,
            missing,
            wheelhouse,
            env=env,
        )

    def downloadRequirementWheelsBatch(
        self,
        python_exe: Path,
        mirror_url: str,
        requirements: list[RequirementInfo],
        wheelhouse: Path,
        env: dict[str, str] | None = None,
    ) -> list[RequirementInfo]:
        if not requirements:
            return []

        wheelhouse.mkdir(parents=True, exist_ok=True)
        batch_lock = threading.Lock()
        batch_name = ['']
        batch_expected = [0]
        batch_files: dict[str, int] = {}
        self._download_total = max(self._download_total, len(requirements))

        def batch_progress() -> None:
            # Pip streams straight into the wheelhouse, so the bytes on disk are
            # the real download progress, whatever pip prints.
            downloaded, wheels = self.measureDirectory(wheelhouse)
            with batch_lock:
                name = batch_name[0]
                total = batch_expected[0]
            self._download_completed = max(self._download_completed, wheels)
            if not name or total <= 0:
                return
            self.reportDownloadProgress(name, downloaded, total)

        self.startElapsedTicker()
        stop_event, watcher = self.startDownloadWatch(batch_progress)
        command = [
            str(python_exe),
            '-m',
            'pip',
            'download',
            '--disable-pip-version-check',
            '--no-input',
            '--only-binary',
            ':all:',
            '--prefer-binary',
            '--retries',
            PIP_RETRIES,
            '--timeout',
            PIP_TIMEOUT,
            '--cache-dir',
            str(PIP_CACHE_DIR),
            '--index-url',
            mirror_url,
            '--dest',
            str(wheelhouse),
            *[getRequirementSpec(requirement) for requirement in requirements],
        ]
        returncode = 1
        try:
            popen = subprocess.Popen(
                command,
                cwd=str(SCRIPT_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                universal_newlines=True,
                env=getPipEnv(env),
            )
            if popen.stdout:
                for line in popen.stdout:
                    line_text = line.strip()
                    _logger.debug('[download batch] %s', line_text)
                    if line_text.startswith('Collecting '):
                        package = parsePipPackageName(line_text, 'Collecting')
                        if package is not None:
                            self.updateStatus(package, 'Resolving')
                    elif line_text.startswith('Using cached '):
                        package = parsePipPackageName(line_text, 'Using cached')
                        if package is not None:
                            self.updateStatus(package, 'Cached')
                    elif line_text.startswith('Downloading '):
                        package = parsePipPackageName(line_text, 'Downloading')
                        size = parsePipDownloadSize(line_text)
                        if package is not None:
                            with batch_lock:
                                batch_name[0] = package
                                if size is not None:
                                    # Pip repeats this line per progress tick, so
                                    # key by file: a repeat must not inflate the
                                    # total, a new file must add to it.
                                    file_name = line_text.split('Downloading ', 1)[
                                        1
                                    ].split(' (', 1)[0]
                                    batch_files[file_name] = size
                                    batch_expected[0] = sum(batch_files.values())
                            self.updateStatus(package, 'Downloading')
                    elif line_text.startswith('Saved '):
                        package = parseWheelPackageName(line_text.split('Saved ', 1)[1])
                        with batch_lock:
                            batch_name[0] = ''
                        self.updateStatus(package, 'Cached')
            popen.wait()
            returncode = popen.returncode
        except OSError as e:
            _logger.exception(e)
        finally:
            self.stopDownloadWatch(stop_event, watcher)
            self.stopElapsedTicker(self._text('batch_download'))

        if returncode != 0:
            for requirement in requirements:
                self.updateStatus(requirement.name, 'Download Failed')
            return requirements

        for requirement in requirements:
            self.markDownloadComplete(requirement.name, True)
        return []

    def metadataWheelPath(self, wheel: WheelFile) -> Path:
        """Where a wheel downloaded for its metadata is kept for reuse."""
        return stagedWheelPath(wheel)

    def collectWheelClosure(
        self,
        index: WheelIndex,
        requirements: list[RequirementInfo],
        wheelhouse: Path,
    ) -> tuple[list[tuple[RequirementInfo, WheelFile]], list[RequirementInfo]]:
        """Resolve the requirements plus their transitive dependencies.

        Pip can only install offline when every wheel in the graph is in the
        wheelhouse; missing a single dependency like anyio makes pip fall back
        to the index and re-download packages that are already here.
        """
        resolved: list[tuple[RequirementInfo, WheelFile]] = []
        failed: list[RequirementInfo] = []
        # "seen" means already processed; dependencies are queued before that.
        seen: set[str] = set()
        queued = {normalizePackageName(item.name) for item in requirements}
        # Index pages for large projects run to megabytes, so resolve every
        # level of the dependency graph concurrently instead of one at a time.
        level = list(requirements)
        while level:
            batch: list[RequirementInfo] = []
            for requirement in level:
                package = normalizePackageName(requirement.name)
                if package in seen or len(seen) >= MAX_CLOSURE_PACKAGES:
                    continue
                seen.add(package)
                batch.append(requirement)
            if not batch:
                break
            self.mwindow.reportParallel(0, len(batch))
            self.updateStatusText(self._text('resolving_wheels', count=len(batch)))
            outcomes = self.resolveBatch(index, batch, wheelhouse)
            uncached: list[WheelFile] = []
            for requirement in batch:
                candidate = outcomes.get(requirement.name)
                if candidate is not None and candidate.path is None:
                    uncached.append(candidate)
            self.warmWheelMetadata(index, uncached)
            self.warmDependencyResolve(index, uncached, seen, queued)
            done = 0
            next_level: list[RequirementInfo] = []
            for requirement in batch:
                wheel = outcomes.get(requirement.name)
                if wheel is None:
                    _logger.warning('no wheel found for %s', requirement.name)
                    failed.append(requirement)
                    done += 1
                    self.mwindow.reportParallel(done, len(batch))
                    continue
                resolved.append((requirement, wheel))
                queued.add(normalizePackageName(requirement.name))
                done += 1
                self.mwindow.reportParallel(done, len(batch))
                for dependency_wheel in self.dependencyWheels(
                    index,
                    wheel,
                    seen,
                    queued,
                ):
                    resolved.append(dependency_wheel)
                    next_level.append(dependency_wheel[0])
            level = next_level
        # A package can be offered by several parents; keep the first wheel only.
        unique: dict[str, tuple[RequirementInfo, WheelFile]] = {}
        for requirement, wheel in resolved:
            key = normalizePackageName(requirement.name)
            unique.setdefault(key, (requirement, wheel))
        final = list(unique.values())
        _logger.info(
            'resolved %d wheels for %d requested packages',
            len(final),
            len(requirements),
        )
        return final, failed

    def warmWheelMetadata(self, index: WheelIndex, wheels: list[WheelFile]) -> None:
        """Parse a whole level's wheel metadata concurrently.

        A wheel that publishes no PEP 658 metadata has to be downloaded and
        unzipped before its dependencies are known, and the level is expanded
        one wheel at a time below. Parsing here keeps that serial loop from
        paying for every download itself.
        """
        if len(wheels) < 2:
            return
        with ThreadPoolExecutor(max_workers=min(INDEX_WORKERS, len(wheels))) as pool:
            for _ in pool.map(index.wheelMetadata, wheels):
                pass

    def warmDependencyResolve(
        self,
        index: WheelIndex,
        wheels: list[WheelFile],
        seen: set[str],
        queued: set[str],
    ) -> None:
        """Resolve this level's new dependencies in one concurrent pass.

        dependencyWheels() below expands the level one wheel at a time, so
        without this every index lookup it makes would go out on its own. The
        index memo also keeps a package from being resolved again once a later
        level asks for it.
        """
        wanted: dict[str, RequirementInfo] = {}
        for wheel in wheels:
            for requirement in self.wheelDependencies(
                index,
                wheel,
                seen,
                queued | set(wanted),
            ):
                wanted.setdefault(normalizePackageName(requirement.name), requirement)
        if len(wanted) < 2:
            return
        with ThreadPoolExecutor(max_workers=min(INDEX_WORKERS, len(wanted))) as pool:
            for _ in pool.map(index.resolveBest, wanted.values()):
                pass

    def resolveBatch(
        self,
        index: WheelIndex,
        batch: list[RequirementInfo],
        wheelhouse: Path,
    ) -> dict[str, WheelFile | None]:
        """Resolve one level of the dependency graph concurrently."""
        outcomes: dict[str, WheelFile | None] = {}
        pending: list[RequirementInfo] = []
        for requirement in batch:
            cached = findCachedWheel(requirement, wheelhouse)
            if cached is not None and index.matchesTags(cached.name):
                self.showCachedWheel(requirement.name)
                self.markDownloadComplete(requirement.name, False)
                outcomes[requirement.name] = WheelFile(
                    filename=cached.name,
                    url='',
                    sha256='',
                    version=_wheelVersion(cached.name),
                    requires_python='',
                    size=cached.stat().st_size,
                    path=cached,
                )
            else:
                pending.append(requirement)
        if not pending:
            return outcomes
        with ThreadPoolExecutor(
            max_workers=min(MAX_PARALLEL_RESOLVE, len(pending))
        ) as executor:
            future_map = {
                executor.submit(
                    self.resolveForDownload,
                    index,
                    requirement,
                ): requirement
                for requirement in pending
            }
            for future in as_completed(future_map):
                requirement = future_map[future]
                try:
                    outcomes[requirement.name] = future.result()
                except Exception as e:
                    _logger.debug(
                        'native resolve failed for %s: %s',
                        requirement.name,
                        e,
                    )
                    outcomes[requirement.name] = None
        return outcomes

    def resolveForDownload(
        self,
        index: WheelIndex,
        requirement: RequirementInfo,
    ) -> WheelFile | None:
        if requirement.version:
            return index.resolve(requirement)
        return index.resolveBest(requirement)

    def dependencyWheels(
        self,
        index: WheelIndex,
        wheel: WheelFile,
        seen: set[str],
        queued: set[str],
    ) -> list[tuple[RequirementInfo, WheelFile]]:
        found: list[tuple[RequirementInfo, WheelFile]] = []
        for requirement in self.wheelDependencies(index, wheel, seen, queued):
            dependency = index.resolveBest(requirement)
            if dependency is None:
                _logger.debug(
                    'dependency %s of %s not resolvable',
                    requirement.name,
                    wheel.filename,
                )
                continue
            queued.add(normalizePackageName(requirement.name))
            found.append((requirement, dependency))
        return found

    def wheelDependencies(
        self,
        index: WheelIndex,
        wheel: WheelFile,
        seen: set[str],
        queued: set[str],
    ) -> list[RequirementInfo]:
        """Dependency requirements a wheel asks for that we have not seen yet."""
        if wheel.path is not None:
            # Already in the wheelhouse; its dependencies were handled before.
            return []
        metadata = index.wheelMetadata(wheel)
        if metadata is None:
            return []
        found: list[RequirementInfo] = []
        for raw in parseWheelRequirements(metadata):
            if not appliesToThisEnvironment(raw):
                continue
            name = requirementNames(raw)
            package = normalizePackageName(name) if name else ''
            if not package or package in seen or package in queued:
                continue
            if package in _STDLIB_NAMES:
                continue
            found.append(RequirementInfo(name, '', requirementSpecifier(raw)))
        return found

    def downloadRequirementWheelsNative(
        self,
        python_exe: Path,
        mirror_url: str,
        requirements: list[RequirementInfo],
        wheelhouse: Path,
        env: dict[str, str] | None = None,
    ) -> list[RequirementInfo]:
        """Fetch wheels straight from the mirror's simple index.

        Returns the requirements that could not be fetched, so the caller can
        fall back to pip for those.
        """
        wheelhouse.mkdir(parents=True, exist_ok=True)
        index = WheelIndex(mirror_url, python_exe, env=env)
        self.updateStatusText(self._text('resolving_wheels', count=len(requirements)))
        self.beginPhase('resolve')
        self.startElapsedTicker()
        warmArtifactHost()

        resolved, failed = self.collectWheelClosure(index, requirements, wheelhouse)
        self.endPhase()
        self.beginPhase('download')
        to_download = [
            (requirement, wheel) for requirement, wheel in resolved if wheel.url
        ]
        expected_sizes = {
            requirement.name: wheel.size
            for requirement, wheel in to_download
            if wheel.size > 0
        }
        if to_download:
            # Dependencies count too, so the progress line shows how much is left.
            self.updateStatusText(
                self._text('downloading_wheels', count=len(to_download))
            )

        total_download = len(to_download)
        if total_download:
            self._download_total = max(self._download_total, total_download)
        progress_lock = threading.Lock()
        current: dict[str, int] = {
            requirement.name: 0 for requirement, _wheel in to_download
        }
        expected: dict[str, int] = dict(expected_sizes)
        active: dict[str, bool] = {}
        errors: dict[str, str] = {}
        done_flag = threading.Event()
        self._download_completed = 0

        def report() -> None:
            while not done_flag.wait(WHEEL_WATCH_INTERVAL):
                with progress_lock:
                    downloading = [name for name in current if active.get(name)]
                for name in downloading[:SLOT_POOL_SIZE]:
                    self.reportDownloadProgress(
                        name,
                        current[name],
                        expected.get(name, 0),
                    )

        report_thread = threading.Thread(
            target=report,
            daemon=True,
            name='southside-native-progress',
        )
        report_thread.start()

        def fetch(requirement: RequirementInfo, wheel: WheelFile) -> bool:
            target = wheelhouse / wheel.filename
            try:
                staged = wheel.staged_path or self.metadataWheelPath(wheel)
                with progress_lock:
                    size = staged.stat().st_size if staged.exists() else 0
                    current[requirement.name] = size
                    active[requirement.name] = True
                staged_is_verified = wheel.staged_path is not None and staged.exists()
                if staged.exists() and (
                    staged_is_verified or verifyWheelHash(staged, wheel.sha256)
                ):
                    # Already fetched while reading its metadata; move it in
                    # instead of keeping two copies.
                    target.unlink(missing_ok=True)
                    shutil.move(str(staged), str(target))
                    with progress_lock:
                        current[requirement.name] = target.stat().st_size
                        active[requirement.name] = False
                    self.markDownloadComplete(requirement.name, True)
                    return True
                self.updateStatus(requirement.name, 'Downloading')
                # Show the line immediately, before the first bytes land.
                self.reportDownloadProgress(
                    requirement.name,
                    0,
                    expected.get(requirement.name, 0),
                )
                downloadWheelTo(
                    wheel,
                    target,
                    requirement.name,
                    progress_lock,
                    current,
                )
                with progress_lock:
                    current[requirement.name] = target.stat().st_size
                    active[requirement.name] = False
                self.markDownloadComplete(requirement.name, True)
                return True
            except Exception as e:
                _logger.warning('download failed for %s: %s', requirement.name, e)
                _logger.debug('download traceback', exc_info=True)
                errors[requirement.name] = str(e)
                target.unlink(missing_ok=True)
                return False
            finally:
                with progress_lock:
                    active[requirement.name] = False

        workers = min(NATIVE_DOWNLOAD_WORKERS, total_download) or 1
        downloaded_ok = 0
        # One bar per wheel, capped by the slot pool.
        for requirement, _wheel in to_download[:SLOT_POOL_SIZE]:
            self.mwindow.acquireSlot(requirement.name)
        try:
            if to_download:
                with ThreadPoolExecutor(max_workers=workers) as executor:
                    future_map = {
                        executor.submit(fetch, requirement, wheel): requirement
                        for requirement, wheel in to_download
                    }
                    for future in as_completed(future_map):
                        requirement = future_map[future]
                        try:
                            if future.result():
                                downloaded_ok += 1
                            else:
                                failed.append(requirement)
                        except Exception as e:
                            _logger.exception(e)
                            failed.append(requirement)
            for name in list(errors):
                self.updateStatus(name, 'Download Failed')
        finally:
            self.mwindow.hideSlots()
            done_flag.set()
            report_thread.join(timeout=1)
            self.stopElapsedTicker(self._text('download_stage'))
        _logger.info(
            'native download: %d ok, %d failed, %d already cached',
            downloaded_ok,
            len(failed),
            len(resolved) - len(to_download),
        )
        return failed

    def downloadRequirementWheelsIndividually(
        self,
        python_exe: Path,
        mirror_url: str,
        requirements: list[RequirementInfo],
        wheelhouse: Path,
        env: dict[str, str] | None = None,
    ) -> list[RequirementInfo]:
        workers = min(MAX_WHEEL_DOWNLOAD_WORKERS, len(requirements))
        self.beginPhase('download')
        self.startElapsedTicker()
        wheelhouse.mkdir(parents=True, exist_ok=True)
        copy_lock = threading.Lock()

        def download(requirement: RequirementInfo) -> bool:
            if findCachedWheel(requirement, wheelhouse) is not None:
                self.showCachedWheel(requirement.name)
                self.markDownloadComplete(requirement.name, False)
                return True

            self.updateStatus(requirement.name, 'Downloading')
            spec = getRequirementSpec(requirement)
            with tempfile.TemporaryDirectory(prefix='southside-wheel-') as temp_dir:
                temp_path = Path(temp_dir)
                progress_stop = threading.Event()
                progress_lock = threading.Lock()
                expected_bytes = 0
                last_percent = -1
                last_downloaded = 0

                def tempDownloadSize() -> int:
                    total = 0
                    for path in temp_path.rglob('*'):
                        try:
                            if path.is_file():
                                total += path.stat().st_size
                        except OSError:
                            continue
                    return total

                def updateProgress(force: bool = False) -> None:
                    nonlocal last_percent, last_downloaded
                    with progress_lock:
                        total = expected_bytes
                    downloaded = tempDownloadSize()
                    if total > 0:
                        percent = min(99, max(0, int(downloaded * 100 / total)))
                    else:
                        percent = 0
                    if (
                        not force
                        and percent == last_percent
                        and (downloaded == last_downloaded or downloaded <= 0)
                    ):
                        return
                    last_percent = percent
                    last_downloaded = downloaded
                    self.reportDownloadProgress(
                        requirement.name,
                        downloaded,
                        total,
                    )

                def watchProgress() -> None:
                    while not progress_stop.wait(WHEEL_WATCH_INTERVAL):
                        updateProgress()

                progress_thread = threading.Thread(
                    target=watchProgress,
                    daemon=True,
                    name=f'southside-wheel-progress-{requirement.name}',
                )
                progress_thread.start()
                popen = subprocess.Popen(
                    [
                        str(python_exe),
                        '-m',
                        'pip',
                        'download',
                        '--disable-pip-version-check',
                        '--no-input',
                        '--only-binary',
                        ':all:',
                        '--no-deps',
                        '--prefer-binary',
                        '--retries',
                        PIP_RETRIES,
                        '--timeout',
                        PIP_TIMEOUT,
                        '--cache-dir',
                        str(PIP_CACHE_DIR),
                        '--index-url',
                        mirror_url,
                        '--dest',
                        str(temp_path),
                        spec,
                    ],
                    cwd=str(SCRIPT_DIR),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    universal_newlines=True,
                    env=getPipEnv(env),
                )
                try:
                    if popen.stdout:
                        for line in popen.stdout:
                            line_text = line.strip()
                            _logger.debug('[download %s] %s', spec, line_text)
                            if 'Downloading' in line_text:
                                size = parsePipDownloadSize(line_text)
                                if size is not None:
                                    with progress_lock:
                                        # Pip repeats the size line on every
                                        # progress tick; sum only new files.
                                        expected_bytes = max(expected_bytes, size)
                                updateProgress(force=True)
                            live = parsePipProgress(line_text)
                            if live is not None:
                                with progress_lock:
                                    expected_bytes = max(expected_bytes, live[1])
                                updateProgress(force=True)
                    popen.wait()
                    if popen.returncode != 0:
                        self.updateStatus(requirement.name, 'Download Failed')
                        return False
                finally:
                    progress_stop.set()
                    progress_thread.join(timeout=0.5)

                copied = 0
                with copy_lock:
                    for wheel in temp_path.glob('*.whl'):
                        target = wheelhouse / wheel.name
                        if not target.exists():
                            shutil.copy2(wheel, target)
                        copied += 1
                self.markDownloadComplete(requirement.name, copied > 0)
                return True

        failed = []
        try:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                future_map = {
                    executor.submit(download, requirement): requirement
                    for requirement in requirements
                }
                for future in as_completed(future_map):
                    requirement = future_map[future]
                    try:
                        if not future.result():
                            failed.append(requirement)
                    except Exception as e:
                        _logger.exception(e)
                        self.updateStatus(requirement.name, 'Download Failed')
                        failed.append(requirement)
        finally:
            self.stopElapsedTicker(
                self._text('downloading_wheels', count=len(requirements))
            )
        return failed

    def runPipInstall(
        self,
        python_exe: Path,
        mirror_url: str,
        args: list[str],
        wheelhouse: Path | None = None,
        no_index: bool = False,
        env: dict[str, str] | None = None,
    ) -> int:
        ensurePipCacheDirs()
        text_key = 'offline_install' if no_index else 'online_install'
        self.beginPhase('install')
        self.startElapsedTicker()
        self.updateStatusText(self._text(text_key, count=len(args)))
        speed_stop, speed_thread = self.startDownloadWatch(
            self.updateDownloadSpeed,
            0.5,
        )
        command = [
            str(python_exe),
            '-m',
            'pip',
            'install',
            '--disable-pip-version-check',
            '--no-input',
            '--no-compile',
            '--only-binary',
            ':all:',
            '--prefer-binary',
            '--retries',
            PIP_RETRIES,
            '--timeout',
            PIP_TIMEOUT,
            '--cache-dir',
            str(PIP_CACHE_DIR),
        ]
        if no_index:
            command.append('--no-index')
        else:
            command.extend(['--index-url', mirror_url])
        if wheelhouse is not None:
            command.extend(['--find-links', str(wheelhouse)])
        command.extend(args)
        returncode = 1
        try:
            popen = subprocess.Popen(
                command,
                cwd=str(SCRIPT_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                env=getPipEnv(env),
            )
            if popen.stdout:
                installing: list[str] = []
                shown = 0
                for line in popen.stdout:
                    c = line.strip()
                    _logger.debug(c)
                    if 'Collecting' in c:
                        package = parsePipPackageName(c, 'Collecting')
                        if package is not None:
                            self.updateStatus(package, 'Collecting')
                    elif 'Downloading' in c:
                        package = parsePipPackageName(c, 'Downloading')
                        if package is not None:
                            self.updateStatus(package, 'Downloading')
                    elif 'Using cached' in c:
                        package = parsePipPackageName(c, 'Using cached')
                        if package is not None:
                            self.updateStatus(package, 'Cached')
                    elif 'Installing collected packages:' in c:
                        packages_str = c.split('Installing collected packages:')[1]
                        installing = [
                            item.strip()
                            for item in packages_str.split(',')
                            if item.strip()
                        ]
                        self.updateStatusText(
                            self._text('installing_package', package=installing[0])
                            if installing
                            else self._text('installing')
                        )
                    elif 'Successfully installed' in c:
                        packages_str = c.split('Successfully installed')[1]
                        matches = re.findall(r'([a-zA-Z0-9_\-]+)-[\d\.]+', packages_str)
                        for package in matches:
                            self.updateStatus(package, 'Installed')
                    elif installing:
                        # pip prints one "Installing ..." / "Building ..." line per
                        # package; that is the package being written right now.
                        for keyword, state in (
                            ('Installing', 'Installing'),
                            ('Building', 'Building'),
                            ('Uninstalling', 'Uninstalling'),
                        ):
                            if c.startswith(keyword):
                                shown = min(shown + 1, len(installing))
                                self.updateStatusText(
                                    self._text(
                                        'installing_package',
                                        package=installing[shown - 1],
                                    )
                                )
                                break
            popen.wait()
            returncode = popen.returncode
        except OSError as e:
            _logger.exception(e)
        finally:
            self.stopDownloadWatch(speed_stop, speed_thread)
            self.stopElapsedTicker(self._text(text_key, count=len(args)))

        if returncode == 0:
            self.emitInstallProgress(
                99,
                self._text('checking_install'),
            )
        return returncode

    def runPipUninstall(
        self,
        python_exe: Path,
        package_names: list[str],
        env: dict[str, str] | None = None,
    ) -> int:
        if python_exe == PYTHON_EXE:
            package_names = [
                name
                for name in package_names
                if normalizePackageName(name) not in {'shiboken6', 'pyside6-essentials'}
            ]
            if not package_names:
                return 0
        ensurePipCacheDirs()
        popen = subprocess.Popen(
            [
                str(python_exe),
                '-m',
                'pip',
                'uninstall',
                '--disable-pip-version-check',
                '-y',
                *package_names,
            ],
            cwd=str(SCRIPT_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=getPipEnv(env),
        )
        if popen.stdout:
            for line in popen.stdout:
                _logger.debug(line.strip())
        popen.wait()
        return popen.returncode

    def updateStatusText(self, text: str) -> None:
        def apply() -> None:
            self.status_label.setText(text)
            # A longer status line wraps and needs one more row of height.
            self.mwindow.applyWindowHeight()

        self.task.emit(apply)

    def updateProgressUi(self, value: int, text: str) -> None:
        self.status_label.setText(text)
        self.mwindow.applyWindowHeight()

    def reportDownloadProgress(
        self,
        package_name: str,
        downloaded_bytes: int,
        total_bytes: int,
    ) -> None:
        """Update one package's download line, measuring its speed as it goes."""
        normalized = normalizePackageName(package_name)
        with self._download_progress_lock:
            previous = self._download_active.get(normalized)
        if (
            previous is not None
            and downloaded_bytes <= 0
            and previous[1] <= 0
            and previous[2] > 0
        ):
            # Already showing this package waiting for its first byte; do not
            # re-emit the same line.
            return
        if total_bytes > 0:
            percent = min(99, max(0, int(downloaded_bytes * 100 / total_bytes)))
        else:
            percent = 0
        speed = self._measureDownloadSpeed(normalized, downloaded_bytes)
        self.updateDownloadProgress(
            package_name,
            percent,
            downloaded_bytes,
            total_bytes,
            speed,
        )

    def updateDownloadProgress(
        self,
        package_name: str,
        package_percent: int,
        downloaded_bytes: int,
        total_bytes: int = 0,
        bytes_per_second: float = 0.0,
    ) -> None:
        if self._download_total <= 0:
            return
        normalized = normalizePackageName(package_name)
        percent = package_percent
        if total_bytes <= 0:
            # Pip did not announce a size; bytes still count, the ratio does not.
            percent = 0
            total_bytes = max(total_bytes, downloaded_bytes)
        now = time.perf_counter()
        with self._download_progress_lock:
            previous_percent = self._download_progress.get(normalized)
            state = self._download_speed.get(normalized)
            # New bytes are worth showing; an unchanged readout is throttled.
            progressed = state is None or downloaded_bytes != state.last_bytes
            throttled = (
                not progressed
                and previous_percent == percent
                and state is not None
                and now - state.last_emit < DOWNLOAD_EMIT_INTERVAL
            )
            if state is not None:
                state.last_emit = now
                state.last_bytes = downloaded_bytes
            self._download_progress[normalized] = percent
            self._download_active[normalized] = (
                package_name,
                downloaded_bytes,
                total_bytes,
                bytes_per_second,
            )
            headline = self._pickHeadlineLocked(normalized)
            done = self._download_completed
            total = self._download_total
            entry = self._download_active[headline]
            total_percent = sum(self._download_progress.values()) / (100 * total)
        if headline == normalized and throttled:
            return
        self.mwindow.updateSlot(
            package_name,
            percent,
            self._downloadText(headline, entry, done, total),
        )
        self.emitInstallProgress(
            total_percent * 100.0,
            self._downloadText(headline, entry, done, total),
        )

    def _pickHeadlineLocked(self, updated: str) -> str:
        """Keep one package on the label until it finishes."""
        if not self._download_active:
            return updated
        current = self._download_headline
        if current in self._download_active:
            return current
        # Nothing shown yet, or the shown package finished: take the least
        # advanced one that is left.
        headline = min(
            self._download_active,
            key=lambda name: (
                self._download_progress.get(name, 0),
                -self._download_active[name][1],
            ),
        )
        self._download_headline = headline
        return headline

    def showCachedWheel(self, package_name: str) -> None:
        if self._download_total <= 0:
            return
        self.emitInstallProgress(
            self._download_completed * 100.0 / max(1, self._download_total),
            self._text(
                'cached',
                package=package_name,
                current=min(self._download_total, self._download_completed + 1),
                total=self._download_total,
            ),
        )

    def _downloadText(
        self,
        normalized: str,
        entry: tuple[str, int, int, float],
        done: int,
        total: int,
    ) -> str:
        package_name = entry[0]
        _, downloaded_bytes, total_bytes, speed = entry
        with self._download_progress_lock:
            percent = self._download_progress.get(normalized, 0)
        # Packages that already finished, plus this one.
        current = min(total, done + 1)
        if total_bytes > 0:
            ratio = f'{formatBytes(downloaded_bytes)}/{formatBytes(total_bytes)}'
        else:
            ratio = f'{formatBytes(downloaded_bytes)}/?'
        return self._text(
            'downloading',
            package=package_name,
            percent=percent,
            done=ratio,
            speed=formatSpeed(speed) if speed > 0 else '...',
            current=current,
            total=total,
        )

    def updateDownloadSpeed(self) -> None:
        with self._download_progress_lock:
            active = list(self._download_active.values())
        for package_name, downloaded_bytes, total_bytes, _ in active:
            if total_bytes <= 0:
                continue
            percent = min(99, max(0, int(downloaded_bytes * 100 / total_bytes)))
            self.updateDownloadProgress(
                package_name,
                percent,
                downloaded_bytes,
                total_bytes,
                self._measureDownloadSpeed(
                    normalizePackageName(package_name), downloaded_bytes
                ),
            )

    def _measureDownloadSpeed(self, normalized: str, downloaded_bytes: int) -> float:
        now = time.perf_counter()
        with self._download_progress_lock:
            state = self._download_speed.get(normalized)
            if state is None:
                self._download_speed[normalized] = _DownloadSpeedState(
                    downloaded_bytes, now, 0.0
                )
                return 0.0
            state.samples.append((now, downloaded_bytes))
            while state.samples and now - state.samples[0][0] > 1.0:
                state.samples.pop(0)
            baseline_time, baseline_bytes = state.samples[0]
            elapsed = now - baseline_time
            moved = downloaded_bytes - baseline_bytes
            if elapsed >= 0.3 and moved > 0:
                state.bytes_per_second = moved / elapsed
            return state.bytes_per_second

    def markDownloadComplete(self, package_name: str, downloaded: bool) -> None:
        normalized = normalizePackageName(package_name)
        with self._download_progress_lock:
            already_complete = self._download_progress.get(normalized, 0) >= 100
            self._download_progress[normalized] = 100
            self._download_active.pop(normalized, None)
            self._download_speed.pop(normalized, None)
            if self._download_headline == normalized:
                self._download_headline = ''
        if already_complete:
            return
        self._download_completed = min(
            self._download_total, self._download_completed + 1
        )
        text_key = 'downloaded' if downloaded else 'cached'
        self.mwindow.releaseSlot(package_name)
        self.emitInstallProgress(
            self._download_completed * 100.0 / max(1, self._download_total),
            self._text(
                text_key,
                package=package_name,
                current=self._download_completed,
                total=self._download_total,
            ),
        )

    def updateStatus(self, package_name: str, status: str) -> None:
        self.updateStatusText(f'{package_name}: {status}')

    def testLatency(self, mirror_name: str, mirror_url: str):
        _logger.debug('testing latency of %s: %s', mirror_name, mirror_url)
        request = Request(mirror_url)
        start_time = time.perf_counter()
        try:
            with urlopen(request, timeout=MIRROR_LATENCY_TIMEOUT) as response:
                if response.status != 200:
                    return
                end_time = time.perf_counter()
                latency = end_time - start_time
                with self.latency_lock:
                    if not self.latency_testing:
                        return
                    self.latency_testing = False
                self.latencyFinished.emit(mirror_name, mirror_url, latency)
        except Exception:
            return

    def finishLatencyFallback(self) -> None:
        deadline = time.perf_counter() + MIRROR_LATENCY_TIMEOUT + 1
        for thread in self.latency_test_threads:
            remaining = max(0, deadline - time.perf_counter())
            thread.join(timeout=remaining)
        with self.latency_lock:
            if not self.latency_testing:
                return
            self.latency_testing = False
        self.latencyFinished.emit(
            'PyPI', MIRRORS['PyPI'], float(MIRROR_LATENCY_TIMEOUT)
        )

    def startTestLatency(self) -> None:
        if self._check_started:
            return
        self._check_started = True
        self.beginPhase('audit')
        self.startElapsedTicker()
        threading.Thread(
            target=self._startTestLatency,
            daemon=True,
            name='southside-bootstrap-check',
        ).start()

    def _startTestLatency(self) -> None:
        self.progressChanged.emit(
            5,
            self._text('checking_runtime', runtime='GIL Python'),
        )
        self.mwindow.reportParallel(0, 2)
        required = getRequirements()
        installed = getInstalledPackages(
            PYTHON_EXE, names=[requirement.name for requirement in required]
        )
        unsatisfied = getUnsatisfiedRequirements(installed, required)
        if not isFullPySideInstalled():
            _logger.info('PySide6 WebEngine files need repair')
            unsatisfied = mergeRequirements(
                unsatisfied + getWebEngineRequirements(required)
            )
        self._gil_installed = installed
        self._gil_unsatisfied = unsatisfied
        self.mwindow.reportParallel(1, 2)

        ft_unsatisfied: list[RequirementInfo] = []
        if FREE_THREADED_PYTHON_EXE.exists():
            self.progressChanged.emit(
                50,
                self._text('checking_runtime', runtime='no-GIL Python'),
            )
            if isFreeThreadedPython(FREE_THREADED_PYTHON_EXE):
                self._ft_runtime_ok = True
                ft_required = getFreeThreadedRequirements()
                ft_installed = getInstalledPackages(
                    FREE_THREADED_PYTHON_EXE,
                    env=getFreeThreadedEnv(),
                    names=[requirement.name for requirement in ft_required],
                )
                ft_unsatisfied = getUnsatisfiedRequirements(ft_installed, ft_required)
                self.progressChanged.emit(
                    80,
                    self._text('checking_imports', runtime='no-GIL Python'),
                )
                ft_unsatisfied = mergeRequirements(
                    ft_unsatisfied
                    + getMissingImports(
                        FREE_THREADED_PYTHON_EXE,
                        ft_required,
                        FREE_THREADED_IMPORT_CHECKS,
                        env=getFreeThreadedEnv(),
                        already_unsatisfied=ft_unsatisfied,
                    )
                )
                self._ft_installed = ft_installed
                self._ft_unsatisfied = ft_unsatisfied
                _logger.info(
                    '%d no-GIL packages installed, %d required',
                    len(ft_installed),
                    len(ft_required),
                )
            else:
                self._ft_runtime_ok = False
                _logger.warning(
                    'free-threaded Python failed validation: %s',
                    FREE_THREADED_PYTHON_EXE,
                )
        else:
            self._ft_runtime_ok = False
            _logger.warning(
                'free-threaded Python not found: %s', FREE_THREADED_PYTHON_EXE
            )

        _logger.info(f'{len(installed)} installed, {len(required)} required')
        if not unsatisfied and not ft_unsatisfied:
            _logger.info('all requirements satisfied')
            self.endPhase()
            self.beginPhase('start')
            self.allDone.emit()
            return
        self.endPhase()
        _logger.info(f'{len(unsatisfied)} requirements need install/update')
        if ft_unsatisfied:
            _logger.info(
                '%d no-GIL requirements need install/update', len(ft_unsatisfied)
            )
        self._download_total = len(unsatisfied) + len(ft_unsatisfied)
        self._download_completed = 0
        self._download_progress.clear()
        self._download_active.clear()
        self._download_speed.clear()

        self.mirrorChoiceRequested.emit()


if __name__ == '__main__':
    hideInheritedConsole()
    app = QApplication([])
    bwindow = BootstrapWindow()
    bwindow.allDone.connect(runMain)
    QTimer.singleShot(0, bwindow.startTestLatency)
    app.exec()
    for name in ('stdout', '__stdout__', 'stderr', '__stderr__'):
        stream = getattr(sys, name, None)
        if stream is None:
            continue
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
        setattr(sys, name, None)
