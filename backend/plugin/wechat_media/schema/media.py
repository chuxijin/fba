from typing import Any, Literal

from pydantic import Field

from backend.common.schema import SchemaBase


class WechatProxyParam(SchemaBase):
    """微信公众号受控 API 中转请求参数"""

    payload: str = Field(description='加密的 AppID/AppSecret 凭证')
    method: Literal['GET', 'POST'] = Field(description='HTTP 请求方法（GET 或 POST）')
    path: str = Field(description='微信官方接口路径（如 /cgi-bin/draft/add）')
    params: dict[str, Any] | None = Field(default=None, description='可选 URL 查询参数')
    body: dict[str, Any] | list[Any] | None = Field(default=None, description='可选 JSON 请求体')
