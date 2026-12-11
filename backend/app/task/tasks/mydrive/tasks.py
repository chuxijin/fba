#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from datetime import datetime
from typing import Any

from croniter import croniter

from backend.app.mydrive.crud.crud_account import mydrive_account_dao
from backend.app.mydrive.crud.crud_space import mydrive_space_dao
from backend.app.mydrive.crud.crud_sync import mydrive_sync_config_dao
from backend.app.mydrive.model.account import MyDriveAccount
from backend.app.mydrive.model.space import MyDriveSpace
from backend.app.mydrive.service.sync.executor import mydrive_sync_executor
from backend.app.mydrive.service.sync.policy import get_effective_sync_account_ids
from backend.app.mydrive.service.sync_service import mydrive_sync_service
from backend.app.task.celery import celery_app
from backend.core.conf import settings
from backend.database.db import async_db_session
from backend.utils.timezone import timezone

MYDRIVE_CRON_WINDOW_MINUTES = 5


class MyDriveSyncTaskExecutionError(Exception):
    """MyDrive 同步任务执行失败。"""

    def __init__(
        self,
        message: str,
        *,
        notify_title: str | None = None,
        notify_content: str | None = None,
    ) -> None:
        super().__init__(message)
        self.notify_title = notify_title
        self.notify_content = notify_content


@celery_app.task(name='mydrive:execute_sync_task')
async def execute_mydrive_sync_task(task_id: int) -> dict[str, Any]:
    """
    执行 MyDrive 同步任务。

    :param task_id: 同步任务 ID
    :return:
    """
    async with async_db_session.begin() as db:
        result = await mydrive_sync_executor.execute(db, task_id)

    if not result.get('success') and not result.get('cancelled'):
        if result.get('suppress_notify'):
            return _compact_success_result(result)
        notify_title, notify_content = _build_sync_failure_notification(result)
        raise MyDriveSyncTaskExecutionError(
            _build_sync_failure_message(result),
            notify_title=notify_title,
            notify_content=notify_content,
        )

    return _compact_success_result(result)


@celery_app.task(name='mydrive:check_and_execute_cron_tasks')
async def check_and_execute_mydrive_cron_tasks() -> dict[str, Any]:
    """检查并派发 MyDrive 定时同步任务。"""
    result: dict[str, Any] = {'checked': 0, 'dispatched': 0, 'skipped': 0, 'failed': 0, 'details': []}
    current_time = timezone.now()

    async with async_db_session() as db:
        configs = await mydrive_sync_config_dao.list_enabled_cron_configs(db)
        result['checked'] = len(configs)
        space_cache: dict[tuple[int, int], MyDriveSpace | None] = {}
        account_cache: dict[tuple[int, int], MyDriveAccount | None] = {}
        for config in configs:
            try:
                if config.end_time is not None and current_time > config.end_time:
                    result['skipped'] += 1
                    result['details'].append({'config_id': config.id, 'status': 'skipped', 'reason': '配置已过期'})
                    continue
                if not _should_execute_now(config.cron or '', config.last_synced_at, current_time):
                    result['skipped'] += 1
                    result['details'].append({'config_id': config.id, 'status': 'skipped', 'reason': '未到执行时间'})
                    continue
                inactive_account = await _find_config_inactive_account(
                    db, config, space_cache=space_cache, account_cache=account_cache
                )
                if inactive_account is not None:
                    result['skipped'] += 1
                    result['details'].append({
                        'config_id': config.id,
                        'status': 'skipped',
                        'reason': f'网盘账户 {inactive_account.display_name}（ID:{inactive_account.id}）已失效',
                    })
                    continue
                task = await mydrive_sync_service.create_task(db, config_id=config.id, owner_id=config.owner_id)
                await db.commit()
                await db.refresh(task)
                execute_mydrive_sync_task.delay(task.id)
                result['dispatched'] += 1
                result['details'].append({'config_id': config.id, 'task_id': task.id, 'status': 'dispatched'})
            except Exception as exc:
                await db.rollback()
                result['failed'] += 1
                result['details'].append({'config_id': config.id, 'status': 'failed', 'reason': str(exc)})

    return _compact_success_result(result)


@celery_app.task(name='mydrive:process_resource_temp_policies')
async def process_mydrive_resource_temp_policies() -> dict[str, Any]:
    """处理 MyDrive 资源临时策略。"""
    async with async_db_session.begin() as db:
        from backend.app.mydrive.service.resource_service import mydrive_resource_service

        result = await mydrive_resource_service.process_temp_policy_resources(db)
        return _compact_success_result(result)


@celery_app.task(name='mydrive:process_expired_resource_policies')
async def process_mydrive_expired_resource_policies() -> dict[str, Any]:
    """处理 MyDrive 到期资源策略。"""
    async with async_db_session.begin() as db:
        from backend.app.mydrive.service.resource_service import mydrive_resource_service

        result = await mydrive_resource_service.process_expired_resource_policies(db)
        return _compact_success_result(result)


@celery_app.task(name='mydrive:refresh_scheduled_resource_shares')
async def refresh_mydrive_scheduled_resource_shares() -> dict[str, Any]:
    """刷新 MyDrive 定时更新资源的分享信息。"""
    async with async_db_session.begin() as db:
        from backend.app.mydrive.service.resource_service import mydrive_resource_service

        result = await mydrive_resource_service.refresh_scheduled_resource_shares(db)
        return _compact_success_result(result)


@celery_app.task(name='mydrive:cleanup_expired_local_shares')
async def cleanup_mydrive_expired_local_shares() -> dict[str, Any]:
    """清理 MyDrive 账户的本地过期分享。"""
    async with async_db_session.begin() as db:
        from backend.app.mydrive.service.share_cleanup_service import mydrive_share_cleanup_service

        result = await mydrive_share_cleanup_service.cleanup_expired_local_shares(db)
        return _compact_success_result(result)


@celery_app.task(name='mydrive:sync_active_account_profiles')
async def sync_mydrive_active_account_profiles() -> dict[str, object]:
    """同步 MyDrive 活跃账户资料并在发现授权失效时发送告警通知。"""
    async with async_db_session.begin() as db:
        from backend.app.mydrive.service.account_service import mydrive_account_service

        result = await mydrive_account_service.sync_active_profiles(db)

    expired_accounts = result.get('expired_accounts') or []
    if isinstance(expired_accounts, list) and expired_accounts:
        await _send_expired_accounts_notify(expired_accounts)
    return _compact_success_result({key: value for key, value in result.items() if key != 'expired_accounts'})


async def _find_config_inactive_account(
    db: Any,
    config: Any,
    *,
    space_cache: dict[tuple[int, int], MyDriveSpace | None],
    account_cache: dict[tuple[int, int], MyDriveAccount | None],
) -> MyDriveAccount | None:
    """检查定时同步配置实际使用的网盘账户是否已失效（带局部缓存避免重复查询）。"""
    source_key = (config.source_space_id, config.owner_id)
    if source_key not in space_cache:
        space_cache[source_key] = await mydrive_space_dao.get(db, config.source_space_id, config.owner_id)
    target_key = (config.target_space_id, config.owner_id)
    if target_key not in space_cache:
        space_cache[target_key] = await mydrive_space_dao.get(db, config.target_space_id, config.owner_id)

    source_space = space_cache[source_key]
    target_space = space_cache[target_key]
    if source_space is None or target_space is None:
        return None

    for account_id in get_effective_sync_account_ids(source_space, target_space):
        acc_key = (account_id, config.owner_id)
        if acc_key not in account_cache:
            account_cache[acc_key] = await mydrive_account_dao.get(db, account_id, config.owner_id)
        account = account_cache[acc_key]
        if account is not None and account.status != 'active':
            return account
    return None


async def _send_expired_accounts_notify(expired_accounts: list[dict[str, Any]]) -> None:
    """汇总发送网盘账户授权失效的告警通知。"""
    try:
        from backend.plugin.notify.service.notify_service import notify_service

        lines = [
            f'账户：{item.get("display_name")}（ID:{item.get("account_id")}，{item.get("provider")}）\n原因：{item.get("reason")}'
            for item in expired_accounts
        ]
        lines.append('关联定时同步任务已自动暂停，请及时更新 Cookie。')
        await notify_service.send(
            title=f'[{settings.MACHINE_ID}] 网盘账户授权失效（{len(expired_accounts)}个）',
            content='\n'.join(lines),
            options={'tags': '网盘账户|授权失效'},
            source='celery_task',
        )
    except Exception:
        pass


def _compact_success_result(result: dict[str, Any]) -> dict[str, Any]:
    """
    压缩 Celery 成功日志中的返回结果。

    :param result: 原始任务结果
    :return:
    """
    return {key: value for key, value in result.items() if key not in {'details', 'items', 'records'}}


def _build_sync_failure_message(result: dict[str, Any]) -> str:
    """
    构建 MyDrive 同步失败信息。

    :param result: 同步执行结果
    :return:
    """
    config_name = str(result.get('config_name') or '').strip()
    config_part = f'（{config_name}）' if config_name else ' '
    return f'MyDrive 同步任务 {result.get("task_id")}{config_part}执行失败: {result.get("error") or "未知错误"}'


def _build_sync_failure_notification(result: dict[str, Any]) -> tuple[str, str]:
    """
    构建精简的 MyDrive 同步失败外部通知标题与内容。

    :param result: 同步执行结果
    :return: (通知标题, 通知内容)
    """
    config_name = str(result.get('config_name') or '').strip()
    error = str(result.get('error') or '').strip() or '未知错误'
    if config_name:
        title = f'[{settings.MACHINE_ID}] 网盘同步失败：{config_name}'
        content = f'名称：{config_name}\n原因：{error}'
    else:
        title = f'[{settings.MACHINE_ID}] 网盘同步失败'
        content = f'原因：{error}'
    return title, content


def _should_execute_now(cron_expr: str, last_synced_at: datetime | None, current_time: datetime) -> bool:
    """
    判断当前检查窗口是否应执行。

    :param cron_expr: Cron 表达式
    :param last_synced_at: 最近同步时间
    :param current_time: 当前时间
    :return:
    """
    if not cron_expr.strip():
        return False
    cron = croniter(cron_expr, current_time)
    previous_time = cron.get_prev(datetime)
    diff_minutes = (current_time - previous_time).total_seconds() / 60
    if diff_minutes < 0 or diff_minutes > MYDRIVE_CRON_WINDOW_MINUTES:
        return False
    if last_synced_at is None:
        return True
    return last_synced_at < previous_time
