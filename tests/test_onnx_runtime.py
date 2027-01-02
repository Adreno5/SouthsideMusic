from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import override
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core import onnx_runtime
from core import model_proxy


class OnnxRuntimeTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(patch.stopall)
        self.cached_get = onnx_runtime.getOnnxRuntimeHardware
        self.original_get = self.cached_get.__wrapped__
        self.cached_get.cache_clear()
        self.hardware = SimpleNamespace(
            runtime_package='onnxruntime',
            runtime_label='ONNX Runtime CPU',
            device='cpu',
            description='Test CPU',
            ram_gb=16.0,
            vram_mb=0,
            cores=8,
        )
        patch.object(
            onnx_runtime, 'ONNX_RUNTIME_DATA_DIR', Path(self.temp.name)
        ).start()
        patch.object(
            onnx_runtime, 'getOnnxRuntimeHardware', return_value=self.hardware
        ).start()

    @override
    def tearDown(self) -> None:
        self.cached_get.cache_clear()

    def test_cpu_hardware_detection(self) -> None:
        self.cached_get.cache_clear()
        memory = SimpleNamespace(total=16 * 1024**3)
        with (
            patch.object(onnx_runtime.psutil, 'virtual_memory', return_value=memory),
            patch.object(onnx_runtime.os, 'cpu_count', return_value=8),
            patch.object(onnx_runtime.shutil, 'which', return_value=None),
        ):
            hardware = self.original_get()
        self.assertEqual(hardware.device, 'cpu')
        self.assertEqual(hardware.runtime_package, 'onnxruntime')
        self.assertEqual(hardware.runtime_label, 'ONNX Runtime CPU')
        self.assertIn('16.0 GB RAM', hardware.description)
        self.assertIn('8 CPU threads', hardware.description)
        self.assertEqual(hardware.ram_gb, 16.0)
        self.assertEqual(hardware.vram_mb, 0)
        self.assertEqual(hardware.cores, 8)

    def test_cuda_hardware_detection_and_old_driver_fallback(self) -> None:
        self.cached_get.cache_clear()
        memory = SimpleNamespace(total=32 * 1024**3)
        completed = SimpleNamespace(stdout='NVIDIA GeForce RTX 4080, 8192, 572.10\n')
        with (
            patch.object(onnx_runtime.psutil, 'virtual_memory', return_value=memory),
            patch.object(onnx_runtime.os, 'cpu_count', return_value=16),
            patch.object(onnx_runtime.shutil, 'which', return_value='nvidia-smi.exe'),
            patch.object(onnx_runtime.subprocess, 'run', return_value=completed),
        ):
            hardware = self.original_get()
        self.assertEqual(hardware.device, 'cuda')
        self.assertEqual(hardware.runtime_package, 'onnxruntime-gpu')
        self.assertEqual(hardware.runtime_label, 'ONNX Runtime CUDA 12')
        self.assertEqual(hardware.vram_mb, 8192)
        self.assertIn('RTX 4080', hardware.description)
        self.cached_get.cache_clear()
        old = SimpleNamespace(stdout='NVIDIA GeForce GTX 1050, 4096, 550.10\n')
        with (
            patch.object(onnx_runtime.psutil, 'virtual_memory', return_value=memory),
            patch.object(onnx_runtime.os, 'cpu_count', return_value=8),
            patch.object(onnx_runtime.shutil, 'which', return_value='nvidia-smi.exe'),
            patch.object(onnx_runtime.subprocess, 'run', return_value=old),
        ):
            fallback = self.original_get()
        self.assertEqual(fallback.device, 'cpu')
        self.assertIn('GTX 1050', fallback.description)

    def test_runtime_path_and_providers(self) -> None:
        self.assertEqual(
            onnx_runtime.runtimePath(),
            Path(self.temp.name) / 'runtime' / f'{sys.implementation.cache_tag}-cpu',
        )
        self.assertEqual(onnx_runtime.runtimeProviders(), ['CPUExecutionProvider'])
        cuda = SimpleNamespace(
            runtime_package='onnxruntime-gpu',
            runtime_label='ONNX Runtime CUDA 12',
            device='cuda',
            description='GPU',
            ram_gb=16.0,
            vram_mb=8192,
            cores=8,
        )
        with patch.object(onnx_runtime, 'getOnnxRuntimeHardware', return_value=cuda):
            self.assertEqual(
                onnx_runtime.runtimeProviders(),
                ['CUDAExecutionProvider', 'CPUExecutionProvider'],
            )
            self.assertTrue(onnx_runtime.runtimePath().name.endswith('-cuda'))

    def test_runtime_ready_manifest_validation(self) -> None:
        self.assertFalse(onnx_runtime.isOnnxRuntimeReady())
        directory = onnx_runtime.runtimePath()
        directory.mkdir(parents=True)
        for package in ('onnxruntime', 'onnx_asr'):
            package_path = directory / package
            package_path.mkdir()
            (package_path / '__init__.py').write_text('', encoding='utf-8')
        manifest = {
            'runtime': onnx_runtime.RUNTIME_MANIFEST_VERSION,
            'python': sys.implementation.cache_tag,
            'device': 'cpu',
        }
        (directory / '.ready.json').write_text(json.dumps(manifest), encoding='utf-8')
        self.assertTrue(onnx_runtime.isOnnxRuntimeReady())
        manifest['runtime'] -= 1
        (directory / '.ready.json').write_text(json.dumps(manifest), encoding='utf-8')
        self.assertFalse(onnx_runtime.isOnnxRuntimeReady())
        manifest['runtime'] += 1
        manifest['python'] = 'other'
        (directory / '.ready.json').write_text(json.dumps(manifest), encoding='utf-8')
        self.assertFalse(onnx_runtime.isOnnxRuntimeReady())
        manifest['python'] = sys.implementation.cache_tag
        manifest['device'] = 'cuda'
        (directory / '.ready.json').write_text(json.dumps(manifest), encoding='utf-8')
        self.assertFalse(onnx_runtime.isOnnxRuntimeReady())

    def test_download_file_rejects_partial_and_checksum_mismatch(self) -> None:
        destination = Path(self.temp.name) / 'model.bin'
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {'content-length': '10'}
        response.iter_content.return_value = [b'partial']
        with patch.object(onnx_runtime.requests, 'get', return_value=response):
            with self.assertRaises(ValueError):
                onnx_runtime.downloadFile('https://example.com/model.bin', destination)
        self.assertFalse(destination.exists())
        self.assertEqual(list(destination.parent.glob('*.part')), [])
        response.headers = {'content-length': '7'}
        response.iter_content.return_value = [b'partial']
        with patch.object(onnx_runtime.requests, 'get', return_value=response):
            with self.assertRaises(ValueError):
                onnx_runtime.downloadFile(
                    'https://example.com/model.bin',
                    destination,
                    sha256='0' * 64,
                )
        self.assertFalse(destination.exists())

    def test_download_file_writes_verified_file(self) -> None:
        destination = Path(self.temp.name) / 'model.bin'
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {'content-length': '7'}
        response.iter_content.return_value = [b'partial']
        import hashlib

        digest = hashlib.sha256(b'partial').hexdigest()
        progress: list[float] = []
        with patch.object(onnx_runtime.requests, 'get', return_value=response):
            onnx_runtime.downloadFile(
                'https://example.com/model.bin',
                destination,
                progress.append,
                sha256=digest,
                size=7,
            )
        self.assertEqual(destination.read_bytes(), b'partial')
        self.assertEqual(progress[-1], 1.0)

    def test_install_runtime_progresses_and_writes_manifest(self) -> None:
        response = MagicMock()
        response.__enter__.return_value = response
        response.json.return_value = {
            'urls': [
                {
                    'filename': 'pip-1.whl',
                    'url': 'https://example/pip.whl',
                    'digests': {'sha256': 'abc'},
                }
            ]
        }
        calls: list[list[str]] = []

        def run(command: list[str], **kwargs: object) -> MagicMock:
            calls.append(command)
            if '--target' in command:
                target = Path(command[command.index('--target') + 1])
                self.assertEqual(kwargs['env']['TMPDIR'], str(target.parent.resolve()))
            process = MagicMock()
            process.__enter__.return_value = process
            process.returncode = 0
            process.stdout = ['Downloading runtime.whl\n', 'Progress 24 of 80\n']
            return process

        def fake_download(url: str, destination: Path, **kwargs: object) -> None:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b'wheel')

        progress: list[tuple[str, float]] = []
        details: list[onnx_runtime.DownloadDetail] = []
        with (
            patch.object(onnx_runtime.requests, 'get', return_value=response),
            patch.object(onnx_runtime, 'downloadFile', side_effect=fake_download),
            patch.object(onnx_runtime.subprocess, 'run', side_effect=run),
            patch.object(onnx_runtime.subprocess, 'Popen', side_effect=run),
        ):
            onnx_runtime.installOnnxRuntime(
                lambda m, f: progress.append((m, f)), details.append
            )
        self.assertIn(onnx_runtime.DownloadDetail('runtime.whl', 24, 80), details)
        self.assertIn(onnx_runtime.DownloadDetail('Downloading runtime.whl'), details)
        for command in calls[:2]:
            self.assertIn('--verbose', command)
            self.assertIn('--progress-bar=raw', command)
        self.assertEqual(progress[0], (onnx_runtime.PROGRESS_DOWNLOAD_PIP, 0.0))
        self.assertIn((onnx_runtime.PROGRESS_INSTALL, 0.08), progress)
        self.assertIn((onnx_runtime.PROGRESS_CHECK, 0.4), progress)
        self.assertEqual(progress[-1], (onnx_runtime.PROGRESS_READY, 1.0))
        self.assertEqual(len(calls), 3)
        self.assertTrue(any('onnxruntime>=1.24,<2' in c for c in calls[0]))
        self.assertEqual(calls[1][-2:], ['--no-deps', 'onnx-asr>=0.14,<1'])
        self.assertIn('--probe', calls[2])
        directory = onnx_runtime.runtimePath()
        manifest = json.loads((directory / '.ready.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['runtime'], onnx_runtime.RUNTIME_MANIFEST_VERSION)
        self.assertEqual(manifest['device'], 'cpu')
        self.assertFalse(any(directory.parent.glob('.install-*')))

    def test_install_runtime_skips_when_ready(self) -> None:
        directory = onnx_runtime.runtimePath()
        directory.mkdir(parents=True)
        for package in ('onnxruntime', 'onnx_asr'):
            package_path = directory / package
            package_path.mkdir()
            (package_path / '__init__.py').write_text('', encoding='utf-8')
        (directory / '.ready.json').write_text(
            json.dumps({
                'runtime': onnx_runtime.RUNTIME_MANIFEST_VERSION,
                'python': sys.implementation.cache_tag,
                'device': 'cpu',
            }),
            encoding='utf-8',
        )
        progress: list[tuple[str, float]] = []
        with patch.object(onnx_runtime.requests, 'get') as get:
            onnx_runtime.installOnnxRuntime(lambda m, f: progress.append((m, f)))
        get.assert_not_called()
        self.assertEqual(progress, [(onnx_runtime.PROGRESS_READY, 1.0)])

    def test_queue_timeout_does_not_release_another_install(self) -> None:
        progress = MagicMock()
        with patch.object(onnx_runtime, 'installLock') as lock:
            lock.acquire.return_value = False
            with self.assertRaisesRegex(TimeoutError, 'install_queue_timeout'):
                onnx_runtime.installOnnxRuntime(progress)
            progress.assert_called_once_with('Waiting for another installation', 0.0)
            lock.release.assert_not_called()

    def test_silent_pip_is_stopped(self) -> None:
        with (
            patch.object(onnx_runtime.subprocess, 'Popen') as popen,
            patch.object(onnx_runtime, 'monotonic', side_effect=[0, 301, 301]),
        ):
            process = popen.return_value.__enter__.return_value
            process.stdout = []
            with self.assertRaisesRegex(TimeoutError, 'install_pip_timeout'):
                onnx_runtime.pipInstall(
                    Path('pip.whl'), Path(self.temp.name), ['onnxruntime'], False, None
                )
            process.kill.assert_called_once()

    def test_manual_proxy_used_by_pip_and_model_requests(self) -> None:
        for scheme in ('http', 'socks5h'):
            address = f'{scheme}://127.0.0.1:1080'
            with (
                patch.object(model_proxy.cfg, 'model_download_proxy', address),
                patch.object(onnx_runtime.subprocess, 'Popen') as popen,
                patch.object(model_proxy.requests, 'get') as get,
            ):
                process = popen.return_value.__enter__.return_value
                process.stdout = []
                process.returncode = 0
                onnx_runtime.pipInstall(
                    Path('test.whl'), Path(self.temp.name), ['onnxruntime'], False, None
                )
                command = popen.call_args.args[0]
                self.assertEqual(command[command.index('--proxy') + 1], address)
                self.assertEqual(popen.call_args.kwargs['env']['HTTPS_PROXY'], address)
                model_proxy.checkModelNetwork()
                self.assertEqual(get.call_count, 3)
                for call in get.call_args_list:
                    self.assertEqual(
                        call.kwargs['proxies'], {'http': address, 'https': address}
                    )

    def test_proxy_validation_and_system_label(self) -> None:
        for value in (
            'socks5h://host:0',
            'http://test:70000',
            'http://u:p@host:8000',
            'ftp://test:20',
            'http://host:80/path',
        ):
            with self.assertRaises(ValueError):
                model_proxy.proxyAddress(value)
        with (
            patch.object(model_proxy.cfg, 'model_download_proxy', ''),
            patch.object(
                model_proxy.requests.utils,
                'get_environ_proxies',
                return_value={'https': 'http://u:secret@host:80'},
            ),
        ):
            proxy = model_proxy.modelProxy('https://pypi.org/')
            self.assertEqual(model_proxy.proxyLabel(proxy), 'http://host:80')

    def test_socks_https_pool_keeps_destination_ssl_context(self) -> None:
        script = """
import ensurepip
import ssl
import sys
from pathlib import Path
wheel = next((Path(ensurepip.__file__).parent / '_bundled').glob('pip-*.whl'))
sys.path.insert(0, str(wheel))
sys.path.append(sys.argv[1])
from core.model_pip import configureSocks
from pip._internal.network.session import HTTPAdapter
configureSocks()
context = ssl.create_default_context()
adapter = HTTPAdapter(ssl_context=context)
manager = adapter.proxy_manager_for('socks5h://127.0.0.1:1080', proxy_ssl_context=context)
pool = manager.connection_from_url('https://pypi.org/')
assert pool.conn_kw['ssl_context'] is context
assert 'proxy_ssl_context' not in pool.conn_kw
"""
        subprocess.run(
            [
                sys.executable,
                '-I',
                '-B',
                '-c',
                script,
                str(Path(__file__).resolve().parents[1] / 'src'),
            ],
            check=True,
            timeout=30,
        )


if __name__ == '__main__':
    unittest.main()
