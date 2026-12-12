#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置 27 考研「无水印电子书」同步（幂等，默认只预演）。

来源：夸克分享 https://pan.quark.cn/s/cf704c2d1e9f
      根目录「27考研无水印电子版书籍+笔记资料【持续更新】」
目标：MyDrive 空间「西葫芦考研」（/2027考研持续更新）
      /【27考研】书籍笔记资料/【27考研】无水印电子书/{01.英语电子书,02.数学电子书,03.政治电子书}

用法（仓库根目录执行）：

    # 预演，不改库
    uv run python backend/scripts/seed/configure_kaoyan_ebook_sync.py --env-file backend/.env.prod

    # 真正写入（默认建成「停用」，避免配错就自动开跑）
    uv run python backend/scripts/seed/configure_kaoyan_ebook_sync.py --env-file backend/.env.prod --apply

说明：
- 已存在的同名配置只更新路径/规则/cron，**不动 is_enabled 和 last_synced_at**，重跑不会把跑过的任务重置。
- 同步方式固定 `incremental`：目标里的 00.学习计划表 等源侧不存在的目录不会被删。
"""

from __future__ import annotations

import argparse
import json
import sys

from pathlib import Path
from typing import Any

import psycopg

SHARE_ID = 'cf704c2d1e9f'
SHARE_ROOT_ID = '3fd82eafa0f444a58f83371b67eb58a9'
SHARE_ROOT_PATH = '/27考研无水印电子版书籍+笔记资料【持续更新】'
SOURCE_SPACE_NAME = '27考研电子书分享'

TARGET_SPACE_NAME = '西葫芦考研'
EBOOK_ROOT = '/【27考研】书籍笔记资料/【27考研】无水印电子书'
RULE_SET_ID = 2  # 「考研」规则集：排除 *讲义资料*

CONFIGS: list[dict[str, Any]] = [
    {
        'name': '27考研数学电子书',
        'source_path': '/05.27考研无水印【持续更新】/03.数学',
        'target_path': f'{EBOOK_ROOT}/02.数学电子书',
        'cron': '0 5 */3 * *',
    },
    {
        'name': '27考研英语电子书',
        'source_path': '/05.27考研无水印【持续更新】/01.英语',
        'target_path': f'{EBOOK_ROOT}/01.英语电子书',
        'cron': '10 5 */3 * *',
    },
    {
        'name': '27考研政治电子书',
        'source_path': '/05.27考研无水印【持续更新】/02.政治',
        'target_path': f'{EBOOK_ROOT}/03.政治电子书',
        'cron': '20 5 */3 * *',
    },
]

OWNER_ID = 1


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        values[key.strip()] = value.strip().strip('\'"')
    return values


def build_dsn(env: dict[str, str], schema: str) -> str:
    return (
        f"host={env['DATABASE_HOST']} port={env['DATABASE_PORT']} "
        f"user={env['DATABASE_USER']} password={env['DATABASE_PASSWORD']} dbname={schema}"
    )


def ensure_space(cur: psycopg.Cursor, apply: bool) -> tuple[int | None, str]:
    """确保分享链接空间存在，返回 (space_id, 状态说明)。"""
    cur.execute(
        """
        SELECT id, root_id, root_path, account_id, is_enabled
        FROM fba.mydrive_space
        WHERE owner_id = %s AND provider = 'quark' AND space_type = 'share_link'
          AND source_key = %s AND deleted = 0
        """,
        (OWNER_ID, SHARE_ID),
    )
    row = cur.fetchone()
    if row:
        space_id, root_id, root_path, account_id, is_enabled = row
        if root_id != SHARE_ROOT_ID or root_path != SHARE_ROOT_PATH or account_id != 10:
            if apply:
                cur.execute(
                    """
                    UPDATE fba.mydrive_space
                    SET root_id = %s, root_path = %s, account_id = 10, updated_time = now()
                    WHERE id = %s
                    """,
                    (SHARE_ROOT_ID, SHARE_ROOT_PATH, space_id),
                )
            return space_id, '已存在，已校正 root_id/root_path/account_id'
        return space_id, '已存在，无需变更'

    if not apply:
        return None, '将新建'

    cur.execute(
        """
        INSERT INTO fba.mydrive_space
            (owner_id, provider, space_type, name, source_key, account_id,
             root_id, root_path, source_ref, capabilities, is_enabled,
             created_time, updated_time, deleted)
        VALUES
            (%s, 'quark', 'share_link', %s, %s, 10,
             %s, %s, %s::jsonb, %s::jsonb, true,
             now(), now(), 0)
        RETURNING id
        """,
        (
            OWNER_ID,
            SOURCE_SPACE_NAME,
            SHARE_ID,
            SHARE_ROOT_ID,
            SHARE_ROOT_PATH,
            json.dumps({'share_id': SHARE_ID, 'passcode': ''}, ensure_ascii=False),
            json.dumps(['get', 'list', 'transfer_to_target']),
        ),
    )
    return cur.fetchone()[0], '已新建'


def get_target_space_id(cur: psycopg.Cursor) -> int:
    cur.execute(
        """
        SELECT id, root_path FROM fba.mydrive_space
        WHERE owner_id = %s AND provider = 'quark' AND space_type = 'personal'
          AND name = %s AND deleted = 0
        """,
        (OWNER_ID, TARGET_SPACE_NAME),
    )
    rows = cur.fetchall()
    if len(rows) != 1:
        raise SystemExit(f'目标空间「{TARGET_SPACE_NAME}」匹配到 {len(rows)} 条，请先人工确认')
    return rows[0][0]


def ensure_config(cur: psycopg.Cursor, source_space_id: int, target_space_id: int, cfg: dict[str, Any], apply: bool) -> str:
    cur.execute(
        """
        SELECT id, source_space_id, source_path, target_space_id, target_path, sync_method, cron, is_enabled
        FROM fba.mydrive_sync_config
        WHERE owner_id = %s AND name = %s AND deleted = 0
        """,
        (OWNER_ID, cfg['name']),
    )
    row = cur.fetchone()
    desired = (
        source_space_id,
        cfg['source_path'],
        target_space_id,
        cfg['target_path'],
        'incremental',
        cfg['cron'],
    )
    if row:
        current = row[1:7]
        if current == desired:
            return f"{cfg['name']}: 无需变更（启用={row[7]}）"
        if apply:
            cur.execute(
                """
                UPDATE fba.mydrive_sync_config
                SET source_space_id = %s, source_path = %s, target_space_id = %s, target_path = %s,
                    sync_method = %s, cron = %s, rule_set_id = %s, updated_time = now()
                WHERE id = %s
                """,
                (*desired, RULE_SET_ID, row[0]),
            )
        return f"{cfg['name']}: 将更新路径/规则/cron（启用={row[7]} 保持不变）"

    if not apply:
        return f"{cfg['name']}: 将新建（默认停用）"

    cur.execute(
        """
        INSERT INTO fba.mydrive_sync_config
            (owner_id, name, source_space_id, target_space_id, source_path, target_path,
             rule_set_id, sync_method, is_enabled, cron, end_time, last_synced_at,
             created_time, updated_time, deleted)
        VALUES
            (%s, %s, %s, %s, %s, %s,
             %s, 'incremental', false, %s, NULL, NULL,
             now(), now(), 0)
        """,
        (
            OWNER_ID,
            cfg['name'],
            source_space_id,
            target_space_id,
            cfg['source_path'],
            cfg['target_path'],
            RULE_SET_ID,
            cfg['cron'],
        ),
    )
    return f"{cfg['name']}: 已新建（默认停用）"


def main() -> int:
    parser = argparse.ArgumentParser(description='配置 27 考研电子书同步（幂等）')
    parser.add_argument('--env-file', default='backend/.env', help='数据库环境文件，例如 backend/.env.prod')
    parser.add_argument('--schema', default='fba', help='数据库名/schema，默认 fba')
    parser.add_argument('--apply', action='store_true', help='真正写入数据库（默认只预演）')
    args = parser.parse_args()

    env_path = Path(args.env_file)
    if not env_path.exists():
        print(f'环境文件不存在: {env_path}', file=sys.stderr)
        return 1

    env = read_env_file(env_path)
    mode = 'APPLY' if args.apply else 'DRY-RUN'
    print(f'[{mode}] {env_path} -> {env.get("DATABASE_HOST")}:{env.get("DATABASE_PORT")}/{args.schema}')

    with psycopg.connect(build_dsn(env, args.schema)) as conn:
        with conn.cursor() as cur:
            space_id, space_note = ensure_space(cur, args.apply)
            print(f'来源空间「{SOURCE_SPACE_NAME}」: {space_note}（id={space_id}）')
            if space_id is None:
                print('预演模式下未创建空间，后续配置按「待建空间」推演。')
                target_space_id = 0
            else:
                target_space_id = get_target_space_id(cur)
                print(f'目标空间「{TARGET_SPACE_NAME}」: id={target_space_id}')

            for cfg in CONFIGS:
                print('  - ' + ensure_config(cur, space_id or 0, target_space_id, cfg, args.apply))

        if args.apply:
            conn.commit()
            print('已提交。')
        else:
            conn.rollback()
            print('预演结束，未写入。加 --apply 执行。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
