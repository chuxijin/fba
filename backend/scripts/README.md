# backend/scripts 目录索引

**先看等级再看目录**：本目录 67 个代码文件里，真正高频/必需的只有 8 个，
其余是「按需重跑」的工具；一次性脚本已在使用后清理（见文末维护记录）。

> **执行约定**：以**仓库根目录**为工作目录，`uv run python backend/scripts/<目录>/<脚本>.py`。
> 少数脚本支持模块调用（`cd backend && uv run python -m scripts.<目录>.<脚本>`），见各表。

## 复用等级图例

| 等级 | 含义 | 处理原则 |
|---|---|---|
| 🔥 **高频 / CI 依赖** | 改它会影响 CI、前端 SDK 或每次提交 | 改动前先看调用方 |
| ★ **库** | 不是入口，被其它脚本或单测 `import` | **移动/改名必须同步所有调用方** |
| ♻️ **可复用** | 幂等或有参数，遇到同类需求直接跑 | 保留 |
| ⚠️ **一次性 / 战役工具** | 任务已完成，工具本身还能用 | 保留但别指望它开箱即用；同类需求优先写新脚本 |
| 💀 **已清理** | 输入文件已不存在 / 已被取代 / 已执行完 | 已删除，git 历史可查 |

## 目录结构

| 目录 | 用途 | 实际规模 |
|---|---|---|
| `dev/` | 开发工具链：CI 门禁、格式化、SDK 生成 | 6 个，🔒 别乱动 |
| `qbank/import/` | 题库数据导入 | 5 个，其中 `qbank_import_console.py` 是主力（99KB） |
| `qbank/export/` | 题库导出为 Excel | 4 个 |
| `qbank/audit/` | 题库审计、图片镜像、向量化 | 6 个 |
| `qbank/label/` | AI 知识点自动标注 | 6 个 |
| `paper/` | 题本 / 试卷 / 题卡生成 | 6 个，2 个是 ★库 |
| `seed/` | 菜单、角色、初始配置录入 | 20 个，**见 [`seed/README.md`](seed/README.md)** |
| `migration/` | 数据回填 | 2 个 |
| `diag/` | 诊断、冒烟、性能基准 | 6 个 |
| `cms/` | CMS 内容迁移 | 1 个 |
| `vocab_data/` | 词书数据 + 导入器 | 1 个脚本 + 3 个 zip |
| ~~`archive/`~~、~~`outputs/`~~、~~`logs/`~~ | 旧归档、脚本产物、运行日志 | 前两个已清理；日志与产物脚本重跑时会自动生成 |

## dev/ — 开发工具链 🔥

| 脚本 | 说明 | 调用方式 / 依赖 |
|---|---|---|
| `lint.sh` | prek 全量格式化检查 | `.github/workflows/lint.yml` 直接调用 |
| `quality.sh` | 完整质量门禁（ruff + bandit + pytest + mypy + radon），`fast`/`full`/`report` 三种模式 | `.github/workflows/quality.yml` 调用；本地被 `.gitignore` 忽略 |
| `format.sh` | `ruff format --preview` | `bash backend/scripts/dev/format.sh` |
| `export.sh` | `uv export` 生成 requirements.txt | `bash backend/scripts/dev/export.sh` |
| `dump_openapi.py` | 不启服务 dump OpenAPI JSON，驱动前端 SDK 生成 | `packages/api-sdk/SYNC.md` 流程第一步 |
| `cleanup_group_buy_test_schema.py` | 清理拼团并发测试遗留的 `gb_test_*` 临时 schema | 配合 `backend/app/payment/tests/test_group_buy_postgres.py` |

## qbank/import/ — 题库导入 ♻️

| 脚本 | 说明 | 等级 |
|---|---|---|
| `qbank_import_console.py` | **交互式导入控制台**，题库导入主力工具（2824 行），内嵌 XLSX/JSON 解析、去重、图片镜像 | 🔥♻️ |
| `qbank_import_saduck_shenlun.py` | 「傻豆」申论题库导入 | ♻️ |
| `import_gongkao_seed.py` | 公考申论 seed 导入（`enrich` 补解析 / `papers` 导整卷，默认 dry-run） | ♻️ |
| `import_gongkao_shizhen_content.py` | 公考时政内容导入 | ♻️ |
| `import_papers_to_v2.py` | 国考行测试卷按卷建库导入本地 V2，读 `outputs/*PAPER_GWY_XC_NAT*.xlsx` | ⚠️ 历史真题已入库；`outputs/` 已清空，要重导先用 `export_gwy_xc_papers.py` 导出 |

## qbank/export/ — 题库导出 ♻️

| 脚本 | 说明 | 等级 |
|---|---|---|
| `export_bank_to_excel.py` | 按 `--bank-id` / `--cat-id` 导出 V2 格式 XLSX | ♻️ |
| `export_gwy_xc_to_excel.py` | 国考行测导出为**单个** V2 XLSX（按章节分组） | ♻️ |
| `export_gwy_xc_papers.py` | 国考行测各年份试卷导出为**独立** XLSX（按卷分组） | ♻️ |
| `export_import_gwy_sl.py` | 国考申论「导出 → 导入 → 复制到业务目录」一条龙 | ⚠️ 固定年份区间的一次性链 |

## qbank/audit/ — 审计与媒体 ♻️

| 脚本 | 说明 | 等级 |
|---|---|---|
| `qbank_image_mirror.py` | **★库** 图片镜像到对象存储。被 `qbank_import_console` / `qbank_mirror_existing_images` / `qbank_import_saduck_shenlun` 共 3 处 import | ★ |
| `qbank_mirror_existing_images.py` | 存量题目图片批量镜像（依赖上者） | ♻️ |
| `qbank_vectorize_questions.py` | 题目全量向量化（断点续跑、限速）。`python -m scripts.qbank.audit.qbank_vectorize_questions` | ♻️ |
| `qbank_bank_code_audit.py` | 题库 code 规范审计，产出 CSV | ♻️ |
| `qbank_formula_image_audit.py` | 公式图片审计（产出 CSV 报告） | ⚠️ 2026-07 公式整治战役的审计端，问题再现时可直接跑 |
| `qbank_formula_image_replace.py` | 公式图片批量替换 | ⚠️ 同上，替换端 |

> `qbank/audit_practice_statistics.py`（在 `qbank/` 根）只读审计做题统计，不改数据，可复用。

## qbank/label/ — AI 标注 ♻️

| 脚本 | 说明 | 等级 |
|---|---|---|
| `batch_label_all_banks.py` | **批量打标主力**，内置 9 个题库配置、断点续跑、分块 SQL 生成，`--apply` 会动态加载 `seed/execute_sql_file.py` 落库 | ♻️ |
| `batch_label_all_history.py` | 2015-2025 考研政治历年真题全量标注 | ♻️ |
| `export_bank_label_data.py` | 按 `--revision-id` 从生产库导出打标数据包（`*_data.json`） | ♻️ |
| `build_phrase_map_tasks.py` | 构建「考点短语 → 官方节」章约束映射任务 | ♻️ |
| `benchmark_kaoyan_2026.py` | 决策模型 vs LLM 打标效果评测 | ♻️ |

## paper/ — 题本 / 试卷生成 ♻️

| 脚本 | 说明 | 等级 |
|---|---|---|
| `gongkao_question_generator.py` | **★库** 公考速算与资料分析题目生成引擎，被 `generate_all_50_days.py` import | ★ |
| `generate_spatial_cube_patterns.py` | **★库** 空间立方体图案资源生成，被 `publish_spatial_cube_patterns.py` 及 `backend/app/study_plan/tests/` 单测 import | ★ |
| `publish_spatial_cube_patterns.py` | 把生成的图案发布到对象存储 + 数据库 | ♻️ |
| `generate_exam_paper_template.py` | 考场真卷「封面 + 注意事项 + 正文」全流程 docx 生成 | ♻️ |
| `generate_all_50_days.py` | 批量生成 50 份行测速算题卡（docx + PDF），需本机 Word COM | ⚠️ 50 天特训包已交付 |
| `generate_full_comprehensive_pack.py` | 全套速算 + 资料分析题卡生成 | ⚠️ 同上 |

## migration/ — 回填 ⚠️

| 脚本 | 说明 | 等级 |
|---|---|---|
| `backfill_qbank_v2_knowledge_mastery.py` | 从历史作答回填知识点掌握度（幂等，迁移后执行） | ♻️ |
| `backfill_shenlun_projection.py` | 补做历史申论 Agent 成功运行的题库 V2 投影 | ⚠️ 一次性 |

## diag/ — 诊断 / 冒烟 / 基准 ♻️

| 脚本 | 说明 | 等级 |
|---|---|---|
| `bench_api.py` | API 响应时间批量检测（需传 JWT token） | ♻️ |
| `bench_qbank_scope.py` | qbank 学习领域接口性能对比（支持并发模拟） | ♻️ |
| `openlist_sync_diag.py` | OpenList 同步链路诊断（638 行） | ♻️ |
| `smoke_shenlun_agent.py` | 申论批改真实链路冒烟（开发环境） | ♻️ |
| `smoke_shenlun_coach.py` | 申论教练会话冒烟 | ♻️ |
| `inspect_shenlun_quota.py` | 查 Redis 里的申论配额计数与 TTL | ⚠️ 排障用，一次一查 |

## cms/ 与 vocab_data/

| 文件 | 说明 | 等级 |
|---|---|---|
| `cms/migrate_share_materials.py` | 旧 INVITE 分享素材幂等迁入 CMS，默认预览、`--apply` 写库 | ⚠️ 迁移已完成 |
| `vocab_data/vocab_import_kajweb.py` | 从 kajweb/dict JSONL zip 导入词书 | ♻️ |
| `vocab_data/{CET4,CET6,KaoYan}_3.zip` | 词书源数据（4.8MB），导入器输入 | 数据 |

## seed/ — 后台初始化

菜单、角色、初始配置录入，**详细清单见 [`seed/README.md`](seed/README.md)**。

## 产物目录（`.gitignore` 忽略，可随时删）

`outputs/`、`logs/` 已清空删除 —— 它们都是脚本跑出来的东西，重跑对应脚本会重新生成，不入库也不需要备份。

## 新增脚本放哪里

1. 先判断业务领域 → `qbank/` `paper/` `seed/` `migration/` `diag/`，或新建领域目录。
2. `qbank/` 内部按动作再分 `import/` `export/` `audit/` `label/`。
3. 若脚本被其它脚本 `import`（是「库」而非「入口」），在本表标 `★`，移动时同步改调用方。
4. 写完在本 README 对应表格补一行，注明**等级**。

---

## 维护记录

- **2026-10-11**：目录重建。58 个平铺脚本归入分类目录；删除与 `kaoyantu/extract_kaoyantu_from_burp.py`
  完全重复的根目录副本；同步修复 31 处路径锚点、5 处跨脚本导入，以及 CI / 文档 / `.gitignore` / 单测中的 10 余处引用。
- **2026-11-15 ~ 16**：全目录盘查与瘦身。254 个文件 / ~140MB → 97 个文件 / 9.0MB。
  - `seed/`：35 个入库文件 → 20 个，详见 `seed/README.md` 的清理记录。
  - 删除 `archive/`（5 个）：输入文件 `backend/output/gk_yuyan_2019_2026.md` 早已不存在，且被后续脚本取代。
  - 删除 `migrate_bot_stats_v2.py`、`migrate_practice_report.sql`（根目录遗留的一次性迁移，
    DDL 与 Alembic `e1f2a3b4c5d6` 重复）。
  - 删除 `qbank/label/batch_label_teacher_bank.py`：3 个题库配置是 `batch_label_all_banks.py`
    （9 个题库）的严格子集，功能已被完全覆盖。
  - 删除 `diag/test_hanyu_frequency.py`（单任务调试）、`vocab_data/inspect.py`（硬编码绝对路径的临时检查）。
  - 删除 `qbank/label/qbank_autolabel_knowledge_points.py`：编排逻辑已迁入
    `backend/app/question_bank_v2/service/ai_label_service.py`，不再需要脚本副本对照。
  - 清理 `__pycache__`（9 个目录 / 40 个 pyc）、`logs/`（36 个日志）。
  - `outputs/` 整目录删除（119.3MB / 116 个文件）：国考真题 xlsx、2 个 56.9MB 全库导出、
    工具报告 json 全部可由 `qbank/export/` 与 `dev/` 重跑生成；剩余 9 个手工整理 xlsx
    （词库、考研真题、考研兔抓包）内容均已入库，一并删除。
  - 最终：87 个文件 / 7.2MB，其中代码 67 个。
