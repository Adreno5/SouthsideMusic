from __future__ import annotations

import runpy
import sys
from pathlib import Path
from typing import Any


def configureSocks() -> None:
    from pip._vendor.requests import adapters

    original = adapters.SOCKSProxyManager

    def socksManager(*args: Any, **kwargs: Any) -> Any:
        kwargs.pop('proxy_ssl_context', None)
        return original(*args, **kwargs)

    adapters.SOCKSProxyManager = socksManager


if __name__ == '__main__':
    sys.path.insert(0, sys.argv.pop(1))
    sys.path.append(str(Path(__file__).resolve().parents[1]))
    configureSocks()
    runpy.run_module('pip', run_name='__main__')
