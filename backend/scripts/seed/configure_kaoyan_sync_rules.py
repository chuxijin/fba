#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""维护「考研」同步规则集（rule_set 2）的排除规则（幂等，默认只预演）。

这些规则被所有考研相关同步配置共用（电子书 3 条、公共课 90 条、专业课 1 条）。

当前规则：

- `*讲义资料*`：课程附带的讲义打包目录（历史规则）
- `*冲刺押题小程序*`：夸克分享方插在政治各老师目录里的引流目录，
  内含「限时拼团入口（团长1元）.png」「依欣考研刷题（小程序入口）.jpg」，
  19 个政治老师目录各一份，与课程无关。

注意：overwrite 模式下规则只作用于「配置根目录的直接子项」，
被排除的子项既不转存、也不删除目标侧同名项——已同步过去的旧广告目录需要单独清理。

用法（仓库根目录）：

    # 预演
    uv run python backend/scripts/seed/configure_kaoyan_sync_rules.py --env-file backend/.env.prod

    # 写入
    uv run python backend/scripts/seed/configure_kaoyan_sync_rules.py --env-file backend/.env.prod --apply
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import psycopg

OWNER_ID = 1
RULE_SET_NAME = '考研'
SORT_STEP = 10

RULES: list[tuple[str, str, str]] = [
    ('exclude', '*冲刺押题小程序*', ''),
]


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


def resolve_rule_set_id(cur: psycopg.Cursor) -> int:
    cur.execute(
        'SELECT id FROM fba.mydrive_sync_rule_set WHERE owner_id = %s AND name = %s AND deleted = 0',
        (OWNER_ID, RULE_SET_NAME),
    )
    row = cur.fetchone()
    if row is None:
        raise SystemExit(f'规则集「{RULE_SET_NAME}」不存在')
    return int(row[0])


def main() -> int:
    parser = argparse.ArgumentParser(description='维护「考研」规则集的排除规则（幂等）')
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
            rule_set_id = resolve_rule_set_id(cur)
            cur.execute(
                'SELECT sort_order FROM fba.mydrive_sync_rule WHERE rule_set_id = %s AND deleted = 0',
                (rule_set_id,),
            )
            sort_order = max((row[0] for row in cur.fetchall()), default=-SORT_STEP)
            print(f'规则集「{RULE_SET_NAME}」id={rule_set_id}')

            created = 0
            for rule_type, pattern, replacement in RULES:
                cur.execute(
                    """
                    SELECT id FROM fba.mydrive_sync_rule
                    WHERE rule_set_id = %s AND rule_type = %s AND pattern = %s AND deleted = 0
                    """,
                    (rule_set_id, rule_type, pattern),
                )
                if cur.fetchone() is not None:
                    print(f'  - {rule_type} {pattern}: 已存在')
                    continue
                sort_order += SORT_STEP
                if args.apply:
                    cur.execute(
                        """
                        INSERT INTO fba.mydrive_sync_rule
                            (rule_set_id, sort_order, rule_type, pattern, replacement,
                             is_enabled, created_time, updated_time, deleted)
                        VALUES (%s, %s, %s, %s, %s, true, now(), now(), 0)
                        """,
                        (rule_set_id, sort_order, rule_type, pattern, replacement),
                    )
                created += 1
                print(f'  - {rule_type} {pattern}: 将新建（sort_order={sort_order}）')

        if args.apply:
            conn.commit()
            print(f'\n已提交，新建 {created} 条规则。')
        else:
            conn.rollback()
            print(f'\n预演结束，将新建 {created} 条规则；加 --apply 写入。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
