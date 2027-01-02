from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from time import monotonic

import psutil
import requests

from core.downloader import DetailCallback, DownloadDetail, downloadFile
from core.model_proxy import modelProxies, modelProxy, proxyLabel
from core.worker_output import cleanOutput, decodeOutput

_logger = logging.getLogger(__name__)
ONNX_RUNTIME_DATA_DIR = Path(__file__).resolve().parents[2] / 'data' / 'onnxruntime'
RUNTIME_MANIFEST_VERSION = 3
PROGRESS_DOWNLOAD_PIP = 'Downloading runtime installer'
PROGRESS_INSTALL = 'Installing ONNX Runtime and ONNX ASR'
PROGRESS_CHECK = 'Checking ONNX Runtime'
PROGRESS_READY = 'ONNX Runtime is ready'
installLock = threading.RLock()
_OFFLINE_FLAGS = {
    'HF_HUB_OFFLINE': '1',
    'TRANSFORMERS_OFFLINE': '1',
    'HF_HUB_DISABLE_TELEMETRY': '1',
    'DO_NOT_TRACK': '1',
}


@dataclass(frozen=True)
class OnnxRuntimeHardware:
    runtime_package: str
    runtime_label: str
    device: str
    description: str
    ram_gb: float
    vram_mb: int
    cores: int


def _creationFlags() -> int:
    return subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0


@lru_cache(maxsize=1)
def getOnnxRuntimeHardware() -> OnnxRuntimeHardware:
    ram_gb = psutil.virtual_memory().total / 1024**3
    cores = os.cpu_count() or 1
    description = f'{ram_gb:.1f} GB RAM · {cores} CPU threads'
    executable = shutil.which('nvidia-smi')
    if executable:
        try:
            result = subprocess.run(
                [
                    executable,
                    '--query-gpu=name,memory.total,driver_version',
                    '--format=csv,noheader,nounits',
                ],
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=_creationFlags(),
                check=True,
            )
            for line in result.stdout.splitlines()[:1]:
                name, memory, driver = [part.strip() for part in line.rsplit(',', 2)]
                vram = int(memory)
                description += f' · {name} ({vram / 1024:.1f} GB VRAM)'
                if int(driver.split('.')[0]) >= 572 and vram >= 2048:
                    return OnnxRuntimeHardware(
                        'onnxruntime-gpu',
                        'ONNX Runtime CUDA 12',
                        'cuda',
                        description,
                        ram_gb,
                        vram,
                        cores,
                    )
        except (OSError, ValueError, subprocess.SubprocessError):
            _logger.debug('NVIDIA runtime detection failed', exc_info=True)
    return OnnxRuntimeHardware(
        'onnxruntime',
        'ONNX Runtime CPU',
        'cpu',
        description,
        ram_gb,
        0,
        cores,
    )


def runtimePath() -> Path:
    return (
        ONNX_RUNTIME_DATA_DIR
        / 'runtime'
        / f'{sys.implementation.cache_tag}-{getOnnxRuntimeHardware().device}'
    )


def runtimeProviders() -> list[str]:
    if getOnnxRuntimeHardware().device == 'cuda':
        return ['CUDAExecutionProvider', 'CPUExecutionProvider']
    return ['CPUExecutionProvider']


def isOnnxRuntimeReady() -> bool:
    directory = runtimePath()
    try:
        manifest = json.loads((directory / '.ready.json').read_text(encoding='utf-8'))
        if (
            manifest['runtime'] != RUNTIME_MANIFEST_VERSION
            or manifest['python'] != sys.implementation.cache_tag
            or manifest['device'] != getOnnxRuntimeHardware().device
        ):
            return False
        return all(
            (directory / package / '__init__.py').is_file()
            for package in ('onnxruntime', 'onnx_asr')
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _probeRuntime(runtime: Path, device: str) -> None:
    worker = Path(__file__).with_name('onnx_runtime_worker.py')
    environment = os.environ.copy()
    environment.update(_OFFLINE_FLAGS)
    environment['PYTHONIOENCODING'] = 'utf-8'
    completed = subprocess.run(
        [sys.executable, '-I', str(worker), '--probe', str(runtime), device],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=environment,
        timeout=180,
        creationflags=_creationFlags(),
    )
    if completed.returncode:
        output = completed.stdout
        if isinstance(output, bytes):
            output = cleanOutput(decodeOutput(output))
        raise RuntimeError(str(output)[-6000:].strip() or 'ONNX Runtime probe failed')


@contextmanager
def modelInstall(progress: Callable[[str, float], None]) -> Iterator[None]:
    if not installLock.acquire(blocking=False):
        progress('Waiting for another installation', 0.0)
        if not installLock.acquire(timeout=300):
            raise TimeoutError('setting_page.install_queue_timeout')
    try:
        yield
    finally:
        installLock.release()


def downloadPip(directory: Path, detail: DetailCallback | None) -> Path:
    url = 'https://pypi.org/pypi/pip/json'
    proxies = modelProxies(url)
    if detail:
        detail(DownloadDetail('PyPI  ·  ' + proxyLabel(proxies.get('https', ''))))
    _logger.info('Fetching pip release metadata from PyPI')
    with requests.get(url, timeout=30, proxies=proxies) as response:
        response.raise_for_status()
        pip_info = response.json()
    wheel = next(item for item in pip_info['urls'] if item['filename'].endswith('.whl'))
    pip_path = directory / wheel['filename']
    proxies = modelProxies(wheel['url'])
    if detail:
        detail(
            DownloadDetail(
                'files.pythonhosted.org  ·  ' + proxyLabel(proxies.get('https', ''))
            )
        )
    downloadFile(
        wheel['url'],
        pip_path,
        sha256=wheel['digests']['sha256'],
        detail=detail,
        proxies=proxies,
    )
    return pip_path


def pipInstall(
    pip_path: Path,
    packages: Path,
    requirements: list[str],
    no_deps: bool,
    detail: DetailCallback | None,
) -> None:
    command = [
        sys.executable,
        '-I',
        '-u',
        '-X',
        'utf8',
        str(Path(__file__).with_name('model_pip.py')),
        str(pip_path),
        'install',
        '--verbose',
        '--progress-bar=raw',
        '--target',
        str(packages),
        '--index-url',
        'https://pypi.org/simple/',
        '--only-binary=:all:',
        '--disable-pip-version-check',
        '--no-input',
        '--no-compile',
        '--no-warn-script-location',
    ]
    proxy = modelProxy('https://pypi.org/simple/')
    environment = {**os.environ, 'TMPDIR': str(packages.parent.resolve())}
    if proxy:
        environment.update(PIP_PROXY=proxy, HTTP_PROXY=proxy, HTTPS_PROXY=proxy)
        if '@' not in proxy:
            command.extend(['--proxy', proxy])
    if no_deps:
        command.append('--no-deps')
    if detail:
        detail(DownloadDetail('pip  ·  ' + proxyLabel(proxy)))
        detail(DownloadDetail('pip install --verbose ' + ' '.join(requirements)))
    with subprocess.Popen(
        [*command, *requirements],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=environment,
        encoding='utf-8',
        errors='replace',
        creationflags=_creationFlags(),
    ) as process:
        output = ''
        last_output = monotonic()
        deadline = last_output + 3600
        stream = process.stdout
        if stream is None:
            raise RuntimeError('pip output is unavailable')

        def readOutput() -> None:
            nonlocal output, last_output
            filename = requirements[0]
            for line in stream:
                line = cleanOutput(line).rstrip()
                if not line:
                    continue
                last_output = monotonic()
                match = re.fullmatch(r'Progress (\d+) of (\d+)', line.strip())
                if match:
                    if detail:
                        detail(DownloadDetail(filename, int(match[1]), int(match[2])))
                else:
                    if line.lstrip().startswith('Downloading '):
                        filename = line.split()[1].split('?')[0].rsplit('/', 1)[-1]
                    if detail:
                        detail(DownloadDetail(line))
                    output = (output + line + '\n')[-6000:]

        reader = threading.Thread(target=readOutput, daemon=True)
        reader.start()
        try:
            while True:
                remaining = min(deadline, last_output + 300) - monotonic()
                if remaining <= 0:
                    process.kill()
                    if monotonic() >= deadline:
                        raise TimeoutError('setting_page.install_pip_limit')
                    raise TimeoutError('setting_page.install_pip_timeout')
                try:
                    process.wait(timeout=remaining)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            reader.join(timeout=5)
        if process.returncode:
            raise RuntimeError(
                output.strip() or f'pip exited with {process.returncode}'
            )


def installOnnxRuntime(
    progress: Callable[[str, float], None], detail: DetailCallback | None = None
) -> None:
    hardware = getOnnxRuntimeHardware()
    with modelInstall(progress):
        if isOnnxRuntimeReady():
            progress(PROGRESS_READY, 1.0)
            return
        ONNX_RUNTIME_DATA_DIR.mkdir(parents=True, exist_ok=True)
        needed = (4500 if hardware.device == 'cuda' else 700) * 1024**2
        if shutil.disk_usage(ONNX_RUNTIME_DATA_DIR).free < needed:
            raise OSError(
                f'ONNX Runtime needs at least {needed / 1024**3:.1f} GB free space'
            )
        progress(PROGRESS_DOWNLOAD_PIP, 0.0)
        runtime = runtimePath()
        runtime.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix='.install-', dir=runtime.parent
        ) as work:
            directory = Path(work)
            pip_path = downloadPip(directory, detail)
            packages = directory / 'packages'
            runtime_requirement = (
                'onnxruntime-gpu[cuda,cudnn]>=1.24,<1.27'
                if hardware.device == 'cuda'
                else 'onnxruntime>=1.24,<2'
            )
            progress(PROGRESS_INSTALL, 0.08)
            pipInstall(pip_path, packages, [runtime_requirement], False, detail)
            pipInstall(pip_path, packages, ['onnx-asr>=0.14,<1'], True, detail)
            packages.mkdir(parents=True, exist_ok=True)
            progress(PROGRESS_CHECK, 0.4)
            _probeRuntime(packages, hardware.device)
            (packages / '.ready.json').write_text(
                json.dumps({
                    'runtime': RUNTIME_MANIFEST_VERSION,
                    'python': sys.implementation.cache_tag,
                    'device': hardware.device,
                }),
                encoding='utf-8',
            )
            if runtime.exists():
                if not runtime.resolve().is_relative_to(
                    ONNX_RUNTIME_DATA_DIR.resolve()
                ):
                    raise ValueError('Invalid ONNX Runtime path')
                runtime.rename(directory / 'previous')
            packages.rename(runtime)
        progress(PROGRESS_READY, 1.0)
