#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.mydrive.model.feishu import FeishuSheetConfig
from backend.app.mydrive.schema.feishu import CreateFeishuSheetConfigParam, UpdateFeishuSheetConfigParam
from backend.app.mydrive.service.feishu_export_service import MyDriveFeishuExportService
from backend.common.exception import errors


class _ScalarResult:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one_or_none(self) -> object:
        return self._value

    def scalars(self) -> '_ScalarResult':
        return self

    def first(self) -> object:
        return self._value


class _RowsResult:
    def __init__(self, rows: list[tuple[int, int | None, str]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[int, int | None, str]]:
        return self._rows


def test_collect_subtree_ids_isolates_sibling_trees() -> None:
    """按根分类收集子树时应递归包含后代且不串到兄弟树。"""
    rows = [
        (1401, None, '公考'),
        (109, 1401, '行测'),
        (341, 109, '资料分析'),
        (101, None, '考研'),
        (104, 101, '政治'),
        (1358, 104, '马原'),
    ]

    kaoyan_ids = MyDriveFeishuExportService._collect_subtree_ids(rows, 101)
    gongkao_ids = MyDriveFeishuExportService._collect_subtree_ids(rows, 1401)

    assert kaoyan_ids == {101, 104, 1358}
    assert gongkao_ids == {1401, 109, 341}
    assert MyDriveFeishuExportService._collect_subtree_ids(rows, 9999) == set()


@pytest.mark.asyncio
async def test_load_category_map_respects_root_category_id() -> None:
    """配置了 root_category_id 时仅返回子树分类，未配置时保持全量兼容。"""
    rows = [
        (1401, None, '公考'),
        (109, 1401, '行测'),
        (101, None, '考研'),
        (104, 101, '政治'),
    ]
    db = AsyncMock()
    db.execute.return_value = _RowsResult(rows)

    scoped_cfg = FeishuSheetConfig(
        name='考研',
        app_code='youanshang',
        sheet_url='https://my.feishu.cn/sheets/test',
        category_type='knowledge_point',
        root_category_id=101,
    )
    scoped_map = await MyDriveFeishuExportService._load_category_map(config=scoped_cfg, db=db)
    assert scoped_map == {101: '考研', 104: '政治'}

    full_cfg = FeishuSheetConfig(
        name='全量',
        app_code='youanshang',
        sheet_url='https://my.feishu.cn/sheets/test',
        category_type='knowledge_point',
        root_category_id=None,
    )
    full_map = await MyDriveFeishuExportService._load_category_map(config=full_cfg, db=db)
    assert full_map == {1401: '公考', 109: '行测', 101: '考研', 104: '政治'}


@pytest.mark.asyncio
async def test_validate_config_rejects_mismatched_or_missing_root_category() -> None:
    """root_category_id 不存在或归属其他 app_code/type 时应拒绝保存。"""
    param = CreateFeishuSheetConfigParam(
        name='考研',
        app_code='youanshang',
        sheet_url='https://my.feishu.cn/sheets/test',
        category_type='knowledge_point',
        root_category_id=101,
        sheet_map={'笔记': '笔记专栏'},
    )

    db_missing = AsyncMock()
    db_missing.execute.side_effect = [
        _ScalarResult(None),  # get_by_name -> None
        _ScalarResult(None),  # Category lookup -> None
    ]
    with pytest.raises(errors.NotFoundError, match='根分类不存在'):
        await MyDriveFeishuExportService._validate_config(db_missing, param, pk=None)

    db_mismatch = AsyncMock()
    db_mismatch.execute.side_effect = [
        _ScalarResult(None),  # get_by_name -> None
        _ScalarResult(SimpleNamespace(id=101, name='考研', app_code='youanshang', type='resource_exam')),
    ]
    with pytest.raises(errors.ForbiddenError, match='不一致'):
        await MyDriveFeishuExportService._validate_config(db_mismatch, param, pk=None)


@pytest.mark.asyncio
async def test_update_config_partial_toggle_preserves_existing_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """局部更新（如仅切换 is_enabled）应合并现有字段并通过校验。"""
    existing = FeishuSheetConfig(
        name='公考',
        app_code='youanshang',
        sheet_url='https://my.feishu.cn/sheets/DOEXsIyBUh6ZhDtgb4mcj0KNnZe',
        category_type='knowledge_point',
        root_category_id=1401,
        sheet_map={'笔记': '笔记专栏'},
        source_weights={'网络获取': 5},
    )
    existing.id = 1

    monkeypatch.setattr(
        'backend.app.mydrive.service.feishu_export_service.feishu_sheet_config_dao.get',
        AsyncMock(return_value=existing),
    )
    monkeypatch.setattr(
        'backend.app.mydrive.service.feishu_export_service.feishu_sheet_config_dao.get_by_name',
        AsyncMock(return_value=existing),
    )
    update_mock = AsyncMock()
    monkeypatch.setattr(
        'backend.app.mydrive.service.feishu_export_service.feishu_sheet_config_dao.update_model',
        update_mock,
    )

    db = AsyncMock()
    db.execute.return_value = _ScalarResult(
        SimpleNamespace(id=1401, name='公考', app_code='youanshang', type='knowledge_point')
    )

    await MyDriveFeishuExportService.update_config(
        db,
        pk=1,
        obj=UpdateFeishuSheetConfigParam(is_enabled=False),
    )

    update_mock.assert_awaited_once_with(db, 1, {'is_enabled': False})
