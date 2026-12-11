#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from backend.app.mydrive.model.space import MyDriveSpace
from backend.app.mydrive.schema.account import UpdateMyDriveAccountParam
from backend.app.mydrive.service.account_service import MyDriveAccountService
from backend.app.mydrive.service.drives.baidu.client import BaiduRequest, BaiduRequestError
from backend.app.mydrive.service.drives.quark.client import QuarkRequest, QuarkRequestError
from backend.app.mydrive.service.drives.thunder.client import ThunderRequest
from backend.app.mydrive.service.filesystem.exceptions import AccountAuthExpiredError
from backend.app.mydrive.service.filesystem.models import SpaceType
from backend.app.mydrive.service.sync.executor import MyDriveSyncExecutor
from backend.app.mydrive.service.sync.policy import get_effective_sync_account_ids
from backend.app.task.tasks.mydrive import tasks as mydrive_tasks


class _DummyDB:
    pass


def test_quark_50051_and_baidu_minus6_and_thunder_invalid_grant_map_to_auth_expired() -> None:
    """夸克 50051、百度 -6 与迅雷 invalid_grant 应统一映射为 AccountAuthExpiredError。"""
    def quark_handler(request: httpx.Request) -> httpx.Response:
        if 'expired' in str(request.url):
            return httpx.Response(200, json={'code': 50051, 'message': 'token [st invalid,code:50051]'})
        return httpx.Response(200, json={'code': 40000, 'message': 'Bad Parameter'})

    quark_client = httpx.AsyncClient(transport=httpx.MockTransport(quark_handler))
    quark_req = QuarkRequest('cookie=v', client=quark_client)
    with pytest.raises(AccountAuthExpiredError, match='50051'):
        asyncio.run(quark_req._request('GET', 'https://drive-pc.quark.cn', '/expired', params={}))
    with pytest.raises(QuarkRequestError, match='Bad Parameter'):
        asyncio.run(quark_req._request('GET', 'https://drive-pc.quark.cn', '/other', params={}))
    asyncio.run(quark_client.aclose())

    def baidu_handler(request: httpx.Request) -> httpx.Response:
        if 'expired' in str(request.url):
            return httpx.Response(200, json={'errno': -6, 'errmsg': 'user not login'})
        return httpx.Response(200, json={'errno': 2, 'errmsg': 'param error'})

    baidu_client = httpx.AsyncClient(transport=httpx.MockTransport(baidu_handler))
    baidu_req = BaiduRequest('BDUSS=1', client=baidu_client)
    with pytest.raises(AccountAuthExpiredError, match='-6'):
        asyncio.run(baidu_req._request('GET', 'https://pan.baidu.com/expired', params={}))
    with pytest.raises(BaiduRequestError, match='param error'):
        asyncio.run(baidu_req._request('GET', 'https://pan.baidu.com/other', params={}))
    asyncio.run(baidu_client.aclose())

    def thunder_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={'error': 'invalid_grant', 'error_description': 'refresh token expired'})

    thunder_client = httpx.AsyncClient(transport=httpx.MockTransport(thunder_handler))
    thunder_req = ThunderRequest({'refresh_token': 'rt-1'}, client=thunder_client)
    with pytest.raises(AccountAuthExpiredError, match='refresh token expired'):
        asyncio.run(thunder_req._ensure_token())
    asyncio.run(thunder_client.aclose())


def test_sync_active_profiles_marks_expired_only_for_auth_errors_and_notifies(monkeypatch) -> None:
    """体检任务仅对授权失效标 expired 并发一次汇总通知，普通波动不误标。"""
    accounts = [
        SimpleNamespace(id=10, owner_id=1, provider='quark', display_name='西葫芦', credential={'cookie': 'c1'}),
        SimpleNamespace(id=8, owner_id=1, provider='baidu', display_name='测试', credential={'cookie': 'c2'}),
        SimpleNamespace(id=9, owner_id=1, provider='baidu', display_name='两个单位', credential={'cookie': 'c3'}),
    ]
    updated_calls: list[tuple[int, dict]] = []

    async def fake_list_active(db):
        return accounts

    async def fake_update_model(db, account_id, data):
        updated_calls.append((account_id, data))
        return 1

    async def fake_fetch_raw(provider, credential):
        if credential['cookie'] == 'c1':
            raise AccountAuthExpiredError('token [st invalid,code:50051]')
        if credential['cookie'] == 'c2':
            raise RuntimeError('temporary network timeout')
        return SimpleNamespace(
            external_account_id='uk-9', username='u9', avatar_url=None, quota=100, used=10, vip_level='vip', credential={}
        )

    async def fake_save_profile(db, account, profile):
        return account

    monkeypatch.setattr('backend.app.mydrive.service.account_service.mydrive_account_dao.list_active_accounts', fake_list_active)
    monkeypatch.setattr('backend.app.mydrive.service.account_service.mydrive_account_dao.update_model', fake_update_model)
    monkeypatch.setattr(MyDriveAccountService, '_fetch_profile_raw', staticmethod(fake_fetch_raw))
    monkeypatch.setattr(MyDriveAccountService, '_save_profile', staticmethod(fake_save_profile))

    result = asyncio.run(MyDriveAccountService.sync_active_profiles(_DummyDB()))

    assert result['checked_accounts'] == 3
    assert result['refreshed_accounts'] == 1
    assert result['expired_accounts_count'] == 1
    assert updated_calls == [(10, {'status': 'expired'})]
    assert result['expired_accounts'] == [
        {'account_id': 10, 'display_name': '西葫芦', 'provider': 'quark', 'reason': 'token [st invalid,code:50051]'}
    ]

    # 验证 Celery 包装任务发送合并告警通知
    sent: list[dict] = []

    @asynccontextmanager
    async def fake_begin():
        yield _DummyDB()

    async def fake_send(**kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(mydrive_tasks.async_db_session, 'begin', fake_begin)
    monkeypatch.setattr(MyDriveAccountService, 'sync_active_profiles', staticmethod(lambda db: asyncio.sleep(0, result=result)))
    monkeypatch.setattr('backend.plugin.notify.service.notify_service.notify_service.send', fake_send)

    task_res = asyncio.run(mydrive_tasks.sync_mydrive_active_account_profiles())
    assert 'expired_accounts' not in task_res
    assert len(sent) == 1
    assert '网盘账户授权失效（1个）' in sent[0]['title']
    assert '西葫芦（ID:10，quark）' in sent[0]['content']


def test_update_account_credential_validates_and_restores_active_status(monkeypatch) -> None:
    """更新账户凭证时应先校验有效性并自动将状态恢复为 active。"""
    account = SimpleNamespace(id=10, owner_id=1, provider='quark', status='expired')
    captured_updates: list[dict] = []

    monkeypatch.setattr(
        'backend.app.mydrive.service.account_service.mydrive_account_dao.get',
        lambda db, pk, owner_id: asyncio.sleep(0, result=account),
    )

    async def fake_update_model(db, pk, values):
        captured_updates.append(values)
        return 1

    monkeypatch.setattr('backend.app.mydrive.service.account_service.mydrive_account_dao.update_model', fake_update_model)
    monkeypatch.setattr(
        MyDriveAccountService,
        '_fetch_profile',
        staticmethod(lambda provider, cred: asyncio.sleep(
            0,
            result=SimpleNamespace(username='西葫芦', avatar_url='a', quota=200, used=20, vip_level='super_vip'),
        )),
    )

    asyncio.run(
        MyDriveAccountService.update(
            _DummyDB(),
            pk=10,
            owner_id=1,
            obj=UpdateMyDriveAccountParam(credential={'cookie': 'new-cookie'}),
        )
    )
    assert len(captured_updates) == 1
    assert captured_updates[0]['status'] == 'active'
    assert captured_updates[0]['credential'] == {'cookie': 'new-cookie'}
    assert captured_updates[0]['vip_level'] == 'super_vip'


def test_effective_sync_account_ids_ignores_unrelated_share_owner() -> None:
    """跨账户分享同步时仅依赖目标空间账户，不受来源挂靠账户失效影响。"""
    share_src = MyDriveSpace(
        owner_id=1, provider='quark', space_type=SpaceType.SHARE_LINK.value, name='src', source_key='s1', account_id=11
    )
    personal_src = MyDriveSpace(
        owner_id=1, provider='quark', space_type=SpaceType.PERSONAL.value, name='psrc', source_key='p7', account_id=7
    )
    target = MyDriveSpace(
        owner_id=1, provider='quark', space_type=SpaceType.PERSONAL.value, name='dst', source_key='p10', account_id=10
    )

    assert get_effective_sync_account_ids(share_src, target) == [10]
    assert get_effective_sync_account_ids(personal_src, target) == [7, 10]


def test_executor_and_cron_circuit_breaker_skips_expired_account_and_dedups_notify(monkeypatch) -> None:
    """账号失效首次触发原子标 expired 并发告警，后续与并发任务全部抑制通知且跳过派发。"""
    executor = MyDriveSyncExecutor()
    task = SimpleNamespace(id=100, config_id=70, deleted=0, status='pending', cancel_requested=False)
    config = SimpleNamespace(
        id=70, owner_id=1, name='27考研专业课夸克', deleted=0, is_enabled=True,
        source_space_id=79, target_space_id=80, rule_set_id=None, sync_method='full',
        source_path='/', target_path='/',
    )
    src_space = MyDriveSpace(
        owner_id=1, provider='quark', space_type=SpaceType.SHARE_LINK.value, name='src', source_key='s1', account_id=10
    )
    dst_space = MyDriveSpace(
        owner_id=1, provider='quark', space_type=SpaceType.PERSONAL.value, name='dst', source_key='p10', account_id=10
    )
    expired_account = SimpleNamespace(id=10, display_name='西葫芦', status='expired')
    active_account = SimpleNamespace(id=10, display_name='西葫芦', status='active')

    monkeypatch.setattr('backend.app.mydrive.service.sync.executor.mydrive_sync_task_dao.select_model', lambda db, tid: asyncio.sleep(0, result=task))
    monkeypatch.setattr('backend.app.mydrive.service.sync.executor.mydrive_sync_config_dao.select_model', lambda db, cid: asyncio.sleep(0, result=config))
    monkeypatch.setattr(
        'backend.app.mydrive.service.sync.executor.mydrive_space_dao.get',
        lambda db, sid, oid: asyncio.sleep(0, result=src_space if sid == 79 else dst_space),
    )
    finished_logs: list[tuple] = []
    monkeypatch.setattr(executor, '_finish_task', lambda db, tid, st, err: asyncio.sleep(0, result=finished_logs.append((tid, st, err))))

    # 场景 1：账号已为 expired -> 直接跳过并抑制外部通知
    monkeypatch.setattr(
        'backend.app.mydrive.service.sync.executor.mydrive_account_dao.get',
        lambda db, aid, oid: asyncio.sleep(0, result=expired_account),
    )
    res_skip = asyncio.run(executor.execute(_DummyDB(), 100))
    assert res_skip['success'] is False
    assert res_skip['suppress_notify'] is True
    assert '已跳过同步' in res_skip['error']

    # 场景 2：账号原为 active，执行中首次遇 50051 -> 原子标记并仅首例发通知
    monkeypatch.setattr(
        'backend.app.mydrive.service.sync.executor.mydrive_account_dao.get',
        lambda db, aid, oid: asyncio.sleep(0, result=active_account),
    )
    monkeypatch.setattr('backend.app.mydrive.service.sync.executor.mydrive_sync_task_dao.update_model', lambda *args: asyncio.sleep(0))

    @asynccontextmanager
    async def fake_lock(keys):
        yield SimpleNamespace(lease_lost=False)

    monkeypatch.setattr('backend.app.mydrive.service.sync.executor.acquire_sync_account_lock', fake_lock)

    async def raise_auth_expired(db, s, t):
        raise AccountAuthExpiredError('token [st invalid,code:50051]')

    monkeypatch.setattr(executor, '_create_source_space', raise_auth_expired)
    monkeypatch.setattr('backend.app.mydrive.service.sync.executor.create_file_space', lambda db, sp: asyncio.sleep(0, result=SimpleNamespace(aclose=lambda: asyncio.sleep(0))))
    monkeypatch.setattr('backend.app.mydrive.service.sync.executor.mydrive_space_service.invalidate_space_cache', lambda pk: asyncio.sleep(0))

    mark_results = iter([True, False])
    monkeypatch.setattr(
        'backend.app.mydrive.service.sync.executor.mydrive_account_dao.mark_expired_if_active',
        lambda db, aid: asyncio.sleep(0, result=next(mark_results)),
    )

    res_first = asyncio.run(executor.execute(_DummyDB(), 100))
    res_concurrent = asyncio.run(executor.execute(_DummyDB(), 100))
    assert res_first['suppress_notify'] is False
    assert '西葫芦（ID:10）' in res_first['error']
    assert res_concurrent['suppress_notify'] is True

    # 场景 3：Celery execute_mydrive_sync_task 对 suppress_notify=True 不抛异常不刷屏
    @asynccontextmanager
    async def fake_begin_for_task():
        yield _DummyDB()

    monkeypatch.setattr(mydrive_tasks.async_db_session, 'begin', fake_begin_for_task)
    monkeypatch.setattr(mydrive_tasks.mydrive_sync_executor, 'execute', lambda db, tid: asyncio.sleep(0, result=res_skip))
    suppressed = asyncio.run(mydrive_tasks.execute_mydrive_sync_task(100))
    assert suppressed['suppress_notify'] is True

    # 场景 4：Cron 派发器直接跳过失效账户配置，不创建任务
    @asynccontextmanager
    async def fake_session():
        yield _DummyDB()

    cron_cfg = SimpleNamespace(
        id=70, owner_id=1, cron='0 1 * * *', last_synced_at=None, end_time=None, source_space_id=79, target_space_id=80
    )
    created_tasks: list[int] = []
    monkeypatch.setattr(mydrive_tasks, 'async_db_session', lambda: fake_session())
    monkeypatch.setattr(mydrive_tasks.mydrive_sync_config_dao, 'list_enabled_cron_configs', lambda db: asyncio.sleep(0, result=[cron_cfg]))
    monkeypatch.setattr(mydrive_tasks, '_should_execute_now', lambda *args: True)
    monkeypatch.setattr(mydrive_tasks.mydrive_space_dao, 'get', lambda db, sid, oid: asyncio.sleep(0, result=src_space if sid == 79 else dst_space))
    monkeypatch.setattr(mydrive_tasks.mydrive_account_dao, 'get', lambda db, aid, oid: asyncio.sleep(0, result=expired_account))
    monkeypatch.setattr(mydrive_tasks.mydrive_sync_service, 'create_task', lambda *args, **kwargs: asyncio.sleep(0, result=created_tasks.append(1)))

    cron_res = asyncio.run(mydrive_tasks.check_and_execute_mydrive_cron_tasks())
    assert cron_res['checked'] == 1
    assert cron_res['skipped'] == 1
    assert cron_res['dispatched'] == 0
    assert created_tasks == []
