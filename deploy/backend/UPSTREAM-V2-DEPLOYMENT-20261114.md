# FBA v2 发布尝试：备份超时，已恢复旧服务

> 历史记录：本文仅描述首次中止的发布尝试，不代表当前生产状态。用户授权继续后，2026-11-14 已成功上线 `89a811e4`，详见 [最终成功部署记录](UPSTREAM-V2-DEPLOYMENT-SUCCESS-20261114.md)。以下保留首次尝试原始结论。

执行窗口：服务器本地 2026-11-14 凌晨（UTC 2026-11-13）；最终恢复记录 UTC `16:11:32`。

## 最终状态

**未完成生产升级。** 生产仍运行原版本，四个 FBA 服务均已恢复 RUNNING，匿名保护 API 返回 HTTP 401。没有拉取/切换生产代码，没有同步/升级生产依赖，没有执行迁移、修改菜单或清理缓存/消息。

| 项目 | 状态 |
| --- | --- |
| 本地及 origin/dev、origin/master | `89a811e44fecea8fea113d07d68429e27c9fec35`，已包含 v2 迁移及兼容修复 |
| 服务器源码 | 仍为 `e7670efd15191a934bddc30040e463384122be4a` |
| 数据库 revision | 仍为 `b4c5d6e7f8a9` |
| 新 status / children 列 | 未添加 |
| 原启用调度 / 代码生成器菜单 | 23 / 10，与检查基线一致 |
| 生产 .env | 与本次配置备份 SHA256 一致，未改动 |
| FastAPI / worker / beat / Flower | 均已恢复 RUNNING |

**远程 master 已领先生产。不要单独 git pull / uv sync / restart，以为本次已部署完成；仍须完整发布流程。**

## 已完成

- 开发修复提交 `89a811e4`；dev 和 master fast-forward，并通过 `git push --atomic origin dev master` 发布。主工作区原有 28 个修改/缺失/未跟踪保护路径在合回前后状态和哈希一致，未暂存用户文档。
- 全表 JSON 类型只读检查：30 条调度 args 中 29 个 JSON null、1 个解包后 array 的字符串；kwargs 全部 JSON null；操作日志 args 为 object 1797 / JSON null 2098。没有发现新增形状阻塞。
- 找到 `/www/server/pgsql/bin` 的 PostgreSQL 16.10 客户端，数据库约 2929MB；本地 postgres 管理身份可用。
- 配置、锁和包清单备份保存于受限目录 `/var/backups/fba-v2-release-20261113`，目录权限 0700。未输出密码或 token。
- 原源码归档 `original-source.tar`：47,083,520 字节，SHA256 `0136766d88c835ccb6458e0bf049d15bc68e97f38665d5a705937d483387fbef`。
- 原 `.venv` 不压缩副本 `original-venv` 完成：核对 32,358 个路径的类型/大小/模式/链接，以及 261 份包元数据和 pyvenv.cfg 内容哈希，无差异。不是第二套安装环境，没有重装包。
- 轻量 AMQP 检查确认当前 worker 只消费 `celery`，active/reserved/scheduled 均为 0。停止 beat/API 后再次确认排空，随后逐项正常停止 worker/Flower。旧的其他队列消息保留，未 purge。

## 失败与停止边界

1. 首次加载业务 Celery 应用的检查超出 30s，改为不加载业务模块的轻量 AMQP 元数据检查后成功。未因此扩大业务测试范围。
2. `.venv` gzip 归档超出 120s，确认相应归档进程已不在后，改用不压缩目录副本并做完整性核对。失败压缩文件原样保留，不认可为备份。
3. 停机后的新生产库备份使用：

   ```text
   sudo -n -u postgres /www/server/pgsql/bin/pg_dump -p 8100 -d fba -Fc -Z 1 --lock-wait-timeout=5s
   ```

   标准输出写入受限目录 `production-fba.dump`。内部限定 240s，外层 SSH 限定 300s。备份未在 240s 内完成，退出 1；当时部分文件为 640,073,728 字节。

4. 部分 dump **无有效完整性/恢复证明，不可恢复生产**。没有再次执行相同备份，没有在失败条件下继续安装依赖、迁移或上线。
5. 备份失败后逐项恢复原 API、worker、Flower，核对原源码 hash、配置 hash、数据库 revision/列/计数及匿名 API 401，再启动原 beat。最终四个服务均 RUNNING。

## 验证记录与后续

- 本轮不重跑已通过的 13 个部署准备用例及原 107 个上游合并用例；没有启动全仓 lint/typecheck/build。
- 本轮验证是生产运维状态、备份/目录完整性和恢复原服务可达性；Linux/Python 3.12 目标依赖和启动验证因发布中止尚未执行，不能声称目标版本已上线或可用。
- 服务器原始记录：`release-state.json`、`venv-backup-record.json`、`pg-dump-record.json`、`pg-dump.log`、`installed-packages.json`，均在上述受限备份目录。备份未执行恢复验证。
- 本地保护证据：临时目录 `fba-v2-release-original-worktree-before.json` / `after.json`，原目录哈希与状态一致。
- 该报告是本地新增文件，尚未提交；代码提交已推送，与报告状态分开。

下次建议在旧服务仍运行时先完成一致性数据库备份、隔离恢复验证与完整回滚材料，再进入较短的停机切换窗口。2.9GB 全库备份/恢复须允许更长、明确的执行时限；本次 240s 不足。保留失败产物供核查，未经授权不清理目录。仍需核对预发布快照之后的业务写入与灾难恢复的数据对账边界。
