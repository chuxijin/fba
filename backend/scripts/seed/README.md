# backend/scripts/seed — 后台初始化脚本

菜单、角色、初始配置的录入脚本。**除特别标注外全部幂等**，可重复执行；写库脚本默认 `dry-run`，
需要显式加 `--write` / `--execute` 才真正落库。

执行约定：以**仓库根目录**为工作目录，`uv run python backend/scripts/seed/<脚本>.py`，
或用模块方式 `cd backend && uv run python -m scripts.seed.<脚本>`。

## 现役脚本

### 菜单录入（幂等，`WHERE NOT EXISTS`）

| 脚本 | 说明 |
|---|---|
| `insert_feishu_sheets_menu.py` | 「我的网盘 / 飞书表导出」菜单 |
| `insert_qbank_ai_autolabel_menu.py` | 「AI 自动标注」菜单（自动探测 `sys_menu` 所在 schema） |
| `insert_question_generation_menu.py` | 「题目生成」菜单 |
| `insert_study_handbook_menu.py` | 「学习手册」菜单 |
| `insert_study_plan_menu.py` | 「学习规划」菜单 |
| `remove_ai_autolabel_menu.py` | 下架已并入知识库标注页的「AI 自动标注」旧菜单（只删 type=1 页面菜单，保留 type=2 权限点） |

### 学习规划

| 脚本 | 说明 |
|---|---|
| `bind_study_plan_roles.py` | **★库** 创建学习规划角色并绑定菜单权限，被 `prepare_study_plan_e2e.py` import |
| `prepare_study_plan_e2e.py` | 准备真实账号端到端联调数据（依赖上者） |
| `instantiate_plan_for_user.py` | 为指定用户实例化一份学习规划模板 |

### 挑战模块分类

| 脚本 | 说明 |
|---|---|
| `configure_data_analysis_first_level.py` | 配置「资料分析」一级分类，被 `backend/app/challenge/DESIGN.md` 引用 |
| `configure_data_analysis_second_level.py` | 配置「资料分析」二级分类，同上 |

### 内容 / 供应商初始化

| 脚本 | 说明 |
|---|---|
| `import_sensitive_words.py` | 导入 Sensitive-lexicon 精选敏感词到 dev 库 |
| `seed_decision_model_provider.py` | 补一个已连通但缺 key 的决策模型供应商（type=11），原地补 key |
| `seed_runanytime_provider.py` | 补 RunAnyTime 对话模型供应商，API Key 从 `RUNANYTIME_API_KEY` 环境变量读取 |

### 考研知识体系

| 脚本 | 说明 |
|---|---|
| `apply_kaoyan_knowledge_system.py` | 新建「考研政治」知识体系版本 + 知识点树，默认 dry-run |
| `expand_kaoyan_knowledge_tree.py` | 展开为 52 章 / 153 节完整树，支持 `--dump-sql` / `--write`。`--dump-sql` 会在本目录生成 `step1_chapters.sql` / `step2_sections.sql` / `step3_path.sql`（按需重跑，跑完可删） |
| `fix_kaoyan_domain_category.py` | 把知识体系的 `domain_category_id` 从 104 挂回 id=1，默认 dry-run |
| `20261017_expand_kaoyan_politics_tree.sql` | 上一行的 `--dump-sql` 产物，留作落库记录，可由脚本重新生成 |

### MyDrive 文件同步

| 脚本 | 说明 |
|---|---|
| `configure_kaoyan_ebook_sync.py` | 幂等配置 27 考研「无水印电子书」同步：建夸克分享空间（`cf704c2d1e9f`）+ 英语/数学/政治 3 条 `incremental` 配置。默认 dry-run，`--apply` 写入；已存在配置只校正路径/规则/cron，不动 `is_enabled` 与 `last_synced_at`，新建配置默认停用 |
| `configure_kaoyan_public_course_sync.py` | 把「公共课程资料」拆成按老师目录粒度的配置：实时读取分享 `a91e2f926bcd` 各科第一层目录（政治/英语/数学，含 `00.会陆续增加课程` 等资料目录），每条一条配置，cron 从 01:10 起每条间隔 5 分钟错峰。默认 dry-run，`--apply` 写入、`--enable` 直接启用；`--disable-subject-configs` 同时停用旧科目级配置 71/72/73 |
| `configure_kaoyan_sync_rules.py` | 维护「考研」规则集（`rule_set_id=2`）的排除规则，当前含 `*讲义资料*`、`*冲刺押题小程序*`（夸克分享方插在 19 个政治老师目录里的引流目录）。规则被电子书/公共课/专业课全部同步配置共用；overwrite 下只作用于配置根目录的直接子项，且不删除目标侧同名项 |

### 工具与数据

| 文件 | 说明 |
|---|---|
| `execute_sql_file.py` | **★库** 通过 asyncpg 执行 SQL 文件（dev / prod）。被 `scripts/qbank/label/batch_label_all_banks.py --apply` 按路径动态加载，**不要移动或删除** |
| `study_exam_categories.json` | 备考分类参照表（名称 / 层级 / 本地编码分组），见 `backend/app/question_bank_v2/docs/study-goal.md`。不自动写库 |

## data/ — 本地工作目录（已被 `.gitignore` 忽略）

`data/` 不进 git，是打标 / 导入流程的**输入件 + 已落库产物**，换机器就没了，不要当依赖。
中间件（逐批次 `*_map_*.json` / `*_task_*.md` / `.bak`、各题库 `*_data.json` 导出件、
`*_results_cache.json` 断点缓存、`--dump-sql` 分块 SQL）已于 2026-11-15 清理，
需要时按下面「怎么重新生成」一行条指令重跑即可。

| 文件 | 说明 |
|---|---|
| `benchmark_data_2026.json` | 2026 官方大纲章节映射，`scripts/qbank/label/*` 的公共依赖，**不要删** |
| `all_history_papers.json` | 历年真题汇总，`batch_label_all_history.py` 依赖，**不要删** |
| `kaoyan_politics_tree.json` | 考研政治知识点树源数据，`expand_kaoyan_knowledge_tree.py` 依赖，**不要删** |
| `labeling/*_labels.sql` / `*_labels.json` | 各题库 AI 打标已落库的最终产物（与生产库一致），留作追溯 |
| `labeling/xingce_tree_*` / `xingce_label_rules.md` | 行测知识点树 v1 的设计、审计与规则，打标口径的唯一依据 |

### 怎么重新生成被清理的东西

| 需要什么 | 怎么生成 |
|---|---|
| 某题库的 `*_data.json` | `uv run python -m scripts.qbank.label.export_bank_label_data --revision-id <id> --bank-name <名> --out <题库>_data.json` |
| 打标结果 / 分块 SQL | `batch_label_all_banks.py`（会重新调用 AI，产出 `*_results_cache.json` 与 `apply_*_chunk*.sql`） |
| `benchmark_result_2026.json` | `benchmark_kaoyan_2026.py` |
| `step1_chapters.sql` 等 | `expand_kaoyan_knowledge_tree.py --dump-sql` |

## 清理记录

- **2026-11-15**：目录瘦身。35 个入库文件 → 20 个 + 本 README，本地 122.9MB / 2172 文件 → 1.6MB / 19 文件。
  - 删除 15 个已完成的一次性文件：`audit_mappings.py`、`check_dev_db.py`、`investigate_dev_questions.py`、
    `verify_dev_sample.py`（均硬编码 `C:\Users\...\.gemini\antigravity\mcp_config.json`）、
    `generate_dev_knowledge_sql.py`（输入是已不存在的临时 `output.txt`）、
    `sync_dev_knowledge_system.py`、`sync_dev_questions.py`（dev 库一次性同步）、
    `prepare_extra_banks_data.py`（已被 `scripts/qbank/label/export_bank_label_data.py` 取代）、
    `split_step2.py`（文件切分器）、`switch_env.py`（**内含硬编码生产库口令，一并移除**）、
    `step1_chapters.sql`、`step2_sections.sql`、`step2_partA.sql`、`step2_partB.sql`、`step3_path.sql`
    （`expand_kaoyan_knowledge_tree.py --dump-sql` 的旧产物，`step2_partA/B` 是当年为绕开单文件体积上限
    手工切分的分片；需要时重跑 `--dump-sql` 即可再生成）。
  - `data/` 清掉全部中间件：1952 个打标批次件（`*_map_*.json` / `*_task_*.md` / `*.bak`）、
    9 个 `*_data.json` 导出件、9 个 `*_results_cache.json` 断点缓存、`benchmark_result_2026.json`、
    `sync_dev_knowledge_system.sql`、各批次 `*_review.md` / `*_meta.json` / pilot 与 phrase 批次件。
    只留 3 个公共输入件 + 已落库的 `*_labels.*` + 行测树设计与规则。
