#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把「27 考研公共课程」拆成按老师（源目录第一层）粒度的 MyDrive 同步配置（幂等，默认只预演）。

来源：夸克分享 https://pan.quark.cn/s/a91e2f926bcd（空间 id 79「夸克考研课程」，root=`/04.2027考研资料【同步更新中】`）
目标：空间 80「西葫芦考研」的 `/【27考研】公共课程资料/<科目>`

每个源目录第一层（老师目录、以及 `00.会陆续增加课程` / `00.书籍扫描` 这类资料目录）各建一条配置，
cron 从 01:10 起每条间隔 5 分钟错峰——同一夸克账户共用一把同步锁，串行最稳。

用法（仓库根目录）：

    # 预演
    uv run python backend/scripts/seed/configure_kaoyan_public_course_sync.py --env-file backend/.env.prod

    # 写入（新建的默认停用），再统一启用
    uv run python backend/scripts/seed/configure_kaoyan_public_course_sync.py --env-file backend/.env.prod --apply
    uv run python backend/scripts/seed/configure_kaoyan_public_course_sync.py --env-file backend/.env.prod --apply --enable

说明：
- 已存在的配置只校正 `source_path` / `target_path` / `cron` / `sync_method`，**不动 `last_synced_at`**；
  加 `--enable` 时已有的同名配置也会被启用（不加则保持原状态）。
- 源目录第一层靠夸克分享接口实时读取，源侧新增老师目录时重跑本脚本即可补配置。
- 拆分上线后需要停用原来的 3 条科目级配置（71/72/73），否则它们会把老师目录整层删掉重传：
  加 `--disable-subject-configs`。
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import psycopg

OWNER_ID = 1
SHARE_ID = 'a91e2f926bcd'
RULE_SET_ID = 2  # 「考研」规则集：排除 *讲义资料*
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36'

# 起点 01:10（01:00 那条专业课大户要跑 4 分多钟），每条错开 5 分钟
CRON_START_MINUTE = 1 * 60 + 10
CRON_STEP_MINUTES = 5

SUBJECTS: list[dict[str, str]] = [
    {
        'label': '政治',
        'source': '/2027 公共课/01.2027 Svip政治',
        'target': '/【27考研】公共课程资料/01.27考研政治【实时更新中】',
    },
    {
        'label': '英语',
        'source': '/2027 公共课/02.2027 Svip英语',
        'target': '/【27考研】公共课程资料/02.27考研英语【实时更新中】',
    },
    {
        'label': '数学',
        'source': '/2027 公共课/03.2027 Svip数学',
        'target': '/【27考研】公共课程资料/03.27考研数学【实时更新中】',
    },
]

SUBJECT_CONFIG_IDS = (71, 72, 73)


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


def get_cookie(cur: psycopg.Cursor, source_space_id: int) -> str:
    cur.execute(
        'SELECT credential->>\'cookie\' FROM fba.mydrive_account WHERE id = '
        '(SELECT account_id FROM fba.mydrive_space WHERE id = %s)',
        (source_space_id,),
    )
    row = cur.fetchone()
    if not row or not row[0]:
        raise SystemExit('源空间未关联网盘账户或缺少 cookie')
    return row[0]


def share_token() -> str:
    request = urllib.request.Request(
        'https://drive-h.quark.cn/1/clouddrive/share/sharepage/token?pr=ucpro&fr=pc&uc_param_str=',
        headers={'content-type': 'application/json', 'user-agent': UA},
        data=json.dumps(
            {'pwd_id': SHARE_ID, 'passcode': '', 'support_visit_limit_private_share': True}
        ).encode(),
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read().decode('utf-8'))
    if payload.get('code') not in (0, None):
        raise SystemExit(f'获取分享 token 失败: {payload.get("message")}')
    return payload['data']['stoken']


def resolve_share_directory(stoken: str, path: str, root_fid: str) -> str:
    """按路径逐级解析分享内目录（相对空间 root），返回 fid。"""
    current = root_fid
    for name in [part for part in path.strip('/').split('/') if part]:
        payload = _share_detail(stoken, current)
        match = next(
            (item for item in payload if item.get('dir') and item.get('file_name') == name),
            None,
        )
        if match is None:
            raise SystemExit(f'分享内目录不存在: {path}（缺 {name}）')
        current = str(match['fid'])
    return current


def _share_detail(stoken: str, fid: str) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode(
        {
            'pr': 'ucpro',
            'fr': 'pc',
            'uc_param_str': '',
            'pwd_id': SHARE_ID,
            'stoken': stoken,
            'pdir_fid': fid,
            'force': '0',
            '_page': '1',
            '_size': '200',
            '_fetch_total': '1',
            '_sort': 'file_type:asc,file_name:asc',
        }
    )
    request = urllib.request.Request(
        f'https://drive-h.quark.cn/1/clouddrive/share/sharepage/detail?{params}',
        headers={'user-agent': UA},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = json.loads(response.read().decode('utf-8'))
    if payload.get('code') not in (0, None):
        raise SystemExit(f'读取分享目录失败: {payload.get("message")}')
    return (payload.get('data') or {}).get('list') or []


def list_child_directories(stoken: str, path: str, root_fid: str) -> list[str]:
    fid = resolve_share_directory(stoken, path, root_fid)
    return [
        str(item['file_name'])
        for item in _share_detail(stoken, fid)
        if item.get('dir') and item.get('file_name')
    ]


def build_cron(index: int) -> str:
    total = CRON_START_MINUTE + index * CRON_STEP_MINUTES
    return f'{total % 60} {total // 60} * * *'


def resolve_space_ids(cur: psycopg.Cursor) -> tuple[int, int, str]:
    cur.execute(
        """
        SELECT id, root_id FROM fba.mydrive_space
        WHERE owner_id = %s AND provider = 'quark' AND space_type = 'share_link'
          AND source_key = %s AND deleted = 0
        """,
        (OWNER_ID, SHARE_ID),
    )
    source_row = cur.fetchone()
    if source_row is None:
        raise SystemExit(f'未找到分享空间: {SHARE_ID}')
    if not source_row[1]:
        raise SystemExit(f'分享空间 {SHARE_ID} 缺少 root_id，无法解析源路径')
    cur.execute(
        """
        SELECT id FROM fba.mydrive_space
        WHERE owner_id = %s AND provider = 'quark' AND space_type = 'personal'
          AND name = %s AND deleted = 0
        """,
        (OWNER_ID, '西葫芦考研'),
    )
    target_rows = cur.fetchall()
    if len(target_rows) != 1:
        raise SystemExit(f'目标空间「西葫芦考研」匹配到 {len(target_rows)} 条')
    return int(source_row[0]), int(target_rows[0][0]), str(source_row[1])


def ensure_config(
    cur: psycopg.Cursor,
    *,
    name: str,
    source_space_id: int,
    target_space_id: int,
    source_path: str,
    target_path: str,
    cron: str,
    method: str,
    apply: bool,
    enable: bool,
) -> str:
    cur.execute(
        """
        SELECT id, source_space_id, source_path, target_space_id, target_path, sync_method, cron, is_enabled
        FROM fba.mydrive_sync_config
        WHERE owner_id = %s AND target_space_id = %s AND name = %s AND deleted = 0
        """,
        (OWNER_ID, target_space_id, name),
    )
    row = cur.fetchone()
    desired = (source_space_id, source_path, target_space_id, target_path, method, cron)
    if row is not None:
        needs_enable = enable and not row[7]
        if tuple(row[1:7]) == desired and not needs_enable:
            return f'{name}: 无需变更（启用={row[7]}）'
        if apply:
            cur.execute(
                """
                UPDATE fba.mydrive_sync_config
                SET source_space_id = %s, source_path = %s, target_space_id = %s, target_path = %s,
                    sync_method = %s, cron = %s, rule_set_id = %s, updated_time = now(),
                    is_enabled = CASE WHEN %s THEN true ELSE is_enabled END
                WHERE id = %s
                """,
                (*desired, RULE_SET_ID, needs_enable, row[0]),
            )
        return f'{name}: 将更新路径/方式/cron（启用={row[7]} → {row[7] or needs_enable}）'

    if not apply:
        return f'{name}: 将新建（{method} {cron}）'

    cur.execute(
        """
        INSERT INTO fba.mydrive_sync_config
            (owner_id, name, source_space_id, target_space_id, source_path, target_path,
             rule_set_id, sync_method, is_enabled, cron, end_time, last_synced_at,
             created_time, updated_time, deleted)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NULL, NULL, now(), now(), 0)
        """,
        (
            OWNER_ID,
            name,
            source_space_id,
            target_space_id,
            source_path,
            target_path,
            RULE_SET_ID,
            method,
            enable,
            cron,
        ),
    )
    return f'{name}: 已新建（启用={enable}，{method} {cron}）'


def main() -> int:
    parser = argparse.ArgumentParser(description='按老师粒度配置 27 考研公共课程同步（幂等）')
    parser.add_argument('--env-file', default='backend/.env', help='数据库环境文件，例如 backend/.env.prod')
    parser.add_argument('--schema', default='fba', help='数据库名/schema，默认 fba')
    parser.add_argument('--method', default='overwrite', choices=['incremental', 'overwrite'], help='同步方式（默认 overwrite：课程内容反复替换，incremental 会叠加重复文件）')
    parser.add_argument('--apply', action='store_true', help='真正写入数据库（默认只预演）')
    parser.add_argument('--enable', action='store_true', help='启用配置（新建的直接启用，已有的也一并启用）')
    parser.add_argument(
        '--disable-subject-configs',
        action='store_true',
        help=f'同时停用原来的科目级配置 {SUBJECT_CONFIG_IDS}',
    )
    args = parser.parse_args()

    env_path = Path(args.env_file)
    if not env_path.exists():
        print(f'环境文件不存在: {env_path}', file=sys.stderr)
        return 1

    env = read_env_file(env_path)
    mode = 'APPLY' if args.apply else 'DRY-RUN'
    print(f'[{mode}] {env_path} -> {env.get("DATABASE_HOST")}:{env.get("DATABASE_PORT")}/{args.schema}')

    stoken = share_token()

    with psycopg.connect(build_dsn(env, args.schema)) as conn:
        with conn.cursor() as cur:
            source_space_id, target_space_id, source_root_id = resolve_space_ids(cur)
            get_cookie(cur, source_space_id)  # 确认源空间确实挂上了账户 cookie
            print(f'源空间 id={source_space_id}（分享 {SHARE_ID}），目标空间 id={target_space_id}')

            index = 0
            created = 0
            for subject in SUBJECTS:
                children = list_child_directories(stoken, subject['source'], source_root_id)
                print(f"\n[{subject['label']}] {subject['source']} → {subject['target']}（{len(children)} 个源目录）")
                for child in children:
                    cron = build_cron(index)
                    index += 1
                    result = ensure_config(
                        cur,
                        name=f"27考研公共课{subject['label']}/{child}",
                        source_space_id=source_space_id,
                        target_space_id=target_space_id,
                        source_path=f"{subject['source']}/{child}",
                        target_path=f"{subject['target']}/{child}",
                        cron=cron,
                        method=args.method,
                        apply=args.apply,
                        enable=args.enable,
                    )
                    if '新建' in result:
                        created += 1
                    print('  - ' + result)

            if args.disable_subject_configs:
                if args.apply:
                    cur.execute(
                        """
                        UPDATE fba.mydrive_sync_config
                        SET is_enabled = false, updated_time = now()
                        WHERE id = ANY(%s) AND deleted = 0
                        """,
                        (list(SUBJECT_CONFIG_IDS),),
                    )
                print(f'\n将停用科目级配置 {SUBJECT_CONFIG_IDS}（老师级接管）')

        if args.apply:
            conn.commit()
            print(f'\n已提交，共 {index} 条老师级配置，新建 {created} 条。')
        else:
            conn.rollback()
            print(f'\n预演结束，共 {index} 条，新建 {created} 条；加 --apply 写入。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
