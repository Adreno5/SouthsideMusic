from __future__ import annotations

import json

from typing import Any

from .. import API_HOST, Session, getCurrentSession
from ..utils.crypto import _eapi_decrypt, _eapi_encrypt
from .exception import LoginRequiredException


LOGIN_REQUIRED = LoginRequiredException('login required')


def eapi(
    path: str,
    data: dict,
    session: Session | None = None,
    method: str = 'POST',
    *,
    timeout: float | None = None,
) -> Any:
    """eapi request (windows desktop client APIs)."""
    session = session or getCurrentSession()
    payload = {
        **data,
        'header': json.dumps({
            **session.eapi_config,
            'requestId': '0',
        }),
    }
    digest = _eapi_encrypt(path, json.dumps(payload))
    rsp = session.request(
        method,
        'https://%s/eapi/%s' % (API_HOST, path[5:]),
        headers={'User-Agent': session.UA_EAPI, 'Referer': ''},
        cookies={**session.eapi_config},
        data={**digest},
        timeout=timeout,
    )
    content = rsp.content
    try:
        decrypted = bytes(_eapi_decrypt(content)).decode()
        return json.loads(decrypted.strip('\x10'))
    except Exception:
        try:
            return json.loads(content.decode())
        except Exception:
            pass
        return content


from . import (  # noqa: E402
    cloudsearch as cloudsearch,
    login as login,
    playmode as playmode,
    playlist as playlist,
    radio as radio,
    recommend as recommend,
    track as track,
    user as user,
)
