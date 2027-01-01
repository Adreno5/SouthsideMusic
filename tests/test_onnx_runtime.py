from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import override
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core import onnx_runtime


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

        def run(command: list[str], **kwargs: object) -> SimpleNamespace:
            calls.append(command)
            return SimpleNamespace(returncode=0, stdout='')

        def fake_download(url: str, destination: Path, **kwargs: object) -> None:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b'wheel')

        progress: list[tuple[str, float]] = []
        with (
            patch.object(onnx_runtime.requests, 'get', return_value=response),
            patch.object(onnx_runtime, 'downloadFile', side_effect=fake_download),
            patch.object(onnx_runtime.subprocess, 'run', side_effect=run),
        ):
            onnx_runtime.installOnnxRuntime(lambda m, f: progress.append((m, f)))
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


if __name__ == '__main__':
    unittest.main()
