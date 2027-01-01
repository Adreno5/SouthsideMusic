from __future__ import annotations

import re

_ANSI_PATTERN = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


def decodeOutput(data: bytes) -> str:
    if not data:
        return ''
    if b'\x00' not in data:
        return data.decode('utf-8', errors='replace')
    parts: list[str] = []
    index = 0
    length = len(data)
    while index < length:
        if index + 1 < length and data[index + 1] == 0 and data[index] != 0:
            end = data.find(b'\n\x00', index)
            if end == -1:
                end = length
            else:
                end += 2
            chunk = data[index:end]
            if len(chunk) % 2:
                chunk = chunk[:-1]
            parts.append(chunk.decode('utf-16-le', errors='replace'))
            index = end
        else:
            end = data.find(b'\n', index)
            if end == -1:
                end = length
            else:
                end += 1
            chunk = data[index:end]
            parts.append(chunk.decode('utf-8', errors='replace'))
            index = end
    return ''.join(parts)


def cleanOutput(text: str) -> str:
    return _ANSI_PATTERN.sub('', text).replace('\x00', '')
