from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication, QProgressBar

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bootstrap
import build


class BootstrapImportCheckTests(unittest.TestCase):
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
            wheel = bootstrap.WheelFile(source.name, source.as_uri(), '', '1', '')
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
                patch.object(pipeline.index, 'resolve', return_value=wheel),
                patch.object(pipeline.index, 'resolveBest') as resolve_best,
            ):
                self.assertEqual(pipeline.run(), [])
            resolve_best.assert_not_called()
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
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(bootstrap, 'alternateWheelUrls', return_value=['file:///bad']),
            patch.object(bootstrap, 'urlopen', side_effect=[bad, good]),
        ):
            target = Path(temp_dir) / wheel.filename
            bootstrap.downloadWheelTo(wheel, target, 'demo')
            self.assertEqual(target.read_bytes(), payload)
        self.assertEqual(progress[:2], [None, 0])
        self.assertEqual(progress.count(100), 1)
        self.assertEqual(progress[-1], 100)


if __name__ == '__main__':
    unittest.main()
