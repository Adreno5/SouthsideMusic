from __future__ import annotations

import base64
import dataclasses
from datetime import datetime
from typing import Any

from core import models

_MODEL_TYPES: dict[str, type] = {
    name: value
    for name, value in vars(models).items()
    if isinstance(value, type) and dataclasses.is_dataclass(value)
}
_MODEL_TYPES['SongStorable'] = models.SongStorable


def toWire(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, models.SongStorable):
        return {'__type__': 'SongStorable', 'value': toWire(value.toObject())}
    if isinstance(value, datetime):
        return {'__type__': 'datetime', 'value': value.isoformat()}
    if isinstance(value, bytes):
        return {
            '__type__': 'bytes',
            'value': base64.b64encode(value).decode('ascii'),
        }
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        name = type(value).__name__
        if name not in _MODEL_TYPES:
            raise TypeError(f'unsupported dataclass: {name}')
        return {
            '__type__': name,
            'value': {
                field.name: toWire(getattr(value, field.name))
                for field in dataclasses.fields(value)
            },
        }
    if isinstance(value, list | tuple):
        return [toWire(item) for item in value]
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f'unsupported dict key: {key!r}')
            result[key] = toWire(item)
        return result
    raise TypeError(f'unsupported value: {type(value).__name__}')


def fromWire(value: Any) -> Any:
    if isinstance(value, list):
        return [fromWire(item) for item in value]
    if not isinstance(value, dict):
        return value
    marker = value.get('__type__')
    if marker is None:
        return {key: fromWire(item) for key, item in value.items()}
    payload = value.get('value')
    if marker == 'datetime':
        return datetime.fromisoformat(str(payload))
    if marker == 'bytes':
        return base64.b64decode(str(payload))
    if marker == 'SongStorable':
        if not isinstance(payload, dict):
            raise ValueError('invalid SongStorable payload')
        return models.SongStorable.fromObject(fromWire(payload))
    model = _MODEL_TYPES.get(marker)
    if model is None or not isinstance(payload, dict):
        raise ValueError(f'unknown wire type: {marker!r}')
    return model(**{key: fromWire(item) for key, item in payload.items()})
