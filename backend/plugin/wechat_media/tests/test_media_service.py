import asyncio
import base64
import json
import time

from io import BytesIO
from types import TracebackType
from typing import Any, Self

import httpx
import pytest

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import UploadFile

from backend.common.exception.errors import AuthorizationError, RequestError
from backend.core.conf import settings
from backend.plugin.wechat_media.service.media_service import WechatMediaService

TEST_SECRET_KEY = 'PxeCKsYCVMEItOMnluEkOFdG0/IDbOD4Vgws4hwWNBQ='


def _encrypt_payload(
    appid: str,
    appsecret: str,
    iat: int | None = None,
    key: str = TEST_SECRET_KEY,
) -> str:
    plaintext = json.dumps({
        'appid': appid,
        'appsecret': appsecret,
        'iat': int(time.time()) if iat is None else iat,
    }).encode('utf-8')
    nonce = b'0' * 12
    ciphertext = AESGCM(base64.b64decode(key)).encrypt(nonce, plaintext, None)
    return base64.b64encode(nonce + ciphertext).decode('utf-8')


class _FakeAsyncClient:
    """复用的异步 HTTP 客户端桩对象"""

    def __init__(self, handler: Any) -> None:
        self._handler = handler

    async def __aenter__(self) -> Self:
        await asyncio.sleep(0)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        await asyncio.sleep(0)
        return self._handler(method, url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        await asyncio.sleep(0)
        return self._handler('POST', url, **kwargs)


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> WechatMediaService:
    monkeypatch.setattr(settings, 'WECHAT_MEDIA_SECRET_KEY', TEST_SECRET_KEY, raising=False)
    return WechatMediaService()


def test_validate_image_accepts_jpg_and_png() -> None:
    WechatMediaService._validate_image(UploadFile(file=BytesIO(b'image'), filename='article.png'))
    WechatMediaService._validate_image(UploadFile(file=BytesIO(b'image'), filename='article.jpg'))


def test_validate_image_rejects_unsupported_extension() -> None:
    with pytest.raises(RequestError):
        WechatMediaService._validate_image(UploadFile(file=BytesIO(b'image'), filename='article.webp'))


def test_decrypt_credentials_roundtrip(service: WechatMediaService) -> None:
    payload = _encrypt_payload('wx123', 'secret456')
    assert service.decrypt_credentials(payload) == {'appid': 'wx123', 'appsecret': 'secret456'}


def test_decrypt_credentials_rejects_wrong_key(service: WechatMediaService) -> None:
    wrong_key = 'A' * 43 + '='
    payload = _encrypt_payload('wx123', 'secret456', key=wrong_key)
    with pytest.raises(AuthorizationError):
        service.decrypt_credentials(payload)


def test_decrypt_credentials_rejects_expired(service: WechatMediaService) -> None:
    payload = _encrypt_payload('wx123', 'secret456', iat=int(time.time()) - 3600)
    with pytest.raises(AuthorizationError):
        service.decrypt_credentials(payload)


def test_validate_proxy_target_allows_whitelisted_paths() -> None:
    assert WechatMediaService.validate_proxy_target('post', '/cgi-bin/draft/add') == (
        'POST',
        '/cgi-bin/draft/add',
    )
    assert WechatMediaService.validate_proxy_target('get', '/cgi-bin/get_current_selfmenu_info') == (
        'GET',
        '/cgi-bin/get_current_selfmenu_info',
    )


@pytest.mark.parametrize(
    ('method', 'path'),
    [
        ('DELETE', '/cgi-bin/draft/add'),
        ('GET', '/cgi-bin/user/get'),
        ('POST', '/cgi-bin/draft/add?extra=1'),
        ('POST', '/cgi-bin/../token'),
        ('POST', 'https://evil.example.com/cgi-bin/draft/add'),
    ],
)
def test_validate_proxy_target_rejects_unsafe_inputs(method: str, path: str) -> None:
    with pytest.raises(RequestError):
        WechatMediaService.validate_proxy_target(method, path)


def test_upload_permanent_material_rejects_invalid_type(service: WechatMediaService) -> None:
    upload = UploadFile(file=BytesIO(b'image'), filename='cover.png')
    with pytest.raises(RequestError):
        asyncio.run(service.upload_permanent_material(upload, 'wx123', 'secret456', media_type='video'))


def test_proxy_request_retries_on_expired_token(
    service: WechatMediaService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tokens = iter(['expired-tok', 'fresh-tok'])
    seen_tokens: list[str] = []
    seen_bodies: list[bytes] = []

    async def fake_get_token(appid: str, appsecret: str, *, force_refresh: bool = False) -> str:
        await asyncio.sleep(0)
        return next(tokens)

    def handle_request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        seen_tokens.append(kwargs['params']['access_token'])
        if 'content' in kwargs:
            seen_bodies.append(kwargs['content'])
        req = httpx.Request(method, url)
        if len(seen_tokens) == 1:
            return httpx.Response(200, json={'errcode': 40001, 'errmsg': 'invalid credential'}, request=req)
        return httpx.Response(200, json={'errcode': 0, 'media_id': 'draft_123'}, request=req)

    monkeypatch.setattr(service, 'get_access_token', fake_get_token)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: _FakeAsyncClient(handle_request))

    res = asyncio.run(
        service.proxy_request(
            'wx123',
            'secret456',
            method='POST',
            path='/cgi-bin/draft/add',
            params={'access_token': 'spoof', 'lang': 'zh_CN'},
            body={'articles': [{'title': '中文测试'}]},
        )
    )
    assert res == {'errcode': 0, 'media_id': 'draft_123'}
    assert seen_tokens == ['expired-tok', 'fresh-tok']
    assert b'\xe4\xb8\xad\xe6\x96\x87\xe6\xb5\x8b\xe8\xaf\x95' in seen_bodies[0]


def test_upload_permanent_material_returns_media_id(
    service: WechatMediaService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_get_token(appid: str, appsecret: str, *, force_refresh: bool = False) -> str:
        await asyncio.sleep(0)
        return 'tok-1'

    def handle_post(method: str, url: str, **kwargs: Any) -> httpx.Response:
        req = httpx.Request(method, url)
        assert kwargs['params'] == {'type': 'image', 'access_token': 'tok-1'}
        return httpx.Response(200, json={'media_id': 'mat_123', 'url': 'https://mmbiz.qpic.cn/1'}, request=req)

    monkeypatch.setattr(service, 'get_access_token', fake_get_token)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: _FakeAsyncClient(handle_post))

    upload = UploadFile(file=BytesIO(b'fake-png-bytes'), filename='cover.png')
    res = asyncio.run(service.upload_permanent_material(upload, 'wx123', 'secret456', media_type='image'))
    assert res == {'media_id': 'mat_123', 'url': 'https://mmbiz.qpic.cn/1'}
