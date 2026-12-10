import asyncio
import base64
import binascii
import json
import time

from pathlib import Path
from typing import Any

import httpx

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import UploadFile

from backend.common.exception import errors
from backend.core.conf import settings

WECHAT_API_BASE = 'https://api.weixin.qq.com'
WECHAT_TOKEN_URL = f'{WECHAT_API_BASE}/cgi-bin/token'
WECHAT_UPLOAD_IMAGE_PATH = '/cgi-bin/media/uploadimg'
WECHAT_ADD_MATERIAL_PATH = '/cgi-bin/material/add_material'
SUPPORTED_IMAGE_EXTENSIONS = {'jpg', 'jpeg', 'png'}
SUPPORTED_MATERIAL_TYPES = {'image', 'thumb'}
TOKEN_RETRY_ERRCODES = {40001, 40014, 42001}
PAYLOAD_MAX_AGE_SECONDS = 600

# 仅放行公众号内容发布、素材管理及自定义菜单接口，防止固定出口 IP 被滥用
ALLOWED_PROXY_PATHS = {
    '/cgi-bin/draft/add',
    '/cgi-bin/draft/get',
    '/cgi-bin/draft/update',
    '/cgi-bin/draft/delete',
    '/cgi-bin/draft/batchget',
    '/cgi-bin/draft/count',
    '/cgi-bin/freepublish/submit',
    '/cgi-bin/freepublish/get',
    '/cgi-bin/freepublish/delete',
    '/cgi-bin/freepublish/batchget',
    '/cgi-bin/freepublish/getarticle',
    '/cgi-bin/menu/get',
    '/cgi-bin/menu/create',
    '/cgi-bin/menu/delete',
    '/cgi-bin/get_current_selfmenu_info',
    '/cgi-bin/material/batchget_material',
    '/cgi-bin/material/del_material',
    '/cgi-bin/material/get_materialcount',
}


def _required_setting(name: str) -> str:
    value = str(getattr(settings, name, '')).strip()
    if not value:
        raise errors.ServerError(msg=f'微信公众号素材中转未配置 {name}')
    return value


class WechatMediaService:
    """微信公众号固定出口 IP 中转服务"""

    def __init__(self) -> None:
        self._token_cache: dict[str, tuple[str, float]] = {}
        self._token_lock = asyncio.Lock()

    @staticmethod
    def _wechat_error(data: dict, action: str) -> errors.GatewayError:
        code = data.get('errcode', '')
        message = data.get('errmsg', '微信接口返回未知错误')
        return errors.GatewayError(msg=f'{action}失败：{code} {message}')

    def _load_secret_key(self) -> bytes:
        raw = _required_setting('WECHAT_MEDIA_SECRET_KEY')
        try:
            key = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise errors.ServerError(msg='微信公众号素材中转密钥格式无效，应为 base64 字符串') from exc
        if len(key) != 32:
            raise errors.ServerError(msg='微信公众号素材中转密钥长度无效，应为 32 字节')
        return key

    def decrypt_credentials(self, payload: str) -> dict[str, str]:
        try:
            raw = base64.b64decode(payload, validate=True)
            if len(raw) <= 12 + 16:
                raise ValueError('payload 长度不足')
            nonce, ciphertext = raw[:12], raw[12:]
            plaintext = AESGCM(self._load_secret_key()).decrypt(nonce, ciphertext, None)
            data = json.loads(plaintext.decode('utf-8'))
        except Exception as exc:
            raise errors.AuthorizationError(msg='素材中转凭证解密失败') from exc

        appid = str(data.get('appid') or '').strip()
        appsecret = str(data.get('appsecret') or '').strip()
        if not appid or not appsecret:
            raise errors.AuthorizationError(msg='素材中转凭证缺少 appid 或 appsecret')
        issued_at = data.get('iat')
        if isinstance(issued_at, (int, float)) and abs(time.time() - float(issued_at)) > PAYLOAD_MAX_AGE_SECONDS:
            raise errors.AuthorizationError(msg='素材中转凭证已过期，请重试')
        return {'appid': appid, 'appsecret': appsecret}

    async def get_access_token(self, appid: str, appsecret: str, *, force_refresh: bool = False) -> str:
        if not force_refresh:
            cached = self._token_cache.get(appid)
            if cached and time.monotonic() < cached[1]:
                return cached[0]

        async with self._token_lock:
            if not force_refresh:
                cached = self._token_cache.get(appid)
                if cached and time.monotonic() < cached[1]:
                    return cached[0]

            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    response = await client.get(
                        WECHAT_TOKEN_URL,
                        params={
                            'grant_type': 'client_credential',
                            'appid': appid,
                            'secret': appsecret,
                        },
                    )
                    response.raise_for_status()
                    data = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise errors.GatewayError(msg=f'连接微信 token 接口失败：{exc!s}') from exc

            token = data.get('access_token')
            if not token:
                raise self._wechat_error(data, '获取微信 access_token')

            expires_in = max(int(data.get('expires_in', 7200)), 300)
            self._token_cache[appid] = (str(token), time.monotonic() + expires_in - 120)
            return self._token_cache[appid][0]

    @staticmethod
    def _validate_image(file: UploadFile) -> None:
        filename = file.filename or ''
        extension = Path(filename).suffix.lower().lstrip('.')
        if extension not in SUPPORTED_IMAGE_EXTENSIONS:
            raise errors.RequestError(msg='微信公众号文章图片仅支持 JPG 和 PNG 格式')

        max_size = int(getattr(settings, 'WECHAT_MEDIA_IMAGE_SIZE_MAX', 10 * 1024 * 1024))
        if file.size is not None and file.size > max_size:
            raise errors.RequestError(msg=f'图片不能超过 {max_size // 1024 // 1024} MB')

    @staticmethod
    def validate_proxy_target(method: str, path: str) -> tuple[str, str]:
        """校验中转目标的 HTTP 方法与微信接口白名单路径"""
        clean_method = method.strip().upper()
        if clean_method not in {'GET', 'POST'}:
            raise errors.RequestError(msg='仅支持 GET 或 POST 请求')

        clean_path = path.strip()
        if not clean_path.startswith('/') or '?' in clean_path or '..' in clean_path or '://' in clean_path:
            raise errors.RequestError(msg='微信接口路径格式无效')
        if clean_path not in ALLOWED_PROXY_PATHS:
            raise errors.RequestError(msg=f'不支持中转该微信接口：{clean_path}')
        return clean_method, clean_path

    async def _post_image_file(
        self,
        path: str,
        file: UploadFile,
        appid: str,
        appsecret: str,
        action: str,
        extra_params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """复用图片校验与 token 自动刷新逻辑，上传图片到指定微信接口"""
        self._validate_image(file)
        file_bytes = await file.read()
        if not file_bytes:
            raise errors.RequestError(msg='上传的图片内容为空')

        max_size = int(getattr(settings, 'WECHAT_MEDIA_IMAGE_SIZE_MAX', 10 * 1024 * 1024))
        if len(file_bytes) > max_size:
            raise errors.RequestError(msg=f'图片不能超过 {max_size // 1024 // 1024} MB')

        for attempt in range(2):
            access_token = await self.get_access_token(appid, appsecret, force_refresh=attempt > 0)
            query = dict(extra_params or {})
            query['access_token'] = access_token
            try:
                async with httpx.AsyncClient(timeout=60) as client:
                    response = await client.post(
                        f'{WECHAT_API_BASE}{path}',
                        params=query,
                        files={
                            'media': (
                                file.filename or 'image.jpg',
                                file_bytes,
                                file.content_type or 'application/octet-stream',
                            )
                        },
                    )
                    response.raise_for_status()
                    data = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise errors.GatewayError(msg=f'连接微信{action}接口失败：{exc!s}') from exc

            if data.get('errcode') in TOKEN_RETRY_ERRCODES and attempt == 0:
                continue
            return data

        return {}

    async def upload_article_image(self, file: UploadFile, appid: str, appsecret: str) -> str:
        """上传图文消息正文图片（不占用永久素材数）"""
        data = await self._post_image_file(WECHAT_UPLOAD_IMAGE_PATH, file, appid, appsecret, '图片上传')
        url = data.get('url')
        if not url:
            raise self._wechat_error(data, '上传微信公众号文章图片')
        return str(url)

    async def upload_permanent_material(
        self,
        file: UploadFile,
        appid: str,
        appsecret: str,
        media_type: str = 'image',
    ) -> dict[str, str]:
        """上传永久图片/缩略图素材，返回 media_id（用于文章封面）和 url"""
        clean_type = media_type.strip().lower()
        if clean_type not in SUPPORTED_MATERIAL_TYPES:
            raise errors.RequestError(msg='仅支持 image 或 thumb 类型的永久素材')

        data = await self._post_image_file(
            WECHAT_ADD_MATERIAL_PATH,
            file,
            appid,
            appsecret,
            '永久素材上传',
            extra_params={'type': clean_type},
        )
        media_id = data.get('media_id')
        if not media_id:
            raise self._wechat_error(data, '上传微信公众号永久素材')
        return {
            'media_id': str(media_id),
            'url': str(data.get('url') or ''),
        }

    async def proxy_request(
        self,
        appid: str,
        appsecret: str,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | list[Any] | None = None,
    ) -> dict[str, Any]:
        """受控白名单透传微信官方 JSON API，保留微信返回的 errcode 以便调用方精准处理"""
        clean_method, clean_path = self.validate_proxy_target(method, path)
        for attempt in range(2):
            access_token = await self.get_access_token(appid, appsecret, force_refresh=attempt > 0)
            query = {k: v for k, v in (params or {}).items() if k != 'access_token'}
            query['access_token'] = access_token
            request_kwargs: dict[str, Any] = {'params': query}
            if clean_method == 'POST' and body is not None:
                # 显式按 utf-8 编码 json，避免 ensure_ascii=True 把中文转成 \uXXXX 影响微信展示
                request_kwargs['content'] = json.dumps(body, ensure_ascii=False).encode('utf-8')
                request_kwargs['headers'] = {'Content-Type': 'application/json; charset=utf-8'}

            try:
                async with httpx.AsyncClient(timeout=30) as client:
                    response = await client.request(
                        clean_method,
                        f'{WECHAT_API_BASE}{clean_path}',
                        **request_kwargs,
                    )
                    response.raise_for_status()
                    data = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise errors.GatewayError(msg=f'连接微信接口 {clean_path} 失败：{exc!s}') from exc

            if isinstance(data, dict) and data.get('errcode') in TOKEN_RETRY_ERRCODES and attempt == 0:
                continue
            return data if isinstance(data, dict) else {'result': data}

        return {}


media_service = WechatMediaService()
