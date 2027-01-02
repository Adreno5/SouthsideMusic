from __future__ import annotations

import sys
from time import monotonic
from urllib.parse import urlsplit

import requests
from PySide6.QtCore import QUrl
from PySide6.QtNetwork import QNetworkProxy, QNetworkProxyFactory, QNetworkProxyQuery

from core.config import cfg
from core.i18n import tr


def proxyAddress(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in ('http', 'socks5', 'socks5h')
        or not parsed.hostname
        or not parsed.port
        or parsed.username is not None
        or parsed.path not in ('', '/')
        or parsed.query
        or parsed.fragment
        or any(c.isspace() or c in '\\?#' for c in value)
    ):
        raise ValueError('setting_page.proxy_invalid')
    scheme = 'http' if parsed.scheme == 'http' else 'socks5h'
    return f'{scheme}://{parsed.netloc}'


def modelProxy(url: str) -> str:
    if cfg.model_download_proxy:
        return proxyAddress(cfg.model_download_proxy)
    proxies = requests.utils.get_environ_proxies(url)
    proxy = requests.utils.select_proxy(url, proxies)
    if proxy:
        return proxy
    if sys.platform == 'win32' and not requests.utils.should_bypass_proxies(
        url, no_proxy=None
    ):
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r'Software\Microsoft\Windows\CurrentVersion\Internet Settings',
            ) as key:
                pac = winreg.QueryValueEx(key, 'AutoConfigURL')[0]
        except OSError:
            return ''
        if pac:
            query = QNetworkProxyQuery(QUrl(url))
            for item in QNetworkProxyFactory.systemProxyForQuery(query):
                if item.type() == QNetworkProxy.ProxyType.NoProxy:
                    break
                if item.type() in (
                    QNetworkProxy.ProxyType.HttpProxy,
                    QNetworkProxy.ProxyType.Socks5Proxy,
                ):
                    scheme = (
                        'http'
                        if item.type() == QNetworkProxy.ProxyType.HttpProxy
                        else 'socks5h'
                    )
                    host = item.hostName()
                    if ':' in host:
                        host = f'[{host}]'
                    return proxyAddress(f'{scheme}://{host}:{item.port()}')
    return ''


def proxyLabel(proxy: str) -> str:
    if not proxy:
        return tr('setting_page.proxy_direct')
    parsed = urlsplit(proxy)
    return f'{parsed.scheme}://{parsed.hostname}:{parsed.port or 80}'


def modelProxies(url: str) -> dict[str, str]:
    proxy = modelProxy(url)
    return {'https': proxy, 'http': proxy} if proxy else {}


def checkModelNetwork() -> str:
    lines = []
    for url in (
        'https://pypi.org/pypi/pip/json',
        'https://files.pythonhosted.org/',
        'https://huggingface.co/api/models/Systran/faster-whisper-tiny',
    ):
        route = ''
        try:
            proxies = modelProxies(url)
            route = proxyLabel(proxies.get('https', ''))
            start = monotonic()
            with requests.get(
                url, proxies=proxies, stream=True, timeout=(6, 8)
            ) as response:
                elapsed = round((monotonic() - start) * 1000)
                result = f'HTTP {response.status_code} · {elapsed} ms'
                if response.ok:
                    result = '✓ ' + result
                else:
                    result = '× ' + result
        except (requests.RequestException, ValueError, OSError) as error:
            result = f'× {type(error).__name__}'
        lines.append(f'{urlsplit(url).hostname}  ·  {route}  ·  {result}')
    return '\n'.join(lines)
