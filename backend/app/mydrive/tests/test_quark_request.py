#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import asyncio
import json

from unittest.mock import AsyncMock, call

import httpx
import pytest

from backend.app.mydrive.service.drives.quark.client import QuarkRequest, QuarkRequestError
from backend.app.mydrive.service.filesystem.exceptions import (
    AccountAuthExpiredError,
    ShareExpiredError,
    TransferBatchLimitError,
)


def test_quark_request_parses_cookie_when_creating_client() -> None:
    """夸克请求客户端应能在初始化时解析 Cookie。"""
    request = QuarkRequest('first=value; second=another')
    assert request._client.cookies.get('first') == 'value'
    assert request._client.cookies.get('second') == 'another'
    asyncio.run(request.aclose())


def test_quark_request_calls_personal_disk_endpoint_directly() -> None:
    """夸克请求层应直接调用个人盘接口。"""
    requests: list[httpx.Request] = []

    def handle_request(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={'code': 0, 'data': {'list': []}, 'metadata': {'_total': 0}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle_request))
    request = QuarkRequest('cookie=value', client=client)

    files = asyncio.run(request.list_files('0'))
    asyncio.run(client.aclose())

    assert files == []
    assert requests[0].url.path == '/1/clouddrive/file/sort'
    assert requests[0].url.params['pdir_fid'] == '0'


def test_quark_share_requests_include_sharepage_parameters() -> None:
    """夸克分享页请求应携带 CouldDrive 已验证参数。"""
    requests: list[httpx.Request] = []

    def handle_request(request: httpx.Request) -> httpx.Response:
        """返回夸克分享页替身响应。"""
        requests.append(request)
        if request.url.path.endswith('/token'):
            return httpx.Response(200, json={'code': 0, 'data': {'stoken': 'share-token'}})
        return httpx.Response(200, json={'code': 0, 'data': {'list': [], 'metadata': {'_total': 0}}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle_request))
    request = QuarkRequest('cookie=value', client=client)

    token = asyncio.run(request.get_share_token('share-1', 'abcd'))
    files = asyncio.run(request.list_share_files('share-1', token))
    asyncio.run(client.aclose())

    assert files == []
    assert requests[0].url.path == '/1/clouddrive/share/sharepage/token'
    assert requests[0].url.params['uc_param_str'] == ''
    assert requests[0].url.params['__dt'] == '653'
    assert requests[0].url.params['__t']
    assert requests[1].url.path == '/1/clouddrive/share/sharepage/detail'
    assert requests[1].url.params['force'] == '0'
    assert requests[1].url.params['_fetch_banner'] == '1'
    assert requests[1].url.params['_fetch_share'] == '1'
    assert requests[1].url.params['__dt'] == '887'
    assert requests[1].url.params['__t']


def test_quark_share_token_falls_back_to_pc_endpoint() -> None:
    """夸克 H 节点分享 token 失败时应尝试 PC 节点。"""
    requests: list[httpx.Request] = []

    def handle_request(request: httpx.Request) -> httpx.Response:
        """返回分享 token 节点替身响应。"""
        requests.append(request)
        if request.url.host == 'drive-h.quark.cn':
            return httpx.Response(404, json={})
        return httpx.Response(200, json={'code': 0, 'data': {'stoken': 'share-token'}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle_request))
    request = QuarkRequest('cookie=value', client=client)

    token = asyncio.run(request.get_share_token('https://pan.quark.cn/s/share-1'))
    asyncio.run(client.aclose())

    assert token == 'share-token'
    assert requests[0].url.host == 'drive-h.quark.cn'
    assert requests[1].url.host == 'drive-pc.quark.cn'
    assert requests[1].url.path == '/1/clouddrive/share/sharepage/token'


def test_quark_share_token_maps_expired_code_to_domain_error() -> None:
    """夸克过期分享应映射为 MyDrive 领域异常。"""
    def handle_request(request: httpx.Request) -> httpx.Response:
        """返回过期分享替身响应。"""
        return httpx.Response(200, json={'code': 41019, 'message': '分享地址已过期'})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle_request))
    request = QuarkRequest('cookie=value', client=client)

    try:
        asyncio.run(request.get_share_token('share-1'))
    except ShareExpiredError as exc:
        assert str(exc) == '分享地址已过期'
    else:
        raise AssertionError('预期抛出夸克分享过期异常')
    finally:
        asyncio.run(client.aclose())


def test_quark_transfer_task_maps_batch_limit_code_to_domain_error() -> None:
    """夸克转存数量限制应映射为 MyDrive 领域异常。"""
    def handle_request(request: httpx.Request) -> httpx.Response:
        """返回转存任务数量限制替身响应。"""
        if request.url.path.endswith('/share/sharepage/save'):
            return httpx.Response(200, json={'code': 0, 'data': {'task_id': 'task-1'}})
        return httpx.Response(200, json={'code': 41035, 'message': '单次转存文件个数超出用户等级限制'})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle_request))
    request = QuarkRequest('cookie=value', client=client)

    try:
        asyncio.run(request.save_share_files('share-1', 'token', '0', ['file-1'], ['token-1'], '0'))
    except TransferBatchLimitError as exc:
        assert str(exc) == '单次转存文件个数超出用户等级限制'
    else:
        raise AssertionError('预期抛出夸克转存数量限制异常')
    finally:
        asyncio.run(client.aclose())


def test_quark_transfer_task_waits_sixty_times_at_three_second_intervals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    夸克转存任务应按三秒间隔轮询六十次。

    :param monkeypatch: pytest monkeypatch
    :return:
    """
    client = httpx.AsyncClient()
    request = QuarkRequest('cookie=value', client=client)
    request_mock = AsyncMock(return_value={'data': {'status': 1}})
    sleep_mock = AsyncMock()
    monkeypatch.setattr(request, '_request', request_mock)
    monkeypatch.setattr(asyncio, 'sleep', sleep_mock)

    with pytest.raises(QuarkRequestError, match='夸克转存任务超时'):
        asyncio.run(request._wait_task('task-1'))

    assert request_mock.await_count == 60
    assert sleep_mock.await_args_list == [call(3)] * 60
    asyncio.run(client.aclose())


def test_quark_request_normalizes_share_url_to_share_id() -> None:
    """夸克分享链接应转换为 API 所需的分享 ID。"""
    assert QuarkRequest.normalize_share_id('https://pan.quark.cn/s/share-1#/list/share') == 'share-1'
    assert QuarkRequest.normalize_share_id('share-1') == 'share-1'


def test_quark_get_share_resolves_local_share_id_by_pwd_id() -> None:
    """夸克外链 pwd_id 应能定位到本地分享记录的 share_id。"""
    def handle_request(request: httpx.Request) -> httpx.Response:
        """返回本地分享记录替身响应。"""
        return httpx.Response(200, json={
            'code': 0,
            'data': {
                'list': [{
                    'share_id': 'local-share-id',
                    'pwd_id': 'external-pwd-id',
                    'share_url': 'https://pan.quark.cn/s/external-pwd-id',
                    'title': '测试分享',
                }],
                'metadata': {'_total': 1},
            },
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle_request))
    request = QuarkRequest('cookie=value', client=client)

    share = asyncio.run(request.get_share('external-pwd-id'))
    asyncio.run(client.aclose())

    assert share is not None
    assert share.share_id == 'local-share-id'


def test_quark_file_operations_chunk_fids_into_batches_of_fifty() -> None:
    """夸克批量删除、复制与转存请求应按 50 个上限分片提交。"""
    delete_batches: list[list[str]] = []
    copy_batches: list[list[str]] = []
    save_batches: list[tuple[list[str], list[str]]] = []

    def handle_request(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode('utf-8'))
        if request.url.path == '/1/clouddrive/file/delete':
            delete_batches.append(payload['filelist'])
            return httpx.Response(200, json={'code': 0, 'data': {}})
        if request.url.path == '/1/clouddrive/file/copy':
            copy_batches.append(payload['filelist'])
            return httpx.Response(200, json={'code': 0, 'data': {}})
        if request.url.path == '/1/clouddrive/share/sharepage/save':
            save_batches.append((payload['fid_list'], payload['fid_token_list']))
            return httpx.Response(200, json={'code': 0, 'data': {}})
        raise AssertionError(f'未预期的请求路径: {request.url.path}')

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle_request))
    request = QuarkRequest('cookie=value', client=client)

    ids_120 = [f'fid-{i}' for i in range(120)]
    ids_105 = [f'copy-{i}' for i in range(105)]
    ids_55 = [f'save-{i}' for i in range(55)]
    tokens_55 = [f'tok-{i}' for i in range(55)]

    asyncio.run(request.remove_files(ids_120))
    asyncio.run(request.copy_files(ids_105, 'target-dir'))
    asyncio.run(request.save_share_files('share-1', 'stoken', '0', ids_55, tokens_55, 'target-dir'))
    asyncio.run(client.aclose())

    assert [len(batch) for batch in delete_batches] == [50, 50, 20]
    assert [fid for batch in delete_batches for fid in batch] == ids_120

    assert [len(batch) for batch in copy_batches] == [50, 50, 5]
    assert [fid for batch in copy_batches for fid in batch] == ids_105

    assert [(len(fids), len(toks)) for fids, toks in save_batches] == [(50, 50), (5, 5)]
    assert [fid for fids, _ in save_batches for fid in fids] == ids_55
    assert [tok for _, toks in save_batches for tok in toks] == tokens_55


def test_quark_http_401_and_code_31004_map_to_auth_expired() -> None:
    """夸克 HTTP 401 或业务码 31004 应准确识别为 AccountAuthExpiredError。"""
    def handle_request(request: httpx.Request) -> httpx.Response:
        if 'status401' in str(request.url):
            return httpx.Response(401, json={'code': 31004, 'message': 'token [st invalid,code:50051]'})
        return httpx.Response(200, json={'code': 31004, 'message': 'token [st invalid]'})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle_request))
    request = QuarkRequest('cookie=value', client=client)

    with pytest.raises(AccountAuthExpiredError, match='31004|50051'):
        asyncio.run(request._request('GET', 'https://drive-pc.quark.cn', '/status401', params={}))
    with pytest.raises(AccountAuthExpiredError, match='token'):
        asyncio.run(request._request('GET', 'https://drive-pc.quark.cn', '/code31004', params={}))
    asyncio.run(client.aclose())


def test_quark_get_retries_on_transport_error_while_post_does_not(monkeypatch: pytest.MonkeyPatch) -> None:
    """只读 GET 遇传输层瞬断应自动重试，而写操作 POST 不应重试以免重复执行。"""
    get_calls = 0
    post_calls = 0

    def handle_request(request: httpx.Request) -> httpx.Response:
        nonlocal get_calls, post_calls
        if request.method == 'GET':
            get_calls += 1
            if get_calls < 3:
                raise httpx.ReadTimeout('', request=request)
            return httpx.Response(200, json={'code': 0, 'data': {'list': []}, 'metadata': {'_total': 0}})
        post_calls += 1
        raise httpx.ReadTimeout('write timeout', request=request)

    monkeypatch.setattr(asyncio, 'sleep', AsyncMock())
    client = httpx.AsyncClient(transport=httpx.MockTransport(handle_request))
    request = QuarkRequest('cookie=value', client=client)

    files = asyncio.run(request.list_files('0'))
    assert files == []
    assert get_calls == 3

    with pytest.raises(QuarkRequestError, match='POST /file/delete'):
        asyncio.run(request.remove_files(['fid-1']))
    assert post_calls == 1
    asyncio.run(client.aclose())
