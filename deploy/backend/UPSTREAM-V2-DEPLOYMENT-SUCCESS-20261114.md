# FBA v2.0.0 生产部署成功记录

日期：2026-11-14（服务器 Asia/Shanghai）。**已完成上线**，不是首次超时中止的结论。

## 最终状态

| 项目 | 结果 |
| --- | --- |
| 生产路径 / 源码 | `/www/wwwroot/WeBot`，master `89a811e44fecea8fea113d07d68429e27c9fec35` |
| 数据库 revision | `c5d6e7f8a9b0`，由 `b4c5d6e7f8a9` 升级 |
| 环境 | 复用原 `.venv`，Linux/Python 3.12.3、uv 0.7.20；冻结同步锁文件 |
| Supervisor | API、worker、Flower、beat 均 RUNNING；收尾观测仍持续运行 |
| 配置 / 会话 | `.env` 与发布前备份哈希一致；未删除 token、refresh、session 或锁键 |
| 原调度 | 23 个启用，`status` / `enabled` 不一致为 0 |
| 代码生成器菜单 | 10 条已备份并禁用 |
| 新增清理任务 | ID 145 `celery.backend_cleanup` 已停用，`status=0 / enabled=false` |

新清理任务默认 `result_expires=1 day`，上线时约 90,291 条历史结果早于一天。仅暂停新增清理调度，不清空历史结果；已发布调度失效，beat 日志在 `00:48:25` 记录 `DatabaseScheduler: Schedule changed.`。历史保留策略须单独确认。

## 备份与恢复

- 有效目录：`/var/backups/fba-v2-release-20261114/`。
- 完整生产库备份 `production-fba.dump`：690,413,018 字节，75.4 秒；SHA256 `e80a774374ae730cc39a46887fde6e08700c4a28bc315074fea91b9d0d1e0711`。
- 后台完成备份及隔离恢复，未因短 SSH 超时中断；恢复库 `fba_v2_restore_20261114`，336.65 秒，PUBLIC CONNECT 已撤销。
- 恢复核对通过：365 张业务表、关键行数、扩展，无无效索引。在线快照后生产仍有正常新增写入，不承诺恢复旧快照零数据损失。
- 原源码、配置、锁、包清单及原 `.venv` 完整目录副本保留于 `/var/backups/fba-v2-release-20261113/`；32,358 个路径与 261 份元数据/配置哈希核对无差异。
- 首次失败 dump / 压缩归档原样保留，仍视为无效备份；未覆盖首次失败记录，未清理隔离库或未知文件。

## 切换与兼容

停止 beat/API，确认 worker 的 active/reserved/scheduled 均为 0，再停 worker/Flower；原环境同步依赖、迁移后分步启动四服务。

`ubuntu` Git 更新因 5 个权限受限路径中断。核对全部 264 个发布变更路径只含旧/目标内容，再以管理员权限完成剩余文件和分支/index 更新；未 reset/clean，未修改目录权限。生产已跟踪源码干净，原 4 个未跟踪备份/SQL 未处理。

迁移保留 `enabled`、新增 `status`，通过双向触发器及约束维持兼容；转换必要 JSONB、补 `children` / `stamps`，保留回滚数据。`CELERY_RESULT_LEGACY_PICKLE_WRITE=True`，task/group 新结果继续写 protocol 4 pickle，可由旧 PickleType 读取。

仅 UNLINK 1 个精确数值用户 ID 的权限计算缓存。worker 仍只消费 `celery`，旧 `fba` / `fba_celery` 队列未 purge。

## 实际验证与可复用证据

所有生产 JSON 证据和日志在有效目录，最终状态汇总为 `release-success-manifest.json`。不重跑通过且未修改范围的验证。

| 命令 / 范围 | 次数与结果 | 状态证据 |
| --- | --- | --- |
| `uv sync --frozen --python /www/wwwroot/WeBot/.venv/bin/python` | 1 次完成，10.71 秒 | `sync-state.json`；目标 commit |
| `.venv/bin/python /home/ubuntu/fba-v2-linux-test-20261114.py`；内部 pytest `--noconftest backend/tests/test_v2_deployment_results.py backend/tests/test_v2_deployment_migration.py` | 1 轮，13 passed、213 warnings；假 dotenv、SQLite/memory broker，不连接生产 | `linux-unit-record.json`（被测文件 SHA256）、`linux-unit.log` |
| `uv run --no-sync alembic upgrade c5d6e7f8a9b0` | 1 次通过，5.53 秒 | `alembic-upgrade-record.json`；迁移 SHA256 `95d561bcc48c5cfd2710c150f85bfc03b288f02719db9fe7d207c2f90664809a` |
| 本机保护 API：匿名、无效 token；外网 `https://api.yzxj.vip/api/v1/sys/users/me` 无效 token（启用 TLS 校验） | 各范围 1 次通过；HTTP 401，无效 token 为 `token_invalid / refreshable=false` | `api-smoke-record.json`、`external-api-smoke-record.json`；目标 commit |
| AMQP worker ping / 消费范围 | 1 次通过，pong、只消费 `celery` | `worker-smoke-record.json`；目标 commit |
| 真实 PostgreSQL 合成 task/group 元数据、pickle protocol 4、旧 PickleType 读取 | 2 次：首次 helper 错误指定 sequence schema 失败；改为与生产相同的 search_path 后通过；非生产代码修改，两次临时记录均清理 | `postgres-result-smoke-record.json`、`postgres-result-smoke-run2-record.json`；目标 commit |
| 备份归档、隔离恢复及数据核对 | 有效备份/恢复各 1 次通过；不掩盖此前超时失败 | `backup-state.json`、`restore-state.json`、`restore-data-verification.json` |
| 服务及迁移后日志采样 | 四服务运行；API/worker/beat 样本无 Traceback/异常类提及，Flower 样本 0 行 | `final-service-log-record.json`；不代表全量日志无错误 |

部署准备的 Windows 13 个不同测试（pytest 3 轮）、Ruff F 3 轮、开发 PostgreSQL 隔离 schema 升降级/异常 JSON 检查 1 轮，以及原上游合并 107 个不同测试结论分别保留。未执行全仓回归、全仓 lint/typecheck/build，未使用子代理或 AGY。收尾仅补文档及状态证据，未增加 pytest 轮次。

## 未验证与未处理

- 未使用现有真实 access/refresh token 做生产冒烟，四端真机续期和真实支付链路未验证；不能据此宣称所有业务已验证。
- 小程序未授权修改未提交、未推送，本地原用户文档修改/删除未恢复或混入代码发布。
- 本报告及历史状态补注仅保存在本地，未另行提交或推送；线上运行版本仍为 `89a811e4`。
- 隔离恢复库、旧环境副本、有效/失败备份均保留；清理及历史结果保留策略等待单独确认。
