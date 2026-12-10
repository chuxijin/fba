#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import asyncio
from datetime import timedelta
from pathlib import PurePosixPath
from types import SimpleNamespace

from backend.app.mydrive.model.space import MyDriveSpace
from backend.app.mydrive.model.sync import MyDriveSyncDirState
from backend.app.mydrive.service.drives.quark.types import build_quark_file
from backend.app.mydrive.service.filesystem.models import FileObject, SpaceLocator, SpaceType
from backend.app.mydrive.service.filesystem.spaces import TransferSource
from backend.app.mydrive.service.sync.executor import MyDriveSyncExecutor, _SyncDirContext
from backend.app.mydrive.service.sync.planner import (
    build_rule_signature,
    extract_directory_fingerprint,
    supports_directory_fingerprint_pruning,
)
from backend.app.mydrive.service.sync.rules import SyncRule
from backend.app.mydrive.tests.test_sync_executor import FakePersonalSpace
from backend.utils.timezone import timezone


class _DummyDB:
    """记录 ORM 添加对象的轻量会话替身。"""

    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, obj: object) -> None:
        self.added.append(obj)


class _TreeQuarkShareSpace(TransferSource):
    """支持按目录列出并统计 list 调用次数的夸克分享替身。"""

    def __init__(self, tree: dict[str, list[FileObject]]) -> None:
        self._locator = SpaceLocator(
            provider='quark',
            space_type=SpaceType.SHARE_LINK,
            account_id='7',
            source_id='share123',
        )
        self.tree = tree
        self.listed_paths: list[str] = []

    @property
    def locator(self) -> SpaceLocator:
        return self._locator

    async def list(self, directory: FileObject | None = None) -> list[FileObject]:
        path = directory.path if directory is not None else '/'
        self.listed_paths.append(path)
        return list(self.tree.get(path, []))

    async def get(self, file_id: str) -> FileObject | None:
        for items in self.tree.values():
            for item in items:
                if item.file_id == file_id:
                    return item
        return None

    async def transfer_to(self, files, target, target_directory=None):
        parent_path = target_directory.path if target_directory is not None else '/'
        transferred: list[FileObject] = []
        for file in files:
            dest = FileObject(
                space=target.locator,
                file_id=f'target-{file.file_id}',
                name=file.name,
                path=str(PurePosixPath(parent_path) / file.name),
                parent_id=parent_path,
                size=file.size,
            )
            target.files.append(dest)
            transferred.append(dest)
        return transferred


class _TreeTargetSpace(FakePersonalSpace):
    """按层级目录树组织目标文件的个人空间替身。"""

    def __init__(self) -> None:
        super().__init__('7')
        self._locator = SpaceLocator(provider='quark', space_type=SpaceType.PERSONAL, account_id='7')
        self.listed_paths: list[str] = []

    async def list(self, directory: FileObject | None = None) -> list[FileObject]:
        parent_path = directory.path if directory is not None else '/'
        self.listed_paths.append(parent_path)
        return [item for item in self.files if item.parent_id == parent_path]

    async def make_directory(self, name: str, parent: FileObject | None = None) -> FileObject:
        parent_path = parent.path if parent is not None else '/'
        path = str(PurePosixPath(parent_path) / name)
        directory = FileObject(
            space=self.locator,
            file_id=f'tdir-{path}',
            name=name,
            path=path,
            parent_id=parent_path,
            is_directory=True,
        )
        self.files.append(directory)
        return directory


def test_build_quark_file_preserves_fingerprint_fields() -> None:
    """夸克文件转换应透传子树更新时间戳与直接子项数。"""
    locator = SpaceLocator(provider='quark', space_type=SpaceType.SHARE_LINK, account_id='7', source_id='s1')
    obj = build_quark_file(
        locator,
        {
            'fid': 'dir1',
            'file_name': '05.西医综合',
            'dir': True,
            'pdir_fid': '0',
            'updated_at': 1700000000000,
            'last_update_at': 1700000099999,
            'include_items': 12,
        },
        '/',
    )
    assert extract_directory_fingerprint(obj) == (1700000099999, 1700000000000, 12)


def test_pruning_capability_only_enabled_for_quark_share() -> None:
    """仅夸克分享空间启用目录指纹剪枝。"""
    assert supports_directory_fingerprint_pruning(
        SpaceLocator(provider='quark', space_type=SpaceType.SHARE_LINK, account_id='7', source_id='s1')
    )
    assert not supports_directory_fingerprint_pruning(
        SpaceLocator(provider='quark', space_type=SpaceType.PERSONAL, account_id='7')
    )
    assert not supports_directory_fingerprint_pruning(
        SpaceLocator(provider='baidu', space_type=SpaceType.SHARE_LINK, account_id='8', source_id='s2')
    )


def test_sync_directory_prunes_unchanged_subtree_and_rescans_changed_subtree(monkeypatch) -> None:
    """命中指纹的未变更子目录应被直接跳过，仅递归展开发生变化的子目录。"""
    executor = MyDriveSyncExecutor()
    monkeypatch.setattr(executor, '_is_cancel_requested', lambda db, task_id: asyncio.sleep(0, result=False))
    monkeypatch.setattr(executor, '_record_item', lambda *args, **kwargs: asyncio.sleep(0))

    src_locator = SpaceLocator(provider='quark', space_type=SpaceType.SHARE_LINK, account_id='7', source_id='s1')
    dir_cold = FileObject(
        space=src_locator,
        file_id='dir-cold',
        name='01.计算机',
        path='/01.计算机',
        is_directory=True,
        extra={'last_update_at': 1000, 'updated_at_ms': 1000, 'include_items': 1},
    )
    dir_hot = FileObject(
        space=src_locator,
        file_id='dir-hot',
        name='02.西医综合',
        path='/02.西医综合',
        is_directory=True,
        extra={'last_update_at': 2000, 'updated_at_ms': 1500, 'include_items': 1},
    )
    cold_file = FileObject(
        space=src_locator,
        file_id='file-cold-1',
        name='计组.mp4',
        path='/01.计算机/计组.mp4',
        size=100,
    )
    hot_file_1 = FileObject(
        space=src_locator,
        file_id='file-hot-1',
        name='第1讲.mp4',
        path='/02.西医综合/第1讲.mp4',
        size=200,
    )

    source = _TreeQuarkShareSpace({
        '/': [dir_cold, dir_hot],
        '/01.计算机': [cold_file],
        '/02.西医综合': [hot_file_1],
    })
    target = _TreeTargetSpace()
    target_space_record = MyDriveSpace(
        owner_id=1, provider='quark', space_type='personal', name='target', source_key='account:7', account_id=7
    )
    db = _DummyDB()
    rules = [SyncRule(rule_type='exclude', pattern='*讲义资料*')]
    rule_sig = build_rule_signature(rules)

    # Round 1: 首次全量核对建指纹
    ctx1 = _SyncDirContext(
        config_id=10,
        rule_signature=rule_sig,
        force_full_scan=True,
        can_prune=True,
        dir_states={},
    )
    asyncio.run(executor._sync_directory(
        db, 1, source, target, target_space_record, None, None, '/', '/', 'full', rules, '/', '/', sync_ctx=ctx1, depth=0
    ))
    assert ctx1.scanned_dirs == 3
    assert ctx1.pruned_dirs == 0
    assert set(ctx1.dir_states.keys()) == {'dir-cold', 'dir-hot'}
    assert len(target.files) == 4  # 2 dirs + 2 files

    # Round 2: 模拟仅 02.西医综合 更新了 last_update_at 并新增第2讲，01.计算机 保持不变
    hot_file_2 = FileObject(
        space=src_locator,
        file_id='file-hot-2',
        name='第2讲.mp4',
        path='/02.西医综合/第2讲.mp4',
        size=300,
    )
    dir_hot_v2 = FileObject(
        space=src_locator,
        file_id='dir-hot',
        name='02.西医综合',
        path='/02.西医综合',
        is_directory=True,
        extra={'last_update_at': 3000, 'updated_at_ms': 1500, 'include_items': 2},
    )
    source.tree['/'] = [dir_cold, dir_hot_v2]
    source.tree['/02.西医综合'] = [hot_file_1, hot_file_2]
    source.listed_paths.clear()
    target.listed_paths.clear()

    ctx2 = _SyncDirContext(
        config_id=10,
        rule_signature=rule_sig,
        force_full_scan=False,
        can_prune=True,
        dir_states=ctx1.dir_states,
    )
    asyncio.run(executor._sync_directory(
        db, 2, source, target, target_space_record, None, None, '/', '/', 'full', rules, '/', '/', sync_ctx=ctx2, depth=0
    ))
    assert ctx2.pruned_dirs == 1
    assert ctx2.scanned_dirs == 2
    assert source.listed_paths == ['/', '/02.西医综合']
    assert target.listed_paths == ['/', '/02.西医综合']
    assert any(f.name == '第2讲.mp4' for f in target.files)

    # Round 3: 规则变化 -> 即使指纹未变也必须失效重扫
    new_rules = [SyncRule(rule_type='exclude', pattern='*第2讲*')]
    ctx3 = _SyncDirContext(
        config_id=10,
        rule_signature=build_rule_signature(new_rules),
        force_full_scan=False,
        can_prune=True,
        dir_states=ctx2.dir_states,
    )
    source.listed_paths.clear()
    asyncio.run(executor._sync_directory(
        db, 3, source, target, target_space_record, None, None, '/', '/', 'full', new_rules, '/', '/', sync_ctx=ctx3, depth=0
    ))
    assert ctx3.pruned_dirs == 0
    assert ctx3.scanned_dirs == 3
    assert set(source.listed_paths) == {'/', '/01.计算机', '/02.西医综合'}


def test_should_not_prune_when_fingerprint_missing_or_full_scan_due() -> None:
    """缺少时间指纹或达到全树核对周期时不应剪枝。"""
    executor = MyDriveSyncExecutor()
    src_locator = SpaceLocator(provider='quark', space_type=SpaceType.SHARE_LINK, account_id='7', source_id='s1')
    dir_no_ts = FileObject(
        space=src_locator,
        file_id='d1',
        name='无时间目录',
        path='/无时间目录',
        is_directory=True,
        extra={'include_items': 1},
    )
    state = MyDriveSyncDirState(
        config_id=1,
        source_dir_id='d1',
        source_dir_path='/无时间目录',
        last_update_at=None,
        updated_at_ms=None,
        include_items=1,
        rule_signature='sig',
    )
    ctx_normal = _SyncDirContext(
        config_id=1,
        rule_signature='sig',
        force_full_scan=False,
        can_prune=True,
        dir_states={'d1': state},
    )
    assert not executor._should_prune_directory(ctx_normal, dir_no_ts)

    dir_with_ts = FileObject(
        space=src_locator,
        file_id='d2',
        name='有时间目录',
        path='/有时间目录',
        is_directory=True,
        extra={'last_update_at': 100, 'updated_at_ms': 100, 'include_items': 1},
    )
    state2 = MyDriveSyncDirState(
        config_id=1,
        source_dir_id='d2',
        source_dir_path='/有时间目录',
        last_update_at=100,
        updated_at_ms=100,
        include_items=1,
        rule_signature='sig',
    )
    ctx_full_due = _SyncDirContext(
        config_id=1,
        rule_signature='sig',
        force_full_scan=True,
        can_prune=True,
        dir_states={'d2': state2},
    )
    assert not executor._should_prune_directory(ctx_full_due, dir_with_ts)
    assert (timezone.now() - (timezone.now() - timedelta(days=8))) >= timedelta(days=7)


def test_full_scan_interval_staggers_between_7_and_14_days(monkeypatch) -> None:
    """全树兜底周期应在 7~14 天内按配置 ID 均匀错峰，并保留 6 小时凌晨宽限。"""
    executor = MyDriveSyncExecutor()
    intervals = [executor._get_full_scan_interval(cfg_id) for cfg_id in range(1, 17)]
    assert min(intervals) == timedelta(days=7) - timedelta(hours=6)
    assert max(intervals) == timedelta(days=14) - timedelta(hours=6)
    # 连续 8 个配置 ID 应打散分布到全部 8 个天数桶
    assert len({executor._get_full_scan_interval(cfg_id) for cfg_id in range(1, 9)}) == 8

    # 验证 _build_sync_dir_context 使用配置各自的梯度周期判定到期（config_id=8 -> bucket=0 -> 7 天桶）
    monkeypatch.setattr(
        'backend.app.mydrive.service.sync.executor.mydrive_sync_dir_state_dao.list_map_by_config',
        lambda db, config_id: asyncio.sleep(0, result={}),
    )
    source = _TreeQuarkShareSpace({})
    now = timezone.now()

    # 6 天半前扫过（尚未进入第 7 天 6 小时宽限期）-> 不强制全扫
    ctx_not_due = asyncio.run(
        executor._build_sync_dir_context(
            _DummyDB(),
            SimpleNamespace(id=8, last_full_scan_at=now - timedelta(days=6, hours=12)),
            source,
            [],
        )
    )
    assert ctx_not_due.force_full_scan is False

    # 6 天 19 小时前扫过（进入第 7 天 6 小时宽限期）-> 触发全扫
    ctx_due_7d = asyncio.run(
        executor._build_sync_dir_context(
            _DummyDB(),
            SimpleNamespace(id=8, last_full_scan_at=now - timedelta(days=6, hours=19)),
            source,
            [],
        )
    )
    assert ctx_due_7d.force_full_scan is True

    # 同一时刻换用 14 天桶的配置（config_id=7 -> (7*5)%8=3 -> 10天；找 bucket=7 -> (config_id*5)%8==7 -> config_id=3）
    ctx_other_bucket = asyncio.run(
        executor._build_sync_dir_context(
            _DummyDB(),
            SimpleNamespace(id=3, last_full_scan_at=now - timedelta(days=13, hours=12)),
            source,
            [],
        )
    )
    assert ctx_other_bucket.force_full_scan is False

    ctx_other_bucket_due = asyncio.run(
        executor._build_sync_dir_context(
            _DummyDB(),
            SimpleNamespace(id=3, last_full_scan_at=now - timedelta(days=13, hours=19)),
            source,
            [],
        )
    )
    assert ctx_other_bucket_due.force_full_scan is True
