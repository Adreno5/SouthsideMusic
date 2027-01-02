from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.request import Request

from PySide6.QtWidgets import QApplication, QProgressBar

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bootstrap
import build
from src.core.free_threaded_worker import FreeThreadedJsonSender


class BootstrapImportCheckTests(unittest.TestCase):
    def test_shared_packages_are_repaired_in_the_runtime_that_failed(self) -> None:
        packages = [
            bootstrap.RequirementInfo(name, '1')
            for name in ('numpy', 'scipy', 'pillow')
        ]
        for main, worker in (([], packages), (packages, []), ([], [])):
            with self.subTest(main=bool(main), worker=bool(worker)):
                window = Mock(
                    _ft_runtime_ok=True, _gil_unsatisfied=[], _ft_unsatisfied=[]
                )
                window.getMissingRuntimeRequirements.side_effect = lambda: (
                    bootstrap.BootstrapWindow.getMissingRuntimeRequirements(window)
                )
                window._repairMissing.side_effect = lambda *args: (
                    bootstrap.BootstrapWindow._repairMissing(window, *args)
                )
                with (
                    patch.object(bootstrap, 'getRequirements', return_value=packages),
                    patch.object(
                        bootstrap, 'getFreeThreadedRequirements', return_value=packages
                    ),
                    patch.object(
                        bootstrap,
                        'getInstalledPackages',
                        side_effect=[main, worker] * 2,
                    ),
                    patch.object(bootstrap, 'isFullPySideInstalled', return_value=True),
                    patch.object(bootstrap, 'getMissingImports', return_value=[]),
                ):
                    bootstrap.BootstrapWindow.installRequirements(window)
                expected = []
                if not main:
                    expected.append(bootstrap.PYTHON_EXE)
                if not worker:
                    expected.append(bootstrap.FREE_THREADED_PYTHON_EXE)
                self.assertEqual(
                    [
                        call.args[0]
                        for call in window.forceReinstallBroken.call_args_list
                    ],
                    expected,
                )
                if main:
                    window.allDone.emit.assert_called_once()
                    self.assertFalse(window._ft_runtime_ok)
                else:
                    window.allDone.emit.assert_not_called()

    def test_worker_failure_disables_only_the_launched_process(self) -> None:
        with (
            patch.dict(os.environ, {'SOUTHSIDE_DISABLE_FT_WORKER': '0'}),
            patch.object(bootstrap, 'bwindow', Mock(_ft_runtime_ok=False), create=True),
            patch.object(bootstrap, 'app', create=True),
            patch.object(bootstrap, 'FREE_THREADED_PYTHON_EXE', Path(sys.executable)),
            patch.object(bootstrap.subprocess, 'Popen') as launch,
        ):
            launch.return_value.returncode = 0
            bootstrap.runMain()
            self.assertEqual(os.environ['SOUTHSIDE_DISABLE_FT_WORKER'], '0')
            with patch.dict(os.environ, launch.call_args.kwargs['env']):
                worker = FreeThreadedJsonSender()
                with patch.object(worker, '_findInterpreter') as find:
                    self.assertIsNone(worker.call('capabilities', {}))
                find.assert_not_called()

    def test_check_crash_only_reports_pending_imports(self) -> None:
        numpy = bootstrap.RequirementInfo('numpy')
        scipy = bootstrap.RequirementInfo('scipy')
        with (
            patch.object(bootstrap, 'IMPORT_CHECK_ATTEMPTS', 2),
            patch.object(bootstrap, 'IMPORT_CHECK_RETRY_DELAY', 0),
            patch.object(
                bootstrap,
                '_runImportCheck',
                side_effect=[
                    ({'scipy'}, [], ''),
                    (None, [], 'crashed'),
                ],
            ),
        ):
            missing = bootstrap.getMissingImports(
                Path('python.exe'),
                [numpy, scipy],
                bootstrap.FREE_THREADED_IMPORT_CHECKS,
            )
        self.assertEqual(missing, [scipy])

    def test_installed_package_scan_filters_names_and_keeps_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime = Path(temp_dir) / 'python'
            site_packages = runtime / 'Lib' / 'site-packages'
            site_packages.mkdir(parents=True)
            distributions = {
                'numpy-2.5.3.dist-info': ('numpy', '2.5.3'),
                'numpy-2.4.0.dist-info': ('numpy', '2.4.0'),
                'pyside6_fluent_widgets-1.11.3.dist-info': (
                    'pyside6-fluent-widgets',
                    '1.11.3',
                ),
                'legacy_pkg-1.0.egg-info': ('legacy-pkg', '1.0'),
                'pip-26.0.dist-info': ('pip', '26.0'),
            }
            for directory, (name, version) in distributions.items():
                metadata_dir = site_packages / directory
                metadata_dir.mkdir()
                metadata_file = (
                    'PKG-INFO' if directory.endswith('.egg-info') else 'METADATA'
                )
                (metadata_dir / metadata_file).write_text(
                    f'Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n',
                    encoding='utf-8',
                )
            (site_packages / 'unrelated-1.0.dist-info').mkdir()

            with patch.object(bootstrap.subprocess, 'run') as run:
                installed = bootstrap.getInstalledPackages(
                    runtime / 'python.exe',
                    names=['numpy', 'pyside6-fluent-widgets', 'legacy_pkg'],
                )

        self.assertEqual(
            {(package.name, package.version) for package in installed},
            {
                ('numpy', '2.5.3'),
                ('numpy', '2.4.0'),
                ('pyside6-fluent-widgets', '1.11.3'),
                ('legacy-pkg', '1.0'),
            },
        )
        run.assert_not_called()

    def test_skips_imports_for_packages_already_scheduled_for_install(self) -> None:
        required = [
            bootstrap.RequirementInfo('numpy', '2.5.3'),
            bootstrap.RequirementInfo('pillow', '12.3.0'),
        ]

        with patch.object(
            bootstrap,
            '_runImportCheck',
            return_value=(set(), [], ''),
        ) as run_check:
            missing = bootstrap.getMissingImports(
                Path('python.exe'),
                required,
                {'numpy': 'numpy', 'pillow': 'PIL'},
                already_unsatisfied=[required[0]],
            )

        self.assertEqual(missing, [])
        run_check.assert_called_once_with(Path('python.exe'), {'pillow': 'PIL'}, None)

    def test_checks_all_imports_when_no_packages_are_unsatisfied(self) -> None:
        required = [
            bootstrap.RequirementInfo('numpy', '2.5.3'),
            bootstrap.RequirementInfo('pillow', '12.3.0'),
        ]

        with patch.object(
            bootstrap,
            '_runImportCheck',
            return_value=(set(), [], ''),
        ) as run_check:
            missing = bootstrap.getMissingImports(
                Path('python.exe'),
                required,
                {'numpy': 'numpy', 'pillow': 'PIL'},
            )

        self.assertEqual(missing, [])
        run_check.assert_called_once_with(
            Path('python.exe'),
            {'numpy': 'numpy', 'pillow': 'PIL'},
            None,
        )


class BootstrapWheelTests(unittest.TestCase):
    def test_offline_index_ignores_wheels_for_other_runtime(self) -> None:
        mirror = bootstrap.MIRRORS['PyPI']
        key = f'{bootstrap._indexCacheKey(mirror)}:numpy'
        index = bootstrap.WheelIndex(mirror, Path('python.exe'))
        index._tag_cache = [('cp314', 'cp314t', 'win_amd64')]
        index._interpreter_tag = 'cp314'
        index._entries[key] = {
            'time': time.time(),
            'files': [
                {
                    'filename': f'numpy-1-cp314-{abi}-win_amd64.whl',
                    'url': 'file:///numpy',
                }
                for abi in ('cp314t', 'cp314', 'abi3')
            ],
        }
        with patch.object(bootstrap, 'fetchBytes', side_effect=OSError('offline')):
            wheel = index.resolve(bootstrap.RequirementInfo('numpy', '1'))
        self.assertIsNotNone(wheel)
        self.assertEqual(wheel.filename, 'numpy-1-cp314-cp314t-win_amd64.whl')
        self.assertEqual(
            index.resolveCached(bootstrap.RequirementInfo('numpy', '1')), wheel
        )

    def test_truncated_cached_wheel_is_downloaded_again(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / 'Lib/site-packages').mkdir(parents=True)
            wheel = root / 'demo-1-py3-none-any.whl'
            wheel.write_bytes(b'PKtruncated')
            source = root / 'source.zip'
            with zipfile.ZipFile(source, 'w') as archive:
                archive.writestr('demo/__init__.py', b'')
            pipeline = bootstrap.WheelPipeline(
                Mock(),
                root / 'python.exe',
                '',
                [bootstrap.RequirementInfo('demo', '1')],
                root,
                None,
            )
            replacement = bootstrap.WheelFile(wheel.name, source.as_uri(), '', '1', '')
            with (
                patch.object(bootstrap, 'DATA_DIR', root),
                patch.object(pipeline.index, 'resolve', return_value=replacement),
            ):
                self.assertEqual(pipeline.run(), [])
            self.assertEqual(wheel.read_bytes(), source.read_bytes())

    def test_missing_packages_start_install_without_mirror_selection(self) -> None:
        window = Mock()
        required = [bootstrap.RequirementInfo('demo', '1')]
        with (
            patch.object(bootstrap, 'getRequirements', return_value=required),
            patch.object(bootstrap, 'getInstalledPackages', return_value=[]),
            patch.object(bootstrap, 'isFullPySideInstalled', return_value=True),
            patch.object(bootstrap, 'FREE_THREADED_PYTHON_EXE') as runtime,
        ):
            runtime.exists.return_value = False
            bootstrap.BootstrapWindow._checkRequirements(window)
        window.installRequirements.assert_called_once_with()
        window.allDone.emit.assert_not_called()

    def test_index_waits_for_compatible_version_and_resolves_relative_links(
        self,
    ) -> None:
        index = bootstrap.WheelIndex(bootstrap.MIRRORS['PyPI'], Path(sys.executable))
        ready = threading.Barrier(len(bootstrap.MIRRORS), timeout=3)

        def fetch(url: str, accept: str, **kwargs: object) -> bytes:
            ready.wait()
            version = 2 if url.startswith(bootstrap.MIRRORS['Huawei']) else 1
            return (
                f'<a href="../../packages/demo-{version}-py3-none-any.whl">demo</a>'
            ).encode()

        with (
            patch.object(bootstrap, 'fetchBytes', side_effect=fetch) as requests,
            patch.object(index, '_writeCacheEntries'),
        ):
            wheel = index.resolve(bootstrap.RequirementInfo('demo', '2'))
        self.assertEqual(requests.call_count, len(bootstrap.MIRRORS))
        self.assertIsNotNone(wheel)
        self.assertEqual(
            wheel.url,
            'https://repo.huaweicloud.com/repository/pypi/packages/demo-2-py3-none-any.whl',
        )

    def test_each_package_follows_the_leader_without_waiting_for_slow_reads(
        self,
    ) -> None:
        block = 64 * 1024
        payload = b'PK' + bytes(block * 4 - 2)
        with tempfile.TemporaryDirectory() as temp_dir:
            for name, winner in [('first', 'a'), ('second', 'b')]:
                progress: list[int | None] = []
                wheel = bootstrap.WheelFile(
                    f'{name}.whl',
                    f'https://a/{name}.whl',
                    hashlib.sha256(payload).hexdigest(),
                    '1',
                    '',
                    on_progress=progress.append,
                )
                other = f'https://b/{name}.whl'
                ready = threading.Barrier(2, timeout=3)
                leading = threading.Event()
                release = threading.Event()
                closed = threading.Event()

                def openMirror(request: Request, timeout: float) -> BytesIO:
                    ready.wait()
                    stream = BytesIO(payload)
                    stream.headers = {'Content-Length': str(len(payload))}
                    if request.host == winner:
                        if not leading.wait(3):
                            raise TimeoutError
                        return stream
                    read = stream.read

                    def slowRead(size: int) -> bytes:
                        if stream.tell():
                            leading.set()
                            release.wait(3)
                        return read(size)

                    stream.read = slowRead
                    stream.close = closed.set
                    return stream

                target = Path(temp_dir) / wheel.filename
                with (
                    patch.object(bootstrap, 'alternateWheelUrls', return_value=[other]),
                    patch.object(bootstrap, 'urlopen', side_effect=openMirror),
                ):
                    try:
                        bootstrap.downloadWheelTo(wheel, target, name)
                        self.assertFalse(closed.is_set())
                        self.assertEqual(target.read_bytes(), payload)
                        self.assertEqual(list(Path(temp_dir).rglob('*.part')), [])
                    finally:
                        release.set()
                        self.assertTrue(closed.wait(3))
                self.assertEqual(progress, [0, 25, 50, 75, 99, 100])

    def test_all_invalid_mirrors_leave_existing_file_intact(self) -> None:
        progress: list[int | None] = []
        wheel = bootstrap.WheelFile(
            'demo.whl', 'file:///demo.whl', '', '1', '', on_progress=progress.append
        )
        bad = BytesIO(b'PKtruncated')
        bad.headers = {'Content-Length': '500'}
        html = BytesIO(b'<html>error</html>')
        html.headers = {}
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(bootstrap, 'alternateWheelUrls', return_value=['file:///bad']),
            patch.object(bootstrap, 'urlopen', side_effect=[bad, html]),
        ):
            target = Path(temp_dir) / wheel.filename
            target.write_bytes(b'original')
            with self.assertRaises(ValueError):
                bootstrap.downloadWheelTo(wheel, target, 'demo')
            self.assertEqual(target.read_bytes(), b'original')
            self.assertEqual(list(Path(temp_dir).iterdir()), [target])
            self.assertNotIn(100, progress)

    def test_locked_binaries_must_match_the_wheel(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime = Path(temp_dir)
            site = runtime / 'Lib' / 'site-packages'
            wheel = runtime / 'test.whl'
            files = ['shiboken6/Shiboken.pyd', 'PySide6/Qt6Core.dll']
            with zipfile.ZipFile(wheel, 'w') as archive:
                for name in files:
                    target = site / name
                    target.parent.mkdir(parents=True)
                    target.write_bytes(b'same')
                    archive.writestr(name, b'same')
                archive.writestr('package.dist-info/METADATA', b'installed')

            def replace(source: Path, target: Path) -> None:
                if target.suffix in {'.dll', '.pyd'}:
                    raise PermissionError(target)
                source.rename(target)

            with patch.object(os, 'replace', replace):
                bootstrap.installWheelArchive(wheel, runtime / 'python.exe')
                self.assertEqual(
                    (site / 'package.dist-info/METADATA').read_bytes(), b'installed'
                )
                (site / files[0]).write_bytes(b'diff')
                with self.assertRaises(PermissionError):
                    bootstrap.installWheelArchive(wheel, runtime / 'python.exe')
            self.assertEqual((site / files[0]).read_bytes(), b'diff')
            self.assertEqual(list(site.rglob('*.part')), [])

    def test_packaged_qt_versions_survive_pruning_and_webengine_repair(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            raw = Path(temp_dir)
            runtime = raw / 'python'
            site = runtime / 'Lib' / 'site-packages'
            for package in bootstrap.PYSIDE_REQUIREMENT_NAMES:
                name = package.replace('-', '_')
                directory = site / f'{name}-6.11.2.dist-info'
                directory.mkdir(parents=True)
                (directory / 'METADATA').write_text(
                    f'Name: {name}\nVersion: 6.11.2\n', encoding='utf-8'
                )
            build._prune_windows(raw)
            installed = bootstrap.getInstalledPackages(runtime / 'python.exe')
            self.assertEqual(
                set(bootstrap.getInstalledVersionSets(installed)),
                bootstrap.PYSIDE_REQUIREMENT_NAMES,
            )
            window = Mock()
            window.runFastPipInstall.return_value = 0
            bootstrap.BootstrapWindow.installRuntimeRequirements(
                window,
                'GIL Python',
                runtime / 'python.exe',
                installed,
                '',
                site_packages=site,
                reinstall_pyside=True,
                installed=installed,
            )
            window.runPipUninstall.assert_not_called()
            self.assertEqual(
                window.runFastPipInstall.call_args.args[3], ['pyside6_addons==6.11.2']
            )

    def test_pipeline_reports_bytes_and_reuses_installed_qt(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            site = root / 'Lib' / 'site-packages'
            metadata = site / 'shiboken6-6.11.2.dist-info'
            metadata.mkdir(parents=True)
            (metadata / 'METADATA').write_text(
                'Name: shiboken6\nVersion: 6.11.2\n', encoding='utf-8'
            )
            source = root / 'demo-1-py3-none-any.whl'
            with zipfile.ZipFile(source, 'w') as archive:
                archive.writestr('demo/data', bytes(256 * 1024))
                archive.writestr(
                    'demo-1.dist-info/METADATA', 'Requires-Dist: shiboken6==6.11.2\n'
                )
            wheel = bootstrap.WheelFile(
                source.name,
                source.as_uri(),
                '',
                '1',
                '',
                metadata_url=f'{source.as_uri()}.metadata',
            )
            window = Mock()
            pipeline = bootstrap.WheelPipeline(
                window,
                root / 'python.exe',
                '',
                [bootstrap.RequirementInfo('demo', '1')],
                root / 'wheels',
                None,
            )
            with (
                patch.object(bootstrap, 'DATA_DIR', root),
                patch.object(bootstrap, 'fetchBytes') as metadata_request,
                patch.object(pipeline.index, 'resolve', return_value=wheel),
                patch.object(pipeline.index, 'resolveBest') as resolve_best,
            ):
                self.assertEqual(pipeline.run(), [])
            resolve_best.assert_not_called()
            metadata_request.assert_not_called()
            self.assertTrue((site / 'demo/data').is_file())
            updates = window.mwindow.updateSlot.call_args_list
            self.assertEqual({call.args[0] for call in updates}, {'demo'})
            progress = [call.args[1] for call in updates]
            self.assertEqual(progress[0], 0)
            self.assertTrue(any(0 < value < 99 for value in progress))
            self.assertEqual(progress[-1], 100)
            self.assertEqual(progress, sorted(set(progress)))

    def test_download_bars_follow_their_own_chips(self) -> None:
        app = QApplication.instance() or QApplication([])
        board = bootstrap.PipelineBoard(lambda fn, *args: fn(*args))
        package = bootstrap.RequirementInfo('numpy')
        gil = package.wheelLabel(bootstrap.PYTHON_EXE)
        no_gil = package.wheelLabel(bootstrap.FREE_THREADED_PYTHON_EXE)
        board.updateSlot(gil, None)
        first = board._chips[gil].findChild(QProgressBar)
        self.assertEqual(first.maximum(), 0)
        board.updateSlot(no_gil, 42)
        second = board._chips[no_gil].findChild(QProgressBar)
        board.updateSlot(gil, 76)
        self.assertEqual((first.value(), second.value()), (76, 42))
        board.movePackage(gil, 'install')
        self.assertTrue(first.isHidden())
        self.assertFalse(second.isHidden())
        board.movePackage(no_gil, 'done', 'Download failed')
        self.assertTrue(second.isHidden())
        board.deleteLater()
        app.processEvents()

    def test_unknown_size_and_bad_mirror_do_not_report_early_completion(self) -> None:
        progress: list[int | None] = []
        payload = b'PK' + bytes(128 * 1024)
        wheel = bootstrap.WheelFile(
            'demo.whl',
            'file:///demo.whl',
            hashlib.sha256(payload).hexdigest(),
            '1',
            '',
            on_progress=progress.append,
        )
        bad = BytesIO(b'PKwrong')
        good = BytesIO(payload)
        bad.headers = {}
        good.headers = {'Content-Length': str(len(payload))}
        rejected = threading.Event()
        bad.close = rejected.set

        def openMirror(request: Request, timeout: float) -> BytesIO:
            if request.full_url == 'file:///bad':
                return bad
            if not rejected.wait(3):
                raise TimeoutError
            return good

        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(bootstrap, 'alternateWheelUrls', return_value=['file:///bad']),
            patch.object(bootstrap, 'urlopen', side_effect=openMirror),
        ):
            target = Path(temp_dir) / wheel.filename
            bootstrap.downloadWheelTo(wheel, target, 'demo')
            self.assertEqual(target.read_bytes(), payload)
        self.assertEqual(progress[:2], [None, 0])
        self.assertEqual(progress.count(100), 1)
        self.assertEqual(progress[-1], 100)


if __name__ == '__main__':
    unittest.main()
