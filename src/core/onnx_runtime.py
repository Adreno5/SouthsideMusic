from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import psutil
import requests

from core.downloader import downloadFile
from core.worker_output import cleanOutput, decodeOutput

_logger = logging.getLogger(__name__)
ONNX_RUNTIME_DATA_DIR = Path(__file__).resolve().parents[2] / 'data' / 'onnxruntime'
RUNTIME_MANIFEST_VERSION = 3
PROGRESS_DOWNLOAD_PIP = 'Downloading runtime installer'
PROGRESS_INSTALL = 'Installing ONNX Runtime and ONNX ASR'
PROGRESS_CHECK = 'Checking ONNX Runtime'
PROGRESS_READY = 'ONNX Runtime is ready'
_install_lock = threading.RLock()
installLock = _install_lock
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


def _pipInstall(
    pip_path: Path,
    packages: Path,
    requirements: list[str],
    no_deps: bool,
) -> None:
    command = [
        sys.executable,
        '-I',
        '-c',
        "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('pip',run_name='__main__')",
        str(pip_path),
        'install',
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
    if no_deps:
        command.append('--no-deps')
    completed = subprocess.run(
        [*command, *requirements],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=3600,
        creationflags=_creationFlags(),
    )
    if completed.returncode:
        output = completed.stdout
        if isinstance(output, bytes):
            output = cleanOutput(decodeOutput(output))
        raise RuntimeError(str(output)[-6000:].strip())


def installOnnxRuntime(progress: Callable[[str, float], None]) -> None:
    hardware = getOnnxRuntimeHardware()
    with _install_lock:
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
            with requests.get('https://pypi.org/pypi/pip/json', timeout=30) as response:
                response.raise_for_status()
                pip_info = response.json()
            wheel = next(
                item for item in pip_info['urls'] if item['filename'].endswith('.whl')
            )
            pip_path = directory / wheel['filename']
            downloadFile(wheel['url'], pip_path, sha256=wheel['digests']['sha256'])
            packages = directory / 'packages'
            runtime_requirement = (
                'onnxruntime-gpu[cuda,cudnn]>=1.24,<1.27'
                if hardware.device == 'cuda'
                else 'onnxruntime>=1.24,<2'
            )
            progress(PROGRESS_INSTALL, 0.08)
            _pipInstall(pip_path, packages, [runtime_requirement], False)
            _pipInstall(pip_path, packages, ['onnx-asr>=0.14,<1'], True)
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
