# FBA v2.0.0 生产部署预检

> 历史预检：以下 NO-GO 为 2026-11-13 当时结论。后续已补齐迁移、兼容修复、备份恢复和 Linux 验证，并于 2026-11-14 成功部署。当前状态见 [最终成功部署记录](UPSTREAM-V2-DEPLOYMENT-SUCCESS-20261114.md)。

日期：2026-11-13。范围：只读生产检查 + 本地代码/锁文件对比。

## 结论：NO-GO，暂不直接部署

当前生产服务仍在运行，但 **数据库与新代码不兼容，且没有本次变更对应的迁移文件**。不能直接执行“拉代码、同步依赖、重启服务”。

本次未推送、未拉取生产代码、未安装依赖、未修改生产文件/数据、未执行 DDL、未停止或重启服务。未创建新备份、未清理队列/Redis/历史结果。

## 1. 版本与运行基线

| 项目 | 核查结果 |
| --- | --- |
| 本地目标 | dev，`799daec26f387cd3f552e9535315d3c4f88373e5` |
| 上游目标 | `4bd7c9f688bb952e16862a9e5161e98f86078541`，包含 v2.0.0 |
| 生产源码 | master，`e7670efd15191a934bddc30040e463384122be4a` |
| 生产路径 | `/www/wwwroot/WeBot` |
| Python | 生产 3.12.3，满足目标 `>=3.12`；既有本地验证实际使用 Windows/Python 3.14.2（已核对 pytest 日志），不代表 Linux/3.12 已验证 |
| uv | 生产 0.7.20，本地 0.9.17；新版锁与同步流程在生产旧 uv 上尚未实际验证 |
| PostgreSQL | 16.10，数据库 `fba`，业务 schema 为 `fba`，当前连接不是副本 |
| Alembic 当前版本 | `b4c5d6e7f8a9` |
| Supervisor | FastAPI、Celery worker、beat、Flower 均为 RUNNING |
| 服务执行路径 | 均使用 `/www/wwwroot/WeBot/.venv/bin/`，工作目录为 `backend` |
| 资源 | 磁盘可用 63G；内存 available 2225MiB；已用 swap 1860MiB；2 CPU，采样负载约 0.38/0.43/0.34 |
| 现有匿名 API 探测 | `GET http://127.0.0.1:8000/api/v1/sys/users/me` 返回 HTTP 401，响应体 code 为 400；未验证新版本鉴权/续期 |

生产 Git 无已跟踪修改，存在 4 个未跟踪备份文件：3 个 `.env.bak*` 和一个旧题库 schema SQL。部署不得清理、覆盖或暂存这些文件；未读取其内容。

### 关键依赖对比

| 包 | 生产已安装 | 目标 uv.lock |
| --- | --- | --- |
| FastAPI | 0.139.2 | 0.162.5 |
| Pydantic | 2.13.4 | 2.14.3 |
| pydantic-settings | 2.14.2 | 2.16.3 |
| SQLAlchemy | 2.0.52 | 2.1.8 |
| Celery | 5.6.3 | 5.7.0 |
| Kombu | 5.6.2 | 5.7.0 |
| asyncpg | 0.31.0 | 0.32.0 |
| msgspec | 0.21.1 | 0.22.0 |
| PyJWT | 2.13.0 | 2.15.1 |
| fastapi-redis-sdk | 未安装 | 0.9.1 |
| Redis / psycopg | 8.1.0 / 3.2.10 | 不变 |
| python-jose | 3.5.0 | 不变，保留给 openauth |
| 微信支付 SDK wechatpayv3 | 2.0.3 | 不变 |
| oss2 / qiniu | 2.19.1 / 7.14.0 | 不变 |
| pydantic-ai | 2.14.1 | 不变 |

因此不只是主认证库替换，还涉及 ORM、任务后端和 HTTP 缓存底座升级。未在运行中的生产 `.venv` 上做试装或解析锁验证。

## 2. 必须处理的阻塞项

### B1：调度状态字段不兼容

- 生产 `fba.task_scheduler.enabled`：boolean、NOT NULL；不存在 `status`。
- 新模型 `TaskScheduler.status`：整型，0/1；调度查询直接引用此列。
- 总计 30 条调度记录，25 条未逻辑删除，其中 23 条启用。
- 直接启动新 beat 会有缺列错误；管理员调度查询/写入也可能失败。
- 需要迁移并保留旧 enabled 状态语义。不要在旧 API/beat 仍使用此字段时直接改名/改类型。
- 若采用保留 enabled、新增 status 的兼容方式，必须说明双版本写入及回滚时状态同步策略，不能只加一列默认 1。

### B2：任务结果表缺列与结果编码变化

- 新 `task_result` 模型增加 `children`、`stamps`，生产两列均不存在；需补 nullable bytea 列。
- 生产 `result`、`args`、`kwargs` 已为 bytea，`date_done` 为 timestamptz，原 PickleType → LargeBinary 本身不要求修改这些列类型。
- 最近 100 条结果样本均带二进制 pickle 协议标记；未读取、反序列化或输出业务结果。
- 新后端含历史 pickle 回退读取，但 **新版本写入采用配置的 serializer，不能据此推断旧版本一定能读取新结果**。
- 缺列查询的代码回退不能代替迁移，尤其 PostgreSQL 报错后的事务状态及 INSERT/UPDATE 仍需专项验证。
- 部署前需验证新读旧、目标 serializer 下的旧读新或明确回滚隔离方案；不要批量清空 task_result 作为兼容手段。

### B3：JSON → JSONB 不能只改列类型

| 列 | 生产现状 | 目标 |
| --- | --- | --- |
| sys_opera_log.args | json；最近 200 条为 object 101 条、JSON null 99 条 | jsonb，API 接受 dict/null |
| task_scheduler.args | json；未删除记录中 string 1 条、JSON null 24 条；该 string 解包后是 array | jsonb，Python list/null |
| task_scheduler.kwargs | json，现有记录类型为 JSON null | jsonb，Python dict/null |
| sys_dict_data.extra | 已是 jsonb，NOT NULL，默认 `{}` | jsonb，无需重复迁移 |

- 调度 args 的 1 条字符串需要先解析成真正数组。单纯 `json::jsonb` 仍会得到 JSON 字符串，新调度器 `list(model.args)` 可能把它当字符序列传参。
- 迁移前验证所有待转换行，而不是仅依赖本次样本；保留 SQL NULL 与 JSON null 的语义。
- 操作日志这里只检查最近 200 条，未全表扫描；旧历史行是否含字符串/数组尚未确认。
- 日志列类型变更可能持有表锁，需要结合表大小和维护窗口评估，不在生产高峰直接转换。

### B4：本次没有可直接执行的迁移增量

`git diff --name-status e7670efd..799daec2 -- backend/alembic/versions` 无输出。

应用启动的 `create_all` 不会为已有表补列、重命名或转换类型。因此不能假定 `alembic upgrade head` 或启动初始化已经覆盖 B1–B3。

需要补充与生产当前 revision 对齐的迁移及明确的回滚策略，再做针对性验证。不要在生产运行 autogenerate、drop_all、重建库或初始化 SQL。

### B5：发布前备份/回滚条件未满足

- 在已检查的 `/www/backup/database/pgsql` 目录内，最新完整 fba 备份为 **2026-05-28**，约 519MB；不是本次发布前快照。
- `/var/backups/fba-monitoring-20261112` 是 Grafana/监控备份，不是业务数据库备份。
- `/www/backup/fba_test_archive_20261029.sql.gz` 是测试库归档，不能替代生产 fba 备份。
- 本次未验证其他备份系统/NAS/对象存储，不能据此断言整个平台没有更新备份。
- 必须创建本次发布前可恢复的生产库备份，记录时间、大小、校验与恢复验证；同时保存原源码版本、原锁、生产包清单、配置和 Supervisor 配置。
- 只回退 Git 或执行 `alembic downgrade -1` 不能自动解决结果编码、状态映射和新写入数据的兼容问题。

## 3. 其他需要安排的事项

### 移除代码生成器的用户影响

生产数据库仍有 **10 条启用的代码生成器相关菜单/权限记录**。新代码已移除该插件。

部署方案需禁用/清理对应菜单入口并说明功能下线，避免后台仍显示可点击但返回 404 的入口。本次没有修改菜单数据。

### 任务队列与重启窗口

- 根据生产配置推断实际 broker 为 RabbitMQ，vhost `fba_prod`；不是只看字段默认值 redis。
- 实际 vhost 采样：`fba`、`fba_celery` 各有 1 条 ready 消息，`celery` 为 0，采样 unacked 为 0。
- 这是瞬时队列计数，不代表没有执行中任务，也不能确认所有队列都由当前 worker 消费。
- 维护窗口中先停止继续派发，再确认 worker 消费范围和排空策略；不得直接 purge 队列或中断支付、文件同步等执行中任务。
- 在统一 `.venv` 中升级库可能影响尚在运行的进程，不能先覆盖依赖再把长任务风险留给统一重启。
- 依赖下载/同步和 DDL 的耗时未测，不承诺零停机或固定停机时长。

### 日志、监控与认证

- 服务 RUNNING 和匿名 401 仅说明当前进程与该保护入口可达，不代表所有业务健康。
- 各日志采样最后最多 128KiB、300 行：FastAPI 有 16 行 ERROR/Traceback/CRITICAL 匹配，worker/beat/Flower 为 0。匹配行数不是独立故障数，采样窗口也不一致。
- 后续类型采样只输出类名，发现 SendError 提及；未输出日志正文、敏感参数或完整堆栈，未对所有现有错误归因。
- 上线前后应对比现有错误基线，不能把既有错误都算成升级问题，也不能据此忽略新的数据库/导入错误。
- 保持原 TOKEN_SECRET_KEY、HS256 算法、Redis 会话数据和 `.env`，不清登录会话；未读取或输出秘钥内容。
- 四端登录、已有 access/refresh token、严格轮换、统一 401 字段、websocket 及实际会员/支付入口仍需发布后的受控冒烟。支付验证应使用查询/测试方式，不创建真实扣款。
- 当前生产 Supervisor 的 Flower 命令没有显式 `--read-only`，新仓库配置不会自动替换线上配置；若要启用只读，作为独立配置变更确认，不自动改账号/密码。

## 4. 放行清单与建议顺序

以下只是方案，**尚未执行，需单独授权**。

1. [ ] 补充 B1–B3 的迁移、数据预验证与回滚策略，审查 PostgreSQL 锁影响。
2. [ ] 只做相关最小测试：状态映射、JSON 字符串解包、任务后端编码/缺列及回滚兼容。既有未改代码的 107 项结论直接继承。
3. [ ] 在不连接生产 DB/broker 的 Linux/Python 3.12 环境验证目标依赖及启动；不让预演 worker 消费生产任务。
4. [ ] 完成本次发布前生产数据库、代码/锁/环境清单/配置备份及恢复确认。
5. [ ] 用户确认低峰维护窗口、可接受的短暂停机与任务排空/回滚标准。
6. [ ] 准备经批准的发布代码和依赖；按维护方案停止派发、排空任务、切换代码/环境、执行审核后的迁移。每个生产步骤单独执行并确认。
7. [ ] 启动并检查 API、worker、beat、Flower；完成最小业务冒烟与监控对比，异常即按预先审查的回滚方案处理。
8. [ ] 核对 23 个原启用调度的状态/参数及其执行情况，确认旧业务入口保留、代码生成器入口下线。

## 5. 可复用核查记录

- 本地代码/迁移对比：`git log -1`、`git diff e7670efd..799daec2 -- <相关 model>`、上述 migration diff。
- 生产 SSH MCP：Git head/branch/status、`sudo -n supervisorctl status`、`df -h`、`free -m`、Python/uv 版本、importlib.metadata 包版本。
- 生产只读 DB MCP：current_database/server_version/recovery、information_schema 列类型、Alembic revision；30 条调度的状态/JSON 类型聚合；最近 200 条日志 JSON 类型、100 条结果格式标记；代码生成器菜单计数。
- SSH 只读补查：备份文件元数据、Supervisor 配置允许字段、实际 RabbitMQ vhost 的队列计数、匿名 API 状态；日志只返回计数/类名。
- 首次 DB 查询误用 public schema 得到空结果，随后发现实际业务 schema 为 fba 并收紧查询。
- 首次 SSH 汇总因 ubuntu 无权列出 `/www/backup` 未输出汇总；后续只读 sudo 元数据查询成功，未修改权限、认证或环境。
- 本次自动化测试 **0 轮**，未重跑既有通过测试；新代码 Linux/真实服务启动与迁移验证均未执行。
- 本地原合并验证记录：`C:/Users/19396/AppData/Local/Temp/opencode/fba-v2-validation-summary.md`，107 个不同定向测试通过。
- 本次报告仅新增本文档，未更改业务代码、迁移、生产配置或用户已有未提交文件；报告未提交、未推送。
