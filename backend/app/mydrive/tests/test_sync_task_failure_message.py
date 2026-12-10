#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import asyncio

from backend.app.task.tasks.base import TaskBase
from backend.app.task.tasks.mydrive.tasks import (
    MyDriveSyncTaskExecutionError,
    _build_sync_failure_message,
    _build_sync_failure_notification,
)
from backend.core.conf import settings


def test_sync_failure_message_includes_config_name() -> None:
    """同步失败信息应包含同步配置名称。"""
    message = _build_sync_failure_message({
        'task_id': 3669,
        'config_name': '27张薇公专',
        'error': '无法解析百度分享上下文',
    })

    assert message == 'MyDrive 同步任务 3669（27张薇公专）执行失败: 无法解析百度分享上下文'


def test_sync_failure_message_without_config_name() -> None:
    """缺少配置名称时同步失败信息应保持原有格式。"""
    message = _build_sync_failure_message({'task_id': 1, 'config_name': None, 'error': '同步配置不存在或已停用'})

    assert message == 'MyDrive 同步任务 1 执行失败: 同步配置不存在或已停用'


def test_sync_failure_message_falls_back_to_unknown_error() -> None:
    """缺少错误信息时应回退为未知错误。"""
    message = _build_sync_failure_message({'task_id': 2, 'config_name': ' '})

    assert message == 'MyDrive 同步任务 2 执行失败: 未知错误'


def test_sync_failure_notification_concise_format() -> None:
    """外部通知应仅包含配置名称与失败原因，省略任务 ID 等冗余内容。"""
    title, content = _build_sync_failure_notification({
        'task_id': 10351,
        'config_name': '27考研公共课数学/29.2027文登',
        'error': '源目录为空，已跳过覆盖同步以保护目标数据',
    })

    assert title == f'[{settings.MACHINE_ID}] 网盘同步失败：27考研公共课数学/29.2027文登'
    assert content == '名称：27考研公共课数学/29.2027文登\n原因：源目录为空，已跳过覆盖同步以保护目标数据'
    assert '10351' not in title and '10351' not in content


def test_sync_failure_notification_without_config_name() -> None:
    """缺少配置名称时外部通知标题与内容应简洁回退。"""
    title, content = _build_sync_failure_notification({'task_id': 9, 'config_name': '', 'error': ''})

    assert title == f'[{settings.MACHINE_ID}] 网盘同步失败'
    assert content == '原因：未知错误'


def test_task_base_send_failure_notify_prefers_custom_fields(monkeypatch) -> None:
    """TaskBase 发送失败通知时应优先采用异常上的精简标题与内容。"""
    sent_payloads: list[dict] = []

    async def fake_send(**kwargs):
        sent_payloads.append(kwargs)

    from backend.plugin.notify.service.notify_service import notify_service

    monkeypatch.setattr(notify_service, 'send', fake_send)

    custom_exc = MyDriveSyncTaskExecutionError(
        'internal log',
        notify_title='[cloud] 网盘同步失败：测试配置',
        notify_content='名称：测试配置\n原因：Token 失效',
    )
    asyncio.run(TaskBase._send_failure_notify('mydrive:execute_sync_task', 'celery-uuid-1', custom_exc))

    default_exc = RuntimeError('boom')
    asyncio.run(TaskBase._send_failure_notify('other:task', 'celery-uuid-2', default_exc))

    assert sent_payloads[0]['title'] == '[cloud] 网盘同步失败：测试配置'
    assert sent_payloads[0]['content'] == '名称：测试配置\n原因：Token 失效'
    assert sent_payloads[1]['title'] == f'[{settings.MACHINE_ID}] 定时任务执行失败: other:task'
    assert sent_payloads[1]['content'] == '任务ID: celery-uuid-2\n异常: boom'
