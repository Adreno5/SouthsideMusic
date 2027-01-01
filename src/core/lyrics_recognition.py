from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import queue
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import requests

from core.config import cfg
from core.downloader import downloadFile
from core.lyric_formats import LyricLine, LyricWord, parseYrc, toLrc, toYrc
from core.onnx_runtime import (
    ONNX_RUNTIME_DATA_DIR,
    getOnnxRuntimeHardware,
    installLock,
    installOnnxRuntime,
    isOnnxRuntimeReady,
    runtimePath,
)
from core.worker_output import cleanOutput, decodeOutput

if TYPE_CHECKING:
    from core.models import SongStorable

_logger = logging.getLogger(__name__)
RECOGNITION_DATA_DIR = (
    Path(__file__).resolve().parents[2] / 'data' / 'lyrics_recognition'
)
MODELS_DIR = ONNX_RUNTIME_DATA_DIR / 'models'
RECOGNITION_PIPELINE_VERSION = 1
WHISPER_SOURCE_TYPES = ('huggingface',)
QWEN_SOURCE_TYPES = ('huggingface', 'url_tar')

Provider = Literal['whisper', 'qwen3_asr']
SpeedRating = Literal['very_fast', 'fast', 'medium', 'slow']
QualityRating = Literal['basic', 'good', 'high']
PROVIDERS: tuple[Provider, ...] = ('whisper', 'qwen3_asr')
PROVIDER_LABELS: dict[str, str] = {'whisper': 'Whisper', 'qwen3_asr': 'Qwen3-ASR'}
PROGRESS_DOWNLOAD_MODEL = 'Downloading recognition model'
PROGRESS_DOWNLOAD_MODEL_FILE = 'Downloading recognition model file'
PROGRESS_CHECK_MODEL = 'Checking recognition model'
PROGRESS_DOWNLOAD_ALIGNER = 'Downloading forced aligner model'
PROGRESS_DOWNLOAD_ALIGNER_FILE = 'Downloading forced aligner model file'
PROGRESS_CHECK_ALIGNER = 'Checking forced aligner model'
PROGRESS_ENGINE_READY = 'Recognition engine is ready'
QWEN_ALIGNER_REPO = 'istupakov/qwen3-asr-0.6b-onnx'
QWEN_ALIGNER_FILES = (
    'alignment-model.int8.onnx',
    'alignment.json',
    'vocab.txt',
)
QWEN_ALIGNER_REQUIRED = ('alignment-model.int8.onnx', 'alignment.json', 'vocab.txt')
WHISPER_ROOT_FILES = (
    'config.json',
    'generation_config.json',
    'vocab.json',
    'added_tokens.json',
    'tokenizer.json',
    'tokenizer_config.json',
    'preprocessor_config.json',
    'special_tokens_map.json',
)


@dataclass(frozen=True)
class RecognitionModelSpec:
    provider: Provider
    name: str
    label: str
    repository: str
    quantization: str
    precision: str
    size_mb: int
    ram_gb: int
    vram_gb: float
    speed: SpeedRating
    quality: QualityRating
    source: str = 'huggingface'
    url: str = ''


def _whisper(
    name: str,
    label: str,
    repository: str,
    quantization: str,
    precision: str,
    size_mb: int,
    ram_gb: int,
    vram_gb: float,
    speed: SpeedRating,
    quality: QualityRating,
) -> RecognitionModelSpec:
    return RecognitionModelSpec(
        'whisper',
        name,
        label,
        repository,
        quantization,
        precision,
        size_mb,
        ram_gb,
        vram_gb,
        speed,
        quality,
    )


def _qwen(
    name: str,
    label: str,
    repository: str,
    quantization: str,
    precision: str,
    size_mb: int,
    ram_gb: int,
    vram_gb: float,
    speed: SpeedRating,
    quality: QualityRating,
    source: str = 'huggingface',
    url: str = '',
) -> RecognitionModelSpec:
    return RecognitionModelSpec(
        'qwen3_asr',
        name,
        label,
        repository,
        quantization,
        precision,
        size_mb,
        ram_gb,
        vram_gb,
        speed,
        quality,
        source,
        url,
    )


RECOGNITION_MODELS: tuple[RecognitionModelSpec, ...] = (
    _whisper(
        'tiny-fp32',
        'Whisper Tiny · FP32',
        'onnx-community/whisper-tiny_timestamped',
        '',
        'FP32',
        160,
        1,
        1.0,
        'very_fast',
        'basic',
    ),
    _whisper(
        'tiny-int8',
        'Whisper Tiny · INT8',
        'onnx-community/whisper-tiny_timestamped',
        'int8',
        'INT8',
        75,
        1,
        0.5,
        'very_fast',
        'basic',
    ),
    _whisper(
        'tiny-q4',
        'Whisper Tiny · Q4',
        'onnx-community/whisper-tiny_timestamped',
        'q4',
        'Q4',
        65,
        1,
        0.5,
        'very_fast',
        'basic',
    ),
    _whisper(
        'base-fp32',
        'Whisper Base · FP32',
        'onnx-community/whisper-base_timestamped',
        '',
        'FP32',
        320,
        1,
        1.5,
        'fast',
        'good',
    ),
    _whisper(
        'base-int8',
        'Whisper Base · INT8',
        'onnx-community/whisper-base_timestamped',
        'int8',
        'INT8',
        95,
        1,
        0.8,
        'fast',
        'good',
    ),
    _whisper(
        'base-q4',
        'Whisper Base · Q4',
        'onnx-community/whisper-base_timestamped',
        'q4',
        'Q4',
        85,
        1,
        0.8,
        'fast',
        'good',
    ),
    _whisper(
        'base-bnb4',
        'Whisper Base · BNB4',
        'onnx-community/whisper-base_timestamped',
        'bnb4',
        'BNB4',
        90,
        1,
        0.8,
        'fast',
        'good',
    ),
    _whisper(
        'small-fp32',
        'Whisper Small · FP32',
        'onnx-community/whisper-small_timestamped',
        '',
        'FP32',
        970,
        2,
        2.0,
        'medium',
        'good',
    ),
    _whisper(
        'small-int8',
        'Whisper Small · INT8',
        'onnx-community/whisper-small_timestamped',
        'int8',
        'INT8',
        250,
        2,
        1.2,
        'medium',
        'good',
    ),
    _whisper(
        'small-fp16',
        'Whisper Small · FP16',
        'onnx-community/whisper-small_timestamped',
        'fp16',
        'FP16',
        485,
        2,
        1.5,
        'medium',
        'good',
    ),
    _whisper(
        'small-q4',
        'Whisper Small · Q4',
        'onnx-community/whisper-small_timestamped',
        'q4',
        'Q4',
        300,
        2,
        1.2,
        'medium',
        'good',
    ),
    _whisper(
        'small-bnb4',
        'Whisper Small · BNB4',
        'onnx-community/whisper-small_timestamped',
        'bnb4',
        'BNB4',
        290,
        2,
        1.2,
        'medium',
        'good',
    ),
    _whisper(
        'medium-fp32',
        'Whisper Medium · FP32',
        'onnx-community/whisper-medium_timestamped',
        '',
        'FP32',
        3100,
        5,
        4.0,
        'slow',
        'high',
    ),
    _whisper(
        'medium-int8',
        'Whisper Medium · INT8',
        'onnx-community/whisper-medium_timestamped',
        'int8',
        'INT8',
        800,
        5,
        2.5,
        'slow',
        'high',
    ),
    _whisper(
        'medium-q4',
        'Whisper Medium · Q4',
        'onnx-community/whisper-medium_timestamped',
        'q4',
        'Q4',
        900,
        5,
        2.5,
        'slow',
        'high',
    ),
    _whisper(
        'large-v3-turbo-fp32',
        'Whisper Large v3 Turbo · FP32',
        'onnx-community/whisper-large-v3-turbo_timestamped',
        '',
        'FP32',
        3300,
        4,
        4.0,
        'fast',
        'high',
    ),
    _whisper(
        'large-v3-turbo-fp16',
        'Whisper Large v3 Turbo · FP16',
        'onnx-community/whisper-large-v3-turbo_timestamped',
        'fp16',
        'FP16',
        1650,
        4,
        3.0,
        'fast',
        'high',
    ),
    _whisper(
        'large-v3-turbo-int8',
        'Whisper Large v3 Turbo · INT8',
        'onnx-community/whisper-large-v3-turbo_timestamped',
        'int8',
        'INT8',
        820,
        4,
        2.0,
        'fast',
        'high',
    ),
    _whisper(
        'large-v3-turbo-q4',
        'Whisper Large v3 Turbo · Q4',
        'onnx-community/whisper-large-v3-turbo_timestamped',
        'q4',
        'Q4',
        1000,
        4,
        2.0,
        'fast',
        'high',
    ),
    _whisper(
        'large-v3-turbo-q4f16',
        'Whisper Large v3 Turbo · Q4F16',
        'onnx-community/whisper-large-v3-turbo_timestamped',
        'q4f16',
        'Q4F16',
        850,
        4,
        1.8,
        'fast',
        'high',
    ),
    _qwen(
        'qwen3-asr-0.6b-int8',
        'Qwen3-ASR 0.6B · INT8',
        'sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25',
        'int8',
        'INT8',
        940,
        2,
        2.0,
        'fast',
        'good',
        'url_tar',
        'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25.tar.bz2',
    ),
    _qwen(
        'qwen3-asr-0.6b-q8',
        'Qwen3-ASR 0.6B · Q8',
        'mccma/sherpa-onnx-qwen3-asr-0.6B-q8-2026-12-11',
        'q8',
        'Q8',
        925,
        2,
        2.0,
        'fast',
        'high',
    ),
    _qwen(
        'qwen3-asr-1.7b-int8',
        'Qwen3-ASR 1.7B · INT8',
        'chinayin/sherpa-onnx-qwen3-asr-1.7B-int8',
        'int8',
        'INT8',
        2395,
        4,
        4.0,
        'medium',
        'high',
    ),
    _qwen(
        'qwen3-asr-1.7b-q8',
        'Qwen3-ASR 1.7B · Q8',
        'mccma/sherpa-onnx-qwen3-asr-1.7B-q8-2026-12-10',
        'q8',
        'Q8',
        2300,
        4,
        4.0,
        'medium',
        'high',
    ),
    _qwen(
        'rumble-2-flash-int8',
        'Rumble-2-Flash 0.5B · INT8',
        'csukuangfj/sherpa-onnx-rumble-2-flash-int8-2026-12-04',
        'int8',
        'INT8',
        648,
        2,
        1.5,
        'very_fast',
        'good',
    ),
    _qwen(
        'rumble-2-flash-fp32',
        'Rumble-2-Flash 0.5B · FP32',
        'csukuangfj/sherpa-onnx-rumble-2-flash-2026-12-04',
        '',
        'FP32',
        2320,
        3,
        3.0,
        'fast',
        'high',
    ),
)

_RECOGNITION_MODEL_BY_KEY: dict[tuple[str, str], RecognitionModelSpec] = {
    (spec.provider, spec.name): spec for spec in RECOGNITION_MODELS
}


def providerLabel(provider: str) -> str:
    return PROVIDER_LABELS.get(provider, provider)


def recognitionModels(provider: str) -> tuple[RecognitionModelSpec, ...]:
    return tuple(spec for spec in RECOGNITION_MODELS if spec.provider == provider)


def getRecommendedModel(provider: str) -> str:
    hardware = getOnnxRuntimeHardware()
    if provider == 'whisper':
        if hardware.device == 'cuda' and hardware.vram_mb:
            if hardware.vram_mb >= 10240:
                return 'large-v3-turbo-fp16'
            if hardware.vram_mb >= 6144:
                return 'large-v3-turbo-q4'
            if hardware.vram_mb >= 3072:
                return 'small-int8'
            return 'base-int8'
        if hardware.ram_gb >= 15 and hardware.cores >= 8:
            return 'small-int8'
        if hardware.ram_gb >= 7:
            return 'base-int8'
        return 'tiny-int8'
    if hardware.device == 'cuda' and hardware.vram_mb:
        if hardware.ram_gb >= 8 and hardware.vram_mb >= 6144:
            return 'qwen3-asr-1.7b-q8'
        if hardware.vram_mb >= 2560:
            return 'qwen3-asr-0.6b-int8'
        return 'rumble-2-flash-int8'
    if hardware.ram_gb >= 8:
        return 'qwen3-asr-0.6b-int8'
    return 'rumble-2-flash-int8'


def _selectedModelName(provider: str) -> str:
    field = (
        'local_lyrics_qwen_model'
        if provider == 'qwen3_asr'
        else 'local_lyrics_whisper_model'
    )
    value = getattr(cfg, field, 'auto')
    return value if isinstance(value, str) else 'auto'


def currentProvider() -> Provider:
    provider = getattr(cfg, 'local_lyrics_provider', 'whisper')
    return provider if provider in PROVIDERS else 'whisper'


def getRecognitionModel(
    provider: str | None = None, name: str | None = None
) -> RecognitionModelSpec:
    provider = provider if provider in PROVIDERS else currentProvider()
    selected = name if name is not None else _selectedModelName(provider)
    if selected != 'auto':
        spec = _RECOGNITION_MODEL_BY_KEY.get((provider, selected))
        if spec is not None:
            return spec
    recommended = _RECOGNITION_MODEL_BY_KEY[(provider, getRecommendedModel(provider))]
    return recommended


def _modelDir(spec: RecognitionModelSpec) -> Path:
    return MODELS_DIR / spec.provider / spec.name


def _alignerDir() -> Path:
    return MODELS_DIR / 'qwen3_forced_aligner' / 'int8'


def _safeRelativePath(value: str) -> bool:
    path = Path(value)
    return (
        bool(value)
        and not path.is_absolute()
        and '..' not in path.parts
        and path.as_posix() == value
    )


def _verifyManifest(
    directory: Path,
    manifest_keys: Mapping[str, object],
) -> dict[str, int] | None:
    try:
        manifest = json.loads((directory / '.ready.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if any(manifest.get(key) != value for key, value in manifest_keys.items()):
        return None
    files = manifest.get('files')
    if not isinstance(files, dict) or not files:
        return None
    sizes: dict[str, int] = {}
    for name, size in files.items():
        if (
            not isinstance(name, str)
            or not isinstance(size, int)
            or size <= 0
            or not _safeRelativePath(name)
        ):
            return None
        path = directory / name
        try:
            if not path.is_file() or path.stat().st_size != size:
                return None
        except OSError:
            return None
        sizes[name] = size
    return sizes


def _whisperFilesValid(files: Mapping[str, int]) -> bool:
    names = {Path(name).name for name in files}
    return (
        'vocab.json' in names
        and 'added_tokens.json' in names
        and any(
            name.startswith('encoder_model') and name.endswith('.onnx')
            for name in names
        )
        and any(
            name.startswith('decoder_model_merged') and name.endswith('.onnx')
            for name in names
        )
    )


def _qwenFilesValid(files: Mapping[str, int]) -> bool:
    names = {Path(name).name for name in files}
    return (
        'conv_frontend.onnx' in names
        and any(name.startswith('encoder') and name.endswith('.onnx') for name in names)
        and any(name.startswith('decoder') and name.endswith('.onnx') for name in names)
        and 'tokenizer/vocab.json' in files
        and 'tokenizer/merges.txt' in files
    )


def isModelReady(provider: str, name: str) -> bool:
    spec = _RECOGNITION_MODEL_BY_KEY.get((provider, name))
    if spec is None or not isOnnxRuntimeReady():
        return False
    sizes = _verifyManifest(
        _modelDir(spec),
        {'provider': spec.provider, 'model': spec.name},
    )
    if sizes is None:
        return False
    if spec.provider == 'whisper':
        return _whisperFilesValid(sizes)
    return _qwenFilesValid(sizes)


def isQwenAlignerReady() -> bool:
    if not isOnnxRuntimeReady():
        return False
    sizes = _verifyManifest(_alignerDir(), {'model': 'qwen3-forced-aligner-0.6b'})
    if sizes is None:
        return False
    return all(name in sizes for name in QWEN_ALIGNER_REQUIRED)


def isEngineReady(provider: str, name: str) -> bool:
    if not isModelReady(provider, name):
        return False
    if provider == 'qwen3_asr':
        return isQwenAlignerReady()
    return True


def _hfTree(repository: str) -> list[dict[str, Any]]:
    with requests.get(
        f'https://huggingface.co/api/models/{repository}/tree/main',
        params={'recursive': 'true'},
        timeout=60,
    ) as response:
        response.raise_for_status()
        entries = response.json()
    if not isinstance(entries, list):
        raise ValueError(f'Invalid Hugging Face tree for {repository}')
    return [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get('path'), str)
        and entry.get('type') == 'file'
    ]


def _hfEntrySize(entry: Mapping[str, Any]) -> int:
    size = entry.get('size')
    if isinstance(size, int):
        return size
    lfs = entry.get('lfs')
    if isinstance(lfs, dict) and isinstance(lfs.get('size'), int):
        return int(lfs['size'])
    return 0


def _hfEntrySha(entry: Mapping[str, Any]) -> str | None:
    lfs = entry.get('lfs')
    if isinstance(lfs, dict) and isinstance(lfs.get('oid'), str):
        return str(lfs['oid'])
    return None


def _selectWhisperFiles(
    entries: list[dict[str, Any]], spec: RecognitionModelSpec
) -> list[dict[str, Any]]:
    suffix = f'_{spec.quantization}' if spec.quantization else ''
    encoder_name = f'encoder_model{suffix}.onnx'
    decoder_name = f'decoder_model_merged{suffix}.onnx'
    selected: list[dict[str, Any]] = []
    for entry in entries:
        path = entry['path']
        name = Path(path).name
        parent = Path(path).parent.as_posix()
        if '/' not in path and path in WHISPER_ROOT_FILES:
            selected.append(entry)
        elif parent == 'onnx' and name in (encoder_name, decoder_name):
            selected.append(entry)
            stem = name.split('.', 1)[0]
            for candidate in entries:
                candidate_path = candidate['path']
                candidate_parent = Path(candidate_path).parent.as_posix()
                candidate_name = Path(candidate_path).name
                if candidate_parent != parent:
                    continue
                if candidate_name in (
                    f'{stem}.onnx_data',
                    f'{stem}.onnx.data',
                    f'{name}_data',
                ):
                    selected.append(candidate)
        elif name in (f'{encoder_name}.data', f'{decoder_name}.data'):
            selected.append(entry)
    paths = {entry['path'] for entry in selected}
    required = [
        'config.json',
        'vocab.json',
        'added_tokens.json',
        f'onnx/{encoder_name}',
        f'onnx/{decoder_name}',
    ]
    if any(item not in paths for item in required):
        raise ValueError(
            f'Whisper repository {spec.repository} is missing required files'
        )
    return selected


def _selectQwenFiles(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for entry in entries:
        path = entry['path']
        name = Path(path).name
        if '/' not in path and (
            name.startswith(('conv_frontend', 'encoder', 'decoder'))
            and (name.endswith('.onnx') or '.onnx.' in name)
        ):
            selected.append(entry)
        elif path.startswith('tokenizer/') and not name.startswith('.'):
            selected.append(entry)
    names = {Path(entry['path']).name for entry in selected}
    paths = {entry['path'] for entry in selected}
    if not (
        'conv_frontend.onnx' in names
        and any(name.startswith('encoder') and name.endswith('.onnx') for name in names)
        and any(name.startswith('decoder') and name.endswith('.onnx') for name in names)
        and 'tokenizer/vocab.json' in paths
        and 'tokenizer/merges.txt' in paths
    ):
        raise ValueError('Qwen3-ASR repository is missing model or tokenizer files')
    return selected


def _downloadEntries(
    repository: str,
    entries: list[dict[str, Any]],
    directory: Path,
    progress: Callable[[str, float], None],
    base_fraction: float,
    span: float,
    download_message: str,
    file_message: str,
) -> dict[str, int]:
    total = sum(_hfEntrySize(entry) for entry in entries)
    downloaded = 0
    sizes: dict[str, int] = {}
    for entry in entries:
        filename = entry['path']
        destination = directory / filename
        size = _hfEntrySize(entry)
        sha256 = _hfEntrySha(entry)
        existing = (
            destination.is_file() and size > 0 and destination.stat().st_size == size
        )
        if not existing:

            def _progress(
                value: float, offset: float = downloaded, item_size: int = size
            ) -> None:
                if total:
                    fraction = (offset + value * item_size) / total
                    progress(file_message, base_fraction + fraction * span)
                else:
                    progress(file_message, base_fraction + value * span)

            progress(
                file_message,
                base_fraction + (downloaded / total if total else 0) * span,
            )
            downloadFile(
                f'https://huggingface.co/{repository}/resolve/main/{filename}',
                destination,
                _progress,
                sha256=sha256,
                size=size or None,
            )
        sizes[filename] = destination.stat().st_size
        downloaded += sizes[filename]
    return sizes


def _installHfModel(
    spec: RecognitionModelSpec,
    progress: Callable[[str, float], None],
    base_fraction: float,
    span: float,
    download_message: str,
    file_message: str,
) -> None:
    directory = _modelDir(spec)
    directory.mkdir(parents=True, exist_ok=True)
    entries = _hfTree(spec.repository)
    if spec.provider == 'whisper':
        selected = _selectWhisperFiles(entries, spec)
    else:
        selected = _selectQwenFiles(entries)
    progress(download_message, base_fraction)
    sizes = _downloadEntries(
        spec.repository,
        selected,
        directory,
        progress,
        base_fraction,
        span,
        download_message,
        file_message,
    )
    (directory / '.ready.json').write_text(
        json.dumps({
            'provider': spec.provider,
            'model': spec.name,
            'quantization': spec.quantization,
            'files': sizes,
        }),
        encoding='utf-8',
    )


def _installTarModel(
    spec: RecognitionModelSpec,
    progress: Callable[[str, float], None],
    base_fraction: float,
    span: float,
    download_message: str,
    file_message: str,
) -> None:
    directory = _modelDir(spec)
    directory.mkdir(parents=True, exist_ok=True)
    progress(download_message, base_fraction)
    with tempfile.TemporaryDirectory(prefix='.download-', dir=directory.parent) as work:
        archive = Path(work) / 'model.tar.bz2'

        def file_progress(value: float) -> None:
            progress(file_message, base_fraction + value * span * 0.7)

        downloadFile(
            spec.url,
            archive,
            file_progress,
        )
        extract_fraction = base_fraction + span * 0.7
        progress(file_message, extract_fraction)
        sizes: dict[str, int] = {}
        with tarfile.open(archive, mode='r:bz2') as tar:
            for member in tar:
                if not member.isfile():
                    continue
                parts = Path(member.name).parts
                if not parts:
                    continue
                relative = Path(*parts[1:]).as_posix() if len(parts) > 1 else parts[0]
                if '/' not in relative:
                    name = relative
                    if not (
                        name.startswith(('conv_frontend', 'encoder', 'decoder'))
                        and (name.endswith('.onnx') or '.onnx.' in name)
                    ):
                        continue
                elif not relative.startswith('tokenizer/'):
                    continue
                target = directory / relative
                if not _safeRelativePath(relative):
                    raise ValueError(f'Unsafe archive member: {member.name}')
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    continue
                with source, target.open('wb') as output:
                    shutil.copyfileobj(source, output)
                sizes[relative] = target.stat().st_size
        if not _qwenFilesValid(sizes):
            raise ValueError('Qwen3-ASR archive is missing model or tokenizer files')
        (directory / '.ready.json').write_text(
            json.dumps({
                'provider': spec.provider,
                'model': spec.name,
                'quantization': spec.quantization,
                'files': sizes,
            }),
            encoding='utf-8',
        )


def _installQwenAligner(
    progress: Callable[[str, float], None],
    base_fraction: float,
    span: float,
) -> None:
    if isQwenAlignerReady():
        return
    directory = _alignerDir()
    directory.mkdir(parents=True, exist_ok=True)
    entries = [
        entry
        for entry in _hfTree(QWEN_ALIGNER_REPO)
        if entry['path'] in QWEN_ALIGNER_FILES
    ]
    if len(entries) != len(QWEN_ALIGNER_FILES):
        raise ValueError('Qwen3-ForcedAligner repository is missing files')
    progress(PROGRESS_DOWNLOAD_ALIGNER, base_fraction)
    sizes = _downloadEntries(
        QWEN_ALIGNER_REPO,
        entries,
        directory,
        progress,
        base_fraction,
        span,
        PROGRESS_DOWNLOAD_ALIGNER,
        PROGRESS_DOWNLOAD_ALIGNER_FILE,
    )
    progress(PROGRESS_CHECK_ALIGNER, base_fraction + span * 0.95)
    if not all(name in sizes for name in QWEN_ALIGNER_REQUIRED):
        raise ValueError('Qwen3-ForcedAligner download is incomplete')
    (directory / '.ready.json').write_text(
        json.dumps({
            'model': 'qwen3-forced-aligner-0.6b',
            'files': sizes,
        }),
        encoding='utf-8',
    )


def installEngineModel(
    provider: str,
    model_name: str,
    progress: Callable[[str, float], None],
) -> None:
    spec = getRecognitionModel(provider, model_name)
    with installLock:
        if isEngineReady(spec.provider, spec.name):
            progress(PROGRESS_ENGINE_READY, 1.0)
            return
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        runtime_missing = not isOnnxRuntimeReady()
        needed = spec.size_mb
        if spec.provider == 'qwen3_asr':
            needed += 950
        needed += (
            4500 if runtime_missing and getOnnxRuntimeHardware().device == 'cuda' else 0
        )
        needed += (
            700 if runtime_missing and getOnnxRuntimeHardware().device == 'cpu' else 0
        )
        if shutil.disk_usage(MODELS_DIR).free < needed * 1024**2:
            raise OSError(
                f'Recognition engine needs at least {needed / 1024:.1f} GB free space'
            )
        if runtime_missing:
            installOnnxRuntime(
                lambda message, fraction: progress(message, fraction * 0.35)
            )
        if not isModelReady(spec.provider, spec.name):
            if spec.source == 'url_tar':
                _installTarModel(
                    spec,
                    progress,
                    0.35,
                    0.45,
                    PROGRESS_DOWNLOAD_MODEL,
                    PROGRESS_DOWNLOAD_MODEL_FILE,
                )
            else:
                _installHfModel(
                    spec,
                    progress,
                    0.35,
                    0.45,
                    PROGRESS_DOWNLOAD_MODEL,
                    PROGRESS_DOWNLOAD_MODEL_FILE,
                )
            progress(PROGRESS_CHECK_MODEL, 0.82)
            if not isModelReady(spec.provider, spec.name):
                raise ValueError('Recognition model validation failed')
        else:
            progress(PROGRESS_CHECK_MODEL, 0.82)
        if spec.provider == 'qwen3_asr' and not isQwenAlignerReady():
            _installQwenAligner(progress, 0.85, 0.12)
        progress(PROGRESS_ENGINE_READY, 1.0)


def _runWorker(
    worker_name: str,
    arguments: list[str],
    cancelled: Callable[[], bool] | None = None,
    on_result: Callable[[dict[str, Any]], None] | None = None,
) -> str | None:
    environment = os.environ.copy()
    environment.update({
        'HF_HUB_OFFLINE': '1',
        'TRANSFORMERS_OFFLINE': '1',
        'HF_HUB_DISABLE_TELEMETRY': '1',
        'DO_NOT_TRACK': '1',
        'PYTHONIOENCODING': 'utf-8',
    })
    worker = Path(__file__).with_name(worker_name)
    with subprocess.Popen(
        [sys.executable, '-I', str(worker), *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
    ) as process:
        if process.stdout is None:
            raise RuntimeError('Recognition worker output is unavailable')
        process_stdout = process.stdout
        process_stderr = process.stderr
        lines: queue.Queue[bytes | str | None] = queue.Queue()
        stderr_chunks = bytearray()

        def _readOutput() -> None:
            try:
                for line in process_stdout:
                    lines.put(line)
            finally:
                lines.put(None)

        def _readErrors() -> None:
            if process_stderr is None:
                return
            try:
                while True:
                    chunk = process_stderr.read(65536)
                    if not chunk:
                        break
                    stderr_chunks.extend(chunk)
            except (OSError, ValueError):
                pass

        reader = threading.Thread(target=_readOutput, daemon=True)
        stderr_reader = threading.Thread(target=_readErrors, daemon=True)
        reader.start()
        stderr_reader.start()
        output: list[str] = []

        def _stopWorker() -> None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

        while True:
            if cancelled is not None and cancelled():
                _stopWorker()
                reader.join(timeout=1)
                stderr_reader.join(timeout=1)
                return None
            try:
                raw_line = lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if raw_line is None:
                break
            line = (
                raw_line.decode('utf-8', errors='replace')
                if isinstance(raw_line, bytes)
                else raw_line
            )
            output.append(line)
            if on_result is not None:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and isinstance(
                    record.get('segments'), list
                ):
                    try:
                        on_result(record)
                    except Exception:
                        _stopWorker()
                        reader.join(timeout=1)
                        stderr_reader.join(timeout=1)
                        raise
        process.wait()
        reader.join()
        stderr_reader.join()
        worker_output = ''.join(output)
        error_output = cleanOutput(decodeOutput(bytes(stderr_chunks)))
        if process.returncode:
            marker = error_output.rfind('Traceback (most recent call last):')
            if marker != -1:
                error_output = error_output[marker:]
            detail = (error_output or worker_output)[-6000:].strip()
            raise RuntimeError(detail or 'Recognition worker failed')
        return worker_output


def _splitRecognitionLines(lines: list[LyricLine]) -> list[LyricLine]:
    result: list[LyricLine] = []
    for line in lines:
        words = line.words
        if not words:
            result.append(line)
            continue
        widths = [
            sum(
                0
                if unicodedata.combining(char)
                else 2
                if unicodedata.east_asian_width(char) in ('W', 'F')
                else 1
                for char in word.text
            )
            for word in words
        ]
        start = 0
        while start < len(words):
            end = start + 1
            width = widths[start]
            last_end = words[start].end
            preferred = end
            for index in range(start + 1, len(words)):
                previous = words[index - 1].text.rstrip().rstrip('"\'”’」』)）')
                gap = words[index].start - last_end
                if gap >= 650 or previous.endswith((
                    '.',
                    '!',
                    '?',
                    '。',
                    '！',
                    '？',
                    ';',
                    '；',
                )):
                    break
                if (
                    width + widths[index] > 56
                    or max(last_end, words[index].end) - words[start].start > 6500
                ):
                    if preferred > start + 1:
                        end = preferred
                    break
                if width >= 20 and (
                    gap >= 150 or previous.endswith((',', '，', ':', '：'))
                ):
                    preferred = index
                width += widths[index]
                last_end = max(last_end, words[index].end)
                end = index + 1
            group = [
                LyricWord(
                    word.text.lstrip() if index == start else word.text,
                    word.start,
                    word.end,
                )
                for index, word in enumerate(words[start:end], start)
            ]
            result.append(
                LyricLine(
                    min(word.start for word in group),
                    max(word.end for word in group),
                    ''.join(word.text for word in group),
                    group,
                )
            )
            start = end
    return result


def _previewWords(text: str, start: float, end: float) -> list[LyricWord]:
    characters = list(text)
    if not characters:
        return []
    start_ms = max(0, round(start * 1000))
    end_ms = max(start_ms, round(end * 1000))
    duration = end_ms - start_ms
    words: list[LyricWord] = []
    for index, char in enumerate(characters):
        word_start = start_ms + duration * index // len(characters)
        word_end = start_ms + duration * (index + 1) // len(characters)
        words.append(LyricWord(char, word_start, word_end))
    return words


def recognitionResultToLyrics(result: dict[str, Any]) -> dict[str, str]:
    lines: list[LyricLine] = []
    for segment in result.get('segments', []):
        if not isinstance(segment, Mapping):
            continue
        words: list[LyricWord] = []
        for word in segment.get('words', []):
            try:
                start, end = float(word['start']), float(word['end'])
                if not math.isfinite(start) or not math.isfinite(end) or end < start:
                    continue
                text = str(word['word']).replace('\n', ' ')
                text = text if words else text.lstrip()
                start_ms, end_ms = (
                    max(0, round(start * 1000)),
                    max(0, round(end * 1000)),
                )
                if not text:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            words.append(LyricWord(text, start_ms, end_ms))
        if words:
            lines.append(
                LyricLine(
                    min(word.start for word in words),
                    max(word.end for word in words),
                    ''.join(word.text for word in words),
                    words,
                )
            )
            continue
        if segment.get('unaligned'):
            text = str(segment.get('text', '')).replace('\n', ' ').strip()
            try:
                start, end = float(segment['start']), float(segment['end'])
            except (KeyError, TypeError, ValueError):
                continue
            if (
                not text
                or not math.isfinite(start)
                or not math.isfinite(end)
                or end < start
            ):
                continue
            preview = _previewWords(text, start, end)
            if preview:
                lines.append(
                    LyricLine(
                        preview[0].start,
                        preview[-1].end,
                        ''.join(word.text for word in preview),
                        preview,
                    )
                )
    lines = _splitRecognitionLines(lines)
    return {
        'lyric': toLrc(lines),
        'yrc_lyric': toYrc(lines),
        'translated_lyric': '',
        'ytlrc_lyric': '',
    }


def _lyricCachePath(song: SongStorable, provider: str, model_name: str) -> Path:
    key = hashlib.sha256(str(song.id).encode('utf-8')).hexdigest()
    return RECOGNITION_DATA_DIR / 'lyrics' / provider / model_name / f'{key}.json'


def _readLyricCache(
    song: SongStorable,
    provider: str,
    model_name: str,
    complete_only: bool = False,
) -> dict[str, str] | None:
    try:
        data = json.loads(
            _lyricCachePath(song, provider, model_name).read_text(encoding='utf-8')
        )
        if (
            data['pipeline'] != RECOGNITION_PIPELINE_VERSION
            or (complete_only and data.get('complete') is not True)
            or data['provider'] != provider
            or data['model'] != model_name
            or data['song_id'] != str(song.id)
            or (
                song.content_cache_hash
                and data['audio_hash'] != song.content_cache_hash
            )
            or not all(
                isinstance(data['lyrics'][key], str)
                for key in ('lyric', 'yrc_lyric', 'translated_lyric', 'ytlrc_lyric')
            )
        ):
            return None
        lyrics = data['lyrics']
        lines = _splitRecognitionLines(parseYrc(lyrics['yrc_lyric']))
        return {**lyrics, 'lyric': toLrc(lines), 'yrc_lyric': toYrc(lines)}
    except (OSError, ValueError, KeyError, TypeError):
        return None


@lru_cache(maxsize=64)
def _recognitionCacheYrc(
    path: str,
    mtime_ns: int,
    size: int,
    song_id: str,
) -> str:
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if (
            data['pipeline'] != RECOGNITION_PIPELINE_VERSION
            or data['song_id'] != song_id
            or not isinstance(data['lyrics']['yrc_lyric'], str)
        ):
            return ''
        lines = _splitRecognitionLines(parseYrc(data['lyrics']['yrc_lyric']))
        return toYrc(lines)
    except (OSError, ValueError, KeyError, TypeError):
        return ''


def matchesRecognitionLyrics(song: SongStorable, lyrics: Mapping[str, str]) -> bool:
    yrc = (lyrics.get('yrc_lyric') or '').strip()
    if not yrc:
        return False
    key = hashlib.sha256(str(song.id).encode('utf-8')).hexdigest()
    root = RECOGNITION_DATA_DIR / 'lyrics'
    if not root.is_dir():
        return False
    for path in root.glob(f'*/*/{key}.json'):
        try:
            stat = path.stat()
        except OSError:
            continue
        if (
            _recognitionCacheYrc(
                str(path),
                stat.st_mtime_ns,
                stat.st_size,
                str(song.id),
            ).strip()
            == yrc
        ):
            return True
    return False


def hasRecognitionLyrics(
    song: SongStorable,
    provider: str | None = None,
    model_name: str | None = None,
) -> bool:
    spec = getRecognitionModel(provider, model_name)
    return (
        _readLyricCache(song, spec.provider, spec.name, complete_only=True) is not None
    )


def readRecognitionLyrics(
    song: SongStorable,
    provider: str | None = None,
    model_name: str | None = None,
) -> dict[str, str]:
    spec = getRecognitionModel(provider, model_name)
    return _readLyricCache(song, spec.provider, spec.name) or {
        'lyric': '',
        'yrc_lyric': '',
        'translated_lyric': '',
        'ytlrc_lyric': '',
    }


def writeRecognitionLyrics(
    song: SongStorable,
    provider: str,
    model_name: str,
    result: dict[str, Any],
    complete: bool = True,
) -> dict[str, str]:
    lyrics = recognitionResultToLyrics(result)
    path = _lyricCachePath(song, provider, model_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(
        json.dumps(
            {
                'pipeline': RECOGNITION_PIPELINE_VERSION,
                'complete': complete,
                'provider': provider,
                'model': model_name,
                'song_id': str(song.id),
                'audio_hash': song.content_cache_hash,
                'lyrics': lyrics,
            },
            ensure_ascii=False,
        ),
        encoding='utf-8',
    )
    os.replace(temporary, path)
    return lyrics


def transcribeLyrics(
    song: SongStorable,
    provider: str,
    model_name: str,
    cancelled: Callable[[], bool],
    on_update: Callable[[dict[str, str]], None] | None = None,
) -> dict[str, str] | None:
    spec = getRecognitionModel(provider, model_name)
    if cancelled():
        return None
    cached = _readLyricCache(song, spec.provider, spec.name, complete_only=True)
    if cached is not None:
        return cached
    if not isEngineReady(spec.provider, spec.name):
        raise RuntimeError(
            f'Install the {providerLabel(spec.provider)} lyric recognition engine first'
        )
    source = song.getMusicPath()
    directory = RECOGNITION_DATA_DIR / 'lyrics' / spec.provider / spec.name
    directory.mkdir(parents=True, exist_ok=True)
    hardware = getOnnxRuntimeHardware()
    last_emit = 0.0
    last_lyrics: dict[str, str] | None = None

    def _onResult(result: dict[str, Any]) -> None:
        nonlocal last_emit, last_lyrics
        if cancelled():
            return
        now = time.monotonic()
        if (
            spec.provider == 'qwen3_asr'
            and now - last_emit < 0.15
            and not result.get('final')
        ):
            return
        last_emit = now
        last_lyrics = writeRecognitionLyrics(
            song, spec.provider, spec.name, result, complete=False
        )
        if on_update is not None:
            on_update(last_lyrics)

    with tempfile.TemporaryDirectory(prefix='.recognition-', dir=directory) as work:
        result_path = Path(work) / 'result.json'
        if spec.provider == 'whisper':
            arguments = [
                str(runtimePath()),
                str(_modelDir(spec)),
                spec.quantization,
                hardware.device,
                source,
                str(result_path),
            ]
            worker_name = 'whisper_worker.py'
        else:
            arguments = [
                str(runtimePath()),
                str(_modelDir(spec)),
                str(_alignerDir()),
                hardware.device,
                source,
                str(result_path),
            ]
            worker_name = 'qwen_worker.py'
        output = _runWorker(worker_name, arguments, cancelled, _onResult)
        if output is None or cancelled():
            return None
        result = json.loads(result_path.read_text(encoding='utf-8'))
        lyrics = writeRecognitionLyrics(
            song, spec.provider, spec.name, result, complete=True
        )
        if on_update is not None and lyrics != last_lyrics:
            on_update(lyrics)
        return lyrics
