# Python 教学平台 — 程序员说明手册

> 文档版本：v1.4.5 ｜ 适用代码库：TeachingSpace（2026-12）
> 读者：平台开发与维护工程师

## 目录

1. [架构总览](#1-架构总览)
2. [技术栈](#2-技术栈)
3. [目录结构](#3-目录结构)
4. [开发环境搭建](#4-开发环境搭建)
5. [配置参考（环境变量全表）](#5-配置参考环境变量全表)
6. [核心系统设计](#6-核心系统设计)
   - 6.1 代码执行安全（沙箱）
   - 6.2 AI 系统（多模型 / 工具调用 / 成本控制）
   - 6.3 Notebook 素材解析
   - 6.4 考试系统
   - 6.5 异步任务（Celery）
   - 6.6 视频生成管线
7. [管理命令参考](#7-管理命令参考)
8. [测试](#8-测试)
9. [部署](#9-部署)
10. [开发规范](#10-开发规范)
11. [已知限制与路线图](#11-已知限制与路线图)

---

## 1. 架构总览

Django 5 单体应用，`apps/` 下按业务域拆分 10 个模块：

```
accounts      认证与角色（自定义 User、StudentProfile）
learning      学习课堂（Course→Chapter→Lesson→Cell + 版本快照 + 进度）
training      训练课堂（Exercise/Hint/Submission + 自动判分）
examination   考试课堂（多态题目、限时尝试、判分、证书）
chat          AI 助手（会话 + 工具调用）
ai_agents     AI 智能体（基类 + 4 个 Agent + 生成命令 + 成本跟踪）
code_runner   代码执行沙箱（subprocess / Docker 双后端）
core          共享工具（notebook 解析器）
video_generator  Manim 视频校验与渲染
```

关键设计原则：

1. **学生代码永不进入 Django 进程**——所有执行走隔离沙箱（见 6.1）。
2. **AI 多模型可插拔**——所有 AI 调用经 `apps/ai_agents/ai_config.py` 统一路由（见 6.2）。
3. **素材单一来源**——ClassLib notebook 的解析只有一份实现 `apps/core/notebook_parser.py`，管理命令、聊天工具、Claude Code skill 共用。
4. **关键内容人工审核**——AI 生成的考试一律保存为草稿；简答题无 AI 时保持待评阅。

## 2. 技术栈

| 层 | 选型 |
|----|------|
| Web | Django 5.2 + Bootstrap 5 + Alpine.js |
| 前端增强 | Marked.js（+DOMPurify 消毒）、KaTeX、SortableJS、Prism |
| 数据库 | SQLite（开发）/ PostgreSQL（生产） |
| 代码执行 | 子进程沙箱（默认）/ Docker 容器（`CODE_EXECUTION_BACKEND=docker`）/ 可选 RestrictedPython 编译加固 |
| AI | Anthropic SDK（兼容多 provider：Claude / DeepSeek / 自定义代理） |
| 异步 | Celery + Redis（开发默认 eager 内联，无需 broker） |
| 视频 | Manim Community（CLI 子进程渲染）+ FFmpeg |
| PDF | reportlab（STSong-Light CID 中文字体，无需字体文件） |
| 测试 | pytest + pytest-cov（865 个测试，核心模块覆盖率 ≥80% CI 门禁，当前 85%） |

## 3. 目录结构

```
teaching_space/
├── config/                 # settings(base/dev/prod)、urls、celery、wsgi/asgi
├── apps/                   # 业务应用（见架构总览）
│   ├── code_runner/        #   executor.py(调度) + sandbox_runner.py(沙箱进程入口,单一来源)
│   ├── core/               #   notebook_parser.py（纯标准库,无 Django 依赖）
│   └── …                  #   各 app: models/views/urls/tests/tasks/management/commands/
├── templates/              # Django 模板（按 app 分目录）
├── static/                 # 静态资源（当前多为 CDN 引入）
├── media/                  # 上传与生成产物（images/videos/certificates/…）
├── docker/sandbox/         # 代码执行沙箱镜像（Dockerfile）
├── docs/                   # 本手册与用户手册
├── ClassLib/               # 教学素材 notebook（AI 助手与解析器的数据源）
├── conftest.py + pytest.ini # pytest 配置
└── manage.py
```

## 4. 开发环境搭建

```bash
# 1. Python 3.11+（本项目在 3.13 上开发验证；requirements.txt 已按 3.13 兼容锁定）
# 2. 虚拟环境
python -m venv venv
venv\Scripts\activate            # Windows
source venv/bin/activate        # Linux/macOS

# 3. 依赖
pip install -r requirements.txt

# 4. 环境变量：复制 .env.example 为 .env 并填写（见第 5 节）

# 5. 数据库
python manage.py migrate --settings=config.settings.development

# 6. 运行
python manage.py runserver --settings=config.settings.development

# 7. 测试
python -m pytest
```

依赖说明：

- `gunicorn` 是 **Linux-only**，不写入 requirements.txt——生产服务器上单独 `pip install gunicorn==21.2.0`；
- `RestrictedPython` 是可选加固（装上自动生效）；Python 3.13 需用 8.x（7.0 因沙箱逃逸漏洞被 PyPI 下架）；
- `manim` 渲染还需要 **FFmpeg 可执行文件在 PATH 中**（pip 不提供）；Windows 可 `winget install ffmpeg` 或使用 Anaconda；
- 应用启动**不依赖 celery**（`config/__init__.py` 对导入做了降级处理）；但训练判分的异步队列需要 celery 包。

可选组件：

```bash
# Docker 沙箱（完整 OS 级隔离）
docker build -f docker/sandbox/Dockerfile -t teaching-space-sandbox .
# 然后在 .env 设 CODE_EXECUTION_BACKEND=docker

# Celery worker（生产异步判分；开发无需）
celery -A config worker -l info --pool=solo   # Windows
celery -A config worker -l info               # Linux
```

## 5. 配置参考（环境变量全表）

设置通过 python-decouple 从 `.env` 读取（`--settings=config.settings.development|production`）。

**优先级规则（重要，T31）**：`系统环境变量 > .env 文件 > 默认值`。宿主环境（如 Claude Code harness）可能注入 `AI_MODEL`/`ANTHROPIC_*` 等变量覆盖 `.env`——应用专属设置请用 `AI_ACTIVE_MODEL`（最高优先级，见 5.2），或在启动终端中 `Remove-Item Env:变量名` 清除。修改 `.env` 后必须重启服务才生效。

### 5.1 核心

| 变量 | 默认 | 说明 |
|------|------|------|
| `SECRET_KEY` | — | **production 强制要求真实值**（占位符直接启动失败） |
| `DEBUG` | True | production 强制 False |
| `ALLOWED_HOSTS` | localhost,127.0.0.1 | 逗号分隔 |
| `DB_ENGINE/NAME/USER/PASSWORD/HOST/PORT` | sqlite3（dev） | production 使用 PostgreSQL 且全部必填 |

### 5.2 AI（多模型）

| 变量 | 默认 | 说明 |
|------|------|------|
| `AI_PROVIDER` | anthropic | 激活的模型供应商：`anthropic` / `deepseek` |
| `AI_MODEL` | （空） | 覆盖当前供应商的模型名（如 `deepseek-reasoner`） |
| `ANTHROPIC_API_KEY` | — | Claude/代理密钥 |
| `ANTHROPIC_MODEL` | claude-sonnet-4-5-20250929 | Anthropic 模型名 |
| `ANTHROPIC_BASE_URL` | — | 自定义 Anthropic 兼容代理端点 |
| `deepseek_Api` | — | **DeepSeek 密钥（注意变量名大小写）** |
| `DEEPSEEK_BASE_URL` | https://api.deepseek.com/anthropic | DeepSeek 的 Anthropic 兼容端点 |
| `DEEPSEEK_MODEL` | deepseek-flash | DeepSeek 模型名（deepseek-flash / deepseek-chat / deepseek-reasoner） |
| `AI_MAX_TOKENS` | 4096 | 单次请求上限 |
| `AI_TEMPERATURE` | 0.7 | 生成温度 |
| `AI_CACHE_ENABLED` | True | 相同 prompt+model 24h 内命中缓存 |
| `AI_COST_LIMIT_DAILY` | 50.00 | 每日成本上限（USD，0 表示不限）；按 `AI_COST_INPUT/OUTPUT_PER_MTOK`（默认 3/15）估算 |
| `AI_SKILL_PARAMS` | （空） | **Skill 参数化可调机制**：JSON 对象按 skill 名分组覆盖默认旋钮（见下） |
| `doubao_pic` | — | **豆包（火山方舟 Ark）生图 + 生视频密钥**——默认文生图/文生视频后端共用（注意小写变量名，与 `deepseek_Api` 同惯例） |
| `DOUBAO_IMAGE_BASE_URL` | https://ark.cn-beijing.volces.com/api/v3 | Ark 生图接口基础地址 |
| `DOUBAO_IMAGE_MODEL` | doubao-seedream-5-0-pro-260628 | Seedream 模型 id（旋钮/设置页未指定时的兜底） |
| `DOUBAO_VIDEO_BASE_URL` | https://ark.cn-beijing.volces.com/api/v3 | Ark 生视频接口基础地址 |
| `DOUBAO_VIDEO_MODEL` | doubao-seedance-2-5-260628 | Seedance 模型 id（旋钮/设置页未指定时的兜底） |

**模型路由分层**（低→高，每层逐调用读取，改后即时生效）：

| 解析点 | 优先级（高→低） |
|--------|----------------|
| 聊天 / 全局默认 `ai_config.model_name()` | `ai_models['default']`（DB）→ `AI_ACTIVE_MODEL` → `AI_MODEL` → 供应商默认模型 |
| `HarnessCore.role_model('planner'\|'worker'\|'grader')` | `ai_models[<角色>]`（DB）→ `AI_MODEL_ROLES` → `AI_<ROLE>_MODEL` → `model_name()` |
| 生图后端 | `ai_models['image_backend']`（DB）→ image_generation 旋钮 `backend`（分层见下；默认 `doubao_seedream`） |
| 生图模型 | `ai_models['image']`（DB）→ 旋钮 `model`（默认 `doubao-seedream-5-0-pro-260628`） |
| 生视频后端 | `ai_models['video_backend']`（DB）→ video_generation 旋钮 `backend`（默认 `doubao_seedance`） |
| 生视频模型 | `ai_models['video']`（DB）→ 旋钮 `model`（默认 `doubao-seedance-2-5-260628`） |
| 供应商 / 密钥 / base_url | 仅 env（**永不进 DB**） |

**切换模型示例**：`.env` 中设 `AI_PROVIDER=deepseek` 并确保环境变量 `deepseek_Api` 存在——聊天助手、全部 Agent、作文评分自动跟随，无需改代码。添加新供应商：在 `config/settings/base.py` 的 `AI_PROVIDERS` 注册表增加条目即可。

**Skill 参数化可调机制**（harness 架构的调节旋钮）：所有 Skill 的温度/max_tokens/上限/验证开关
集中在 `apps/ai_agents/skill_config.py` 的 `DEFAULTS`，三层叠加（低→高）：

1. 代码默认值（skill_config.py）→ 2. `AI_SKILL_PARAMS` 设置（.env JSON，按 skill 名分组）→
3. 单旋钮环境变量 `AI_SKILL_<SKILL名大写>_<键名大写>`（如 `AI_SKILL_EXAM_GENERATION_TEMPERATURE=0.6`）。

```bash
# 例：考试出题更发散、上限 20 题、去重更严格
AI_SKILL_PARAMS={"exam_generation": {"temperature": 0.5, "max_questions": 20, "dedup_threshold": 0.9}}
# 或单旋钮：AI_SKILL_EXAM_GENERATION_TEMPERATURE=0.6（优先级最高，容器/任务级微调用）
```

现有旋钮组：`exam_generation`（plan/worker 温度与 token、`max_questions`、`validate_code`、
`dedup_enabled`/`dedup_threshold`）、`exercise_generation`（温度/token、`max_fix_attempts`、
`validate_code`、去重）、`course_design`（大纲/单元格/深度内容三档温度与 token、
`outline_batch_size` 每批章节数、`outline_repair_attempts` 不合格重问次数、
`min_lessons_per_chapter`/`max_lessons_per_chapter` 每章单元数自动范围、`max_lessons`、
`max_cells_per_lesson`）、`knowledge_extraction`（温度/token、`max_points_per_chapter`、
`chapter_char_cap`、去重）、`image_generation`（温度/token/`max_fix_attempts`/`render_timeout`
+ `backend`/`model`/`size`/`watermark`）、`video_generation`（温度/token/`max_fix_attempts`/
`render_quality`/`render_timeout`/`default_duration` + `backend`/`model`/`resolution`/`ratio`/
`seedance_duration`/`watermark`/`seedance_timeout`）。**考题/习题批量生成的去重**：逐题请求注入
「已生成题目」负面示例 + 生成后 SequenceMatcher 相似度过滤（默认阈值 0.85），两层防线解决
"同一道题出五六遍"。

**设置页（/accounts/settings）是第四层，优先级最高**：`ai_skill_params:<name>` PlatformSetting
写库后覆盖上面三层。其中 `course_design` 渲染为**结构化表单**（上述常用旋钮逐个 number input，
`apps/accounts/views.py` 的 `_COURSE_DESIGN_STRUCTURED`/`_COURSE_DESIGN_FIELD_META` 定义键与
范围）+ 可折叠「高级 JSON」覆盖层——保存时以当前生效值打底，结构化字段逐个 clamp 覆盖，
高级 JSON 最后 `update()` 胜出；该组留空（既无 `cd_*` 也无 JSON）则存 `{}` 回到默认值。
其余 skill 组仍是 JSON 文本域。

**模型选择卡（ai_models）**：设置页的「模型选择」卡写入 PlatformSetting `ai_models`
（dict，键 default/planner/worker/grader/image/image_backend），由
`ai_config.ai_models_override()` 在每次调用时读取（仿 skill_params 的 DB 防御层，DB 故障返回
`{}` 路由照常）。存储语义是**整存整替、只收非空字段**：表单每次提交全部字段，merge 无意义；
留空 = 该字段回退 env/默认（`ai_models_override` 过滤空串），全空 = 存 `{}` 复位。设置页
`set_platform_setting` 写库即删全表缓存（5 分钟 TTL），POST→redirect→GET 同周期即时生效；
多进程部署各 worker 最多滞后一个 TTL（与既有 skill 参数行为一致）。供应商/密钥/base_url
永不进 DB——`_clients` 缓存键 `(model, base_url)` 因此无需失效逻辑。

**大纲生成的分批与校验**（2026-09-18 修复静默空大纲）：`CourseSkill._outline` 按
`outline_batch_size`（默认 3）把「第 N-M 章」拆成多次 planner 请求（单次响应不再被输出预算截断），
`_normalize_outline` 容错包装对象/裸数组/抢救出的单章对象；批次内章节须满足
`min_lessons_per_chapter <= 单元数 <= max_lessons_per_chapter`（`lessons_per_chapter=N` 时
区间退化为 `[N, N]`），不合格批次带「上次回答不可用」提示重问 `outline_repair_attempts` 次。
**批次回填与跨批一致性**：planner 是推理模型，思考会占掉部分输出预算，某批少回几章是常态——
`while len(outline) < chapter_count` 按缺口继续追问，每轮把已设计章节标题清单交给模型
（`_outline_batch(..., designed=[...])`）；批次返回**先剔除重复章节再按 count 截断**，所以模型
重列整份大纲时新章节不会被切掉；一轮毫无新增即 `break`（有界，不会空转），最终不足只记
`outline short` warning。`max_lessons` 是**纯内容预算**（只决定多少单元生成单元格），不参与
章节/单元裁剪——它曾经让「要 10 章」静默变 8 章。
全部批次结束后仍无章节则抛错。`design_course_outline_task` 只把**数据库真实计数**写入状态，
0 章发布 `error`（此前发布 `done/chapters:0`，前端因此无限刷新）。

**ClassLib 接地来源**：`find_related_sections(query, source_notebook=None)` 的
`source_notebook` 传入 `Course.classlib_source`（显示路径，如
`Python基础程序设计/第一课_基本数据结构.ipynb`；空 = 全库自动匹配）。解析走
`_resolve_notebook` 白名单（裸文件名唯一匹配 / 分类路径），失败仅记 warning 并回退全扫描，
绝不抛错。三个调用点都带上它：大纲（`design_course_outline_task`）、单元内容
（`generate_lesson_cells_task`，经 `lesson.chapter.course`）、知识点兜底
（`extract_knowledge_points_task`，章节文本 <200 字符时）。

### 5.3 执行与任务

| 变量 | 默认 | 说明 |
|------|------|------|
| `CODE_EXECUTION_BACKEND` | subprocess | `docker` 时启用完整隔离（需已构建沙箱镜像） |
| `SANDBOX_DOCKER_IMAGE` | teaching-space-sandbox | 沙箱镜像名 |
| `REDIS_URL` | redis://localhost:6379/0 | Celery broker |
| `CELERY_ALWAYS_EAGER` | =DEBUG | True 时任务内联执行（无需 Redis） |

### 5.4 视频

| 变量 | 默认 | 说明 |
|------|------|------|
| `MANIM_OUTPUT_DIR` | media/videos | 渲染输出目录 |
| `MANIM_QUALITY` | medium | 默认画质（low/medium/high/production） |

其余：`EMAIL_*`（邮件）、`SENTRY_DSN`（production 可选）。

## 6. 核心系统设计

### 6.1 代码执行安全（沙箱）

**单一 runner**：`apps/code_runner/sandbox_runner.py` 是沙箱执行唯一实现（stdlib-only）。协议：父进程把 JSON 请求写 stdin（`{mode, code, test_cases?, stdin_input?, max_output_length}`），runner 执行后向 stdout 写 `__SANDBOX_RESULT__<json>`——学生输出全部封装在 JSON 内，不接触进程 stdout。

**双重隔离后端**（`executor.py` 调度）：

| 后端 | 机制 | 隔离级别 |
|------|------|---------|
| `subprocess`（默认） | `python -I` 子进程 + 硬超时 kill | 与 Django 进程隔离；同一 OS 用户 |
| `docker` | 同一 runner 装入容器：`--network none`、128m 内存、0.5 CPU、pids-limit 64、只读 rootfs、`cap-drop ALL`、非 root 用户 | 完整 OS 级隔离 |

**沙箱内三层防护**：
1. **builtins 白名单**：无 `__import__`（仅 math/random/json 等白名单模块）、无 `open/eval/exec/compile`、无 `type/getattr/dir` 等自省函数；
2. **AST 检查**：禁止 `_` 前缀属性访问（封堵 `().__class__.__mro__` gadget 链）；
3. **可选 RestrictedPython**：安装后 runner 自动启用编译期限制（requirements.txt 已含，Dockerfile 留了安装开关）。

**超时**：父进程 `subprocess.run(timeout=N)`，超时即 kill 并抛 `TimeoutError`（判分方据此标记 timeout 状态）。

**判分格式**（`execute_with_tests` 返回键：`status/total_tests/passed_tests/failed_tests/test_results/execution_time/error/output/message`）：
- stdin/stdout 型：`{'input': '…', 'expected_output': '…'}`；
- 函数型：`{'input': 'add(2, 3)', 'expected': 5}`（按首个用例的键探测，**同一练习不要混用两种格式**）。

**修改安全策略的唯一入口**是 `sandbox_runner.py`——subprocess 与 Docker 镜像（COPY 该文件）自动同步；改后需重新 `docker build`。

### 6.2 AI 系统（Harness / 多模型 / 工具调用 / 成本控制）

```
HarnessCore（apps/ai_agents/harness.py —— 所有 AI 调用的唯一通道）
 ├── 角色→模型路由：planner(推理规划) / worker(内容生成) / grader(评分校验)
 │     配置：AI_PLANNER_MODEL / AI_WORKER_MODEL / AI_GRADER_MODEL（留空=provider 默认）
 ├── 每角色回退链：AI_FALLBACK_MODELS（主模型失败自动切换，HarnessError.last_text 供降级）
 └── 推理模型兼容内置：temperature 拒绝重试 / ThinkingBlock 跳过 /
     思考耗尽预算重试 / _extract_json 容错 / 每次调用审计入库

Skills 层（apps/ai_agents/skills/ —— AI 落地的生产管道，DB-free、可测）
 ├── CourseSkill：大纲(planner) → 逐单元两阶段内容(worker) → Markdown 降级
 ├── ExerciseSkill：生成(worker) → 沙箱验证 → 反馈修复循环(≤2) → 返回验证状态
 └── ExamSkill：题型分布(planner) → 逐题(worker) → 代码题沙箱验证

BaseAgent（薄适配层，API 不变 + role 参数）
 ├── LearningAgent（两阶段内容）│ TrainingAgent（生成/修改+验证）
 ├── ExaminationAgent（生成/修改+作文评分）│ CourseDesignAgent（大纲/章节规划）
 └── ChatAIService（工具调用循环）+ notebook_tools（素材工具）
```

**约定**：
- **新 AI 能力优先写成 Skill**（管道：生成→验证→落库由调用方执行）；单次调用直接走 `HarnessCore.call(role=...)`，不要裸建 anthropic client。
- AI 生成的**考题必须草稿发布**；生成/修改的内容以**沙箱验证为准**（`validate_exercise`）。
- 工具结果内容是不可信数据——只做截断回传，绝不执行。
- 角色选择：结构/规划用 `planner`，批量内容用 `worker`，评分类用 `grader`——推理模型对长提示不稳定，长内容一律两阶段（见 6.8）。

**文生图双后端**（2026-09-22）：`ImageSkill.run` 依后端分流——`doubao_seedream`
（默认）：`apps/ai_agents/image_backends.py`（纯 stdlib urllib，零新依赖）直连火山方舟 Ark
`POST {base}/api/v3/images/generations`（`Authorization: Bearer <doubao_pic>`，响应
`data[0].url` / `b64_json` 都支持；Ark 的 url **仅 24 小时有效**，必须即时下载落盘到
`media/images/ai/<ts>_<sha256前16位>.png`）；`manim`：原「AI 脚本 + 本地静帧渲染」路径。
**回退规则**：缺密钥、HTTP/网络错误、响应异常 → warning 后自动走 Manim 路径，后端自身
**永不抛异常**（返回 `{'success': False, 'error'}` 契约）。图片单元格端点门槛放宽为
「文本模型密钥 或 `doubao_pic` 任一」（`_cell_image_ai_guard`），后端/模型由设置页
`ai_models` 或 image_generation 旋钮 `backend`/`model`/`size`/`watermark` 控制。
注意：生图是**同步请求**（Seedream 5-30s + 下载，timeout 120s），反向代理的网关超时
需大于该值；`rate_limit('cell_ai_image')` 默认 200/h（2026-12-03 起 AI 生成类统一放宽，
自备 token 场景下成本由每日上限兜底；管理员可在参数设置页按端点覆盖）。

**文生视频双后端**（2026-09-23）：`VideoSkill.run` 依后端分流，默认 `doubao_seedance`
——`apps/ai_agents/video_backends.py`（同样纯 stdlib urllib）直连 Ark 的**任务式**接口：

1. `POST {base}/api/v3/contents/generations/tasks`（`Authorization: Bearer <doubao_pic>`，
   body `{"model", "content": [{"type": "text", "text": 提示词}], "resolution", "ratio",
   "duration", "watermark"}`）→ `{"id": "cgt-…"}`；
2. 轮询 `GET …/tasks/{id}`（间隔 5s）：`queued`/`running` 继续，`succeeded` 取
   `content.video_url`，`failed`/`cancelled` 取 `error.message` 报错；
3. 成功即下载落盘 `media/videos/ai/<ts>_<sha256前16位>.mp4`（`.mov` 保留扩展名）——Ark 的
   url **仅 24 小时有效**，且 Seedance 2.5 限 100 次下载，必须即时转存。

`manim` 后端保留原「AI 脚本 + 本地渲染」。**回退规则**：缺密钥、HTTP/网络错误、响应异常、
轮询超时 → warning 后自动回退 Manim，后端永不抛异常。轮询预算 `seedance_timeout`（默认
300s）同时以**墙上时钟与轮询次数**双重设限（时钟被冻结也不会空转）。

**与生图的关键差异**：视频生成本来就是异步的——`cell_ai_video` 只把任务排进 Celery
（`generate_cell_video_task`），Seedance 分支在该任务内完成「提交→轮询→下载→写 cell +
建 `Video(source_type='doubao_seedance')` + 缓存状态」，前端沿用既有 `video-status` 轮询，
**零前端改动**；开发环境（eager）下请求会阻塞到生成结束（与 Manim 渲染同量级）。视频单元格
端点门槛放宽为「文本模型密钥 或 `doubao_pic` 任一」（`_cell_video_ai_guard`）；后端/模型由
设置页 `ai_models` 或 video_generation 旋钮 `backend`/`model`/`resolution`/`ratio`/
`seedance_duration`/`watermark`/`seedance_timeout` 控制。学生页沿用 HTML5 `<video>` 播放器
（`source_type` 非 youtube/vimeo 即走直链分支），无需改动。

### 6.2.1 接口限流（rate_limit 注册表）

`apps/core/rate_limit.py::rate_limit` 装饰器做按用户滑动窗口限流（缓存计数）。**默认值单一来源**
`ENDPOINT_DEFAULTS`（2026-12-03 收口，此前装饰器与设置页各持一份且设置页只覆盖 9/17 个端点）：

- **平台资源类**（保持严格）：`exercise_submit` 10 次/分钟、`kernel_execute` 60 次/5 分钟；
- **AI 生成类**（统一放宽为 200 次/小时）：`lesson_ai_generate`、`chapter_ai_plan`、
  `exam_ai_generate`、`kp_extract`、`cell_ai_text/code/image/video`、`exercise_ai_draft/modify`、
  `question_ai_modify/grade`、`exam_ai_grade_all`、`exam_questions_bulk_ai_modify`、
  `exam_describe`——教师自备 token 按次付费，平台不再人为卡 20 次/小时；真实成本由
  `AI_COST_LIMIT_DAILY`（BaseAgent 层）兜底。
- 优先级：**设置页 DB 覆盖（`PlatformSetting` 键 `rate:<prefix>`，值
  `{"limit", "window_seconds"}`）> 装饰器显式参数 > 注册表默认 > 兜底 20/h**。设置页
  「全局参数 → 请求限流」列出**全部** 21 个端点（次数 + 窗口秒；含 `course_ai_description`/`course_ai_cover`/
  `cell_ai_manim`/`cell_manim_render`），双空输入 = 删除覆盖回退默认
  （旧版把空输入存成 limit=1，2026-12-03 修复），修改立即生效（缓存键
  `rate:<prefix>:<user_id>`，窗口 TTL）。
- 计数按端点独立：逐单元格生成（cell_ai_*）与整单元生成（lesson_ai_generate）互不占用。

### 6.3 Notebook 素材解析

`apps/core/notebook_parser.py`（纯标准库，无 Django 依赖）是 ClassLib 素材解析的唯一实现，按后缀分发（`parse_material`）：

- **`.ipynb`** → `parse_notebook`（原有路径，行为不变）；
- **`.ppt.slides.txt`** → `parse_slides_txt`（2026-12-01 起）：PPT 课件的文本伴侣文件，由 `scripts/convert_classlib_ppts.ps1`（Windows + PowerPoint COM，一次性转换，幂等）生成——每页幻灯片成一个 Section（number=页码），备注追加进单元格，空页/符号页打噪音标。**`ClassLib/<分类>/<课件>.ppt` + 同名 `.ppt.slides.txt`** 即成对生效：聊天工具可列出/读取/接地，建课表单素材下拉可选（展示名为 `<分类>/<课件>.ppt`，例如 `钢结构/01.ppt`），`find_related_sections` 支持指定 PPT 为课程素材来源；无伴侣文件的 PPT 不可见（不会误选）。
- **`.docx`** → `parse_outline_docx`（2026-12-03 起）：课程教学大纲（如 `ClassLib/工程软件及应用/A252018_2024工程软件及应用大纲2020版本_拔尖班.docx`）——纯标准库 zipfile+ElementTree 解析 `word/document.xml`，按大纲自身标题行分节（`2.课程教学内容及要求` / `3.课内实践教学内容及要求` / `4.学时分配` / `课程思政教学设计` / `6.考核方式及成绩评定` / `7.课程改革标识简要说明` / `8.课程知识图谱`），产出 `OutlineDoc`：meta（课程名称/编号/学分/学时/先修/教材，兼容原文件「议教材」缺字）、goals+毕业要求支撑表、teaching（每行一章：内容/预期/方式/学时/目标）、practice、hours_table、ideology、assessment、reform、知识图谱（结构形式→设计软件/设计原则/设计特点条目，落款行自动排除）。**大纲是建课总纲**：章节骨架/学时/目标取自大纲，单元内容再接地 notebook/PPT（大纲定骨架、素材定血肉）。
- **目录约定（2026-09-17 起）**：`ClassLib/<分类>/<素材>`——同一课程系列归入一个分类子目录（Python 七课在 `Python基础程序设计/`，土木课件在 `混凝土基本原理/`、`混凝土结构/`、`钢结构/`，土木大纲在 `工程软件及应用/`）；新增素材按类别新建子目录。所有扫描器（`notebook_tools._iter_classlib_notebooks`、`ai_service.get_available_resources`）递归遍历，工具展示名携带分类前缀（如 `Python基础程序设计/第一课_基本数据结构.ipynb`）；裸文件名仍可唯一匹配解析，`../` 穿越依旧被白名单拦截。
- 结构识别：`第X章`（支持中文数字）→ 章节；`X.Y 标题` → 课程单元边界；`X.Y.Z` → 小节；
- 噪音打标：LaTeX 符号表、粘贴的插件 README、`!pip` 单元格、目录链接、空单元格、`###` 残留——`--format cells` 默认剔除；
- CLI 四格式：`digest`（AI 友好结构摘要）/ `json` / `sections` / `cells`（可直接入 Cell 表）。CLI 接受 `.ipynb`、`.ppt.slides.txt` 与 `.docx` 三种输入（大纲仅支持 `digest`/`json`）。

消费方：`import_notebook` / `load_notebook_data` 命令、聊天工具 `get_notebook_section`、Claude Code skill `.claude/skills/notebook-reader/`（notebook/PPT 素材）与 `.claude/skills/outline-reader/`（教学大纲→建课总纲，供 AI 编程助手按大纲生成课程）。修改解析器即同步影响各方。

**新建课程文件上传（2026-12-03 起）**：建课表单支持上传素材并按类型自动建课（应用内版本的三个 skill 流程），实现在 `apps/learning/material_import.py`：

- 类型分发（`detect_kind`）：`.docx` 大纲 → **outline 流程**（教学内容表每行 → 一个 Chapter 骨架，标题取「内容：」后首句，全文入 description；无 Lesson，内容由「AI 生成本章」补齐）；`.ipynb` 讲义 → **notebook 流程**（第X章 → Chapter、X.Y 节 → Lesson、单元格直接入库，噪音剔除，全部草稿状态）；`.ppt/.pptx` 课件 → **slides 流程**（`convert_classlib_ppts.ps1 -InputFile` 单文件转换 PowerPoint COM，或直接上传 `.ppt.slides.txt` 文本伴侣；按 第X章 / X.Y 标题分组建单元，标题页内容入「导论」/新单元首格）。
- 落盘与记录：`media/uploads/materials/<时间戳>_<安全文件名>`（20MB 上限、`get_valid_filename` 防穿越）；`Course.uploaded_material`（learning 0007）记 media 相对路径；标题/简介为空时从素材回填（大纲取「课程名称」与目标首段）。
- 接地链贯通：`course_source(course)` 优先级 ClassLib 钉选 → `upload:<path>` → 全库自动匹配；`find_related_sections` 接受 upload 来源（路径越界拒绝），大纲经 `OutlineDoc.to_sections()` 把教学行合成为伪节参与同一套匹配打分——AI 生成大纲/单元/知识点时零特判接地于上传素材。
- 素材建课优先于 AI 大纲设计（上传文件则跳过 ai_design）；解析失败不建课并给出原因。

### 6.3.1 知识点库（KnowledgePoint 管道）

课程内容的**结构化索引**——习题与考题生成的地基（用户反馈 2026-09-17）：

- **模型**：`apps/learning/models.py::KnowledgePoint`（course FK CASCADE / chapter SET_NULL / title / description / difficulty / order；`unique_together (course, title)`）；`Exercise.knowledge_points`（training 0002）与 `Question.knowledge_points`（examination 0003）M2M；`Exam.course` 可选 FK 让整卷生成有知识点可依。
- **提炼管道**：`extract_knowledge_points_task`（learning/tasks.py，状态键 `kp_extract_status:<id>`）按章节调用 `KnowledgeSkill.extract`；**接地链** = 单元文本单元格 →（文本 <200 字符时）`find_related_sections` ClassLib 素材 → **无素材时显式自主模式**（模型通识出点，绝不因缺素材失败）；合并入库时 `is_near_duplicate` 去重，逐条内层 `transaction.atomic()` 防 IntegrityError 毒化。
- **按知识点生成**：`ExamSkill.run(..., knowledge_points=...)` 轮转分派（`index % len`，先覆盖全部知识点再重复）并在每题 prompt 注入「Target knowledge point」；`generate_exercises` 逐知识点出题。**一题一知识点 = 机理级去重**，相似度过滤降级为兜底。
- **人工审核闭环**：教师工作台「知识点库」卡片（提炼/轮询/增删改）；考试管理页题目带知识点徽标、题目编辑可改绑；习题表单多选绑定。
- 文本相似度统一入口：`apps/ai_agents/skills/text_similarity.py`（考题/习题/知识点合并去重共用，`title` 或 `text` 键均可）。

### 6.4 考试系统

- **服务端计时**：`StudentExam.remaining_seconds()` 基于 `start_time` 计算；`save_answer` 超时拒绝，`TakeExamView` 下发的剩余时间来自服务端（刷新不清零）。
- **原子提交**：`submit_exam` 整体 `transaction.atomic()` + `select_for_update()`——双击不重复判分，判分异常回滚不留"已提交未计分"的锁死状态。
- **多态题目**：`Question.get_specific_question()` 用显式 accessor 映射（曾因 `getattr` 拼写错误导致判断题整体失效——**新增题型时同步维护该映射与四个 OneToOne 的 prefetch 列表**）。
- **判分**：选择/判断 `auto_grade()`；编程题沙箱执行测试用例；简答题有 AI 时自动评分，否则 `needs_review` 人工评阅（后台评阅后 `calculate_score()` 需手动重算——当前由管理员操作触发）。
- **证书**：`certificate_download` 惰性生成 PDF（reportlab + STSong-Light CID 字体，中文无需字体文件）；验证码 32 位；公开验证页按码查询。生成流程：先建记录拿验证码（PDF 内嵌）→ 再生成文件。
- **考题 QKV 索引（v4 Phase 1）**：`QuestionIndex`（examination 0005）一题一行——AI 提取的唯一查询面。**索引非数据源**：信号三通道同步（`Question.post_save` / kp `m2m_changed` / `ExamAnswer.post_save`），`rebuild_question_index` 命令可随时全量重建。抽题统一走 `apps/examination/question_bank.py`（`query_questions` / `find_duplicates` / `near_duplicates` / `index_digest`），过滤用真实列与 M2M join，**不要对 `kp_ids` JSON 快照做数据库查询**（后端差异）。规划全貌见 `docs/QUESTION_BANK_PLAN.md`。
- **题库生命周期（v4 Phase 2-4）**：`Question.exam` 可空——题库题 = exam NULL + `source_question` 出处链；`promote_to_bank`（指纹幂等）/ `use_in_exam`（卷内克隆，深拷贝题型行）是两个唯一写路径；**生成管道**（`generate_exam_questions_task`）= 先取 `bank_candidate_text` 注入 ExamSkill（Skill 保持 DB-free）→ 生成后 `fingerprint_exists_in_course` 同课程机械去重；教师题库页 `/examination/bank/`（看板 + QKV 筛选 + 入库/克隆端点）。注意：克隆**不要**走 `save_generated_questions`（难度硬编码 medium）。

### 6.5 异步任务（Celery）

- `config/celery.py` + `config/__init__.py`（经典接线）。**autodiscover 在 worker 信号中执行**（任务模块导入 Django 模型，必须在 `django.setup()` 之后）——不要改成在 celery.py 顶层 autodiscover。
- 开发默认 `CELERY_TASK_ALWAYS_EAGER=True`：`delay()` 内联执行、无需 Redis；生产置 False 后训练判分走后台（提交返回 `running` 状态）。
- 无 Celery 安装时 `apps/training/tasks.py` 自动降级为同步调用，应用不中断。
- 新增异步任务：放在已安装 app 的 `tasks.py`，用 `@shared_task`。
- **重试策略（2.3）**：AI 生成类任务（课程大纲/单元生成/整卷生成）`bind=True, max_retries=2`，
  失败时 `self.retry(exc, countdown=5·2^n)`（5s→10s，封顶 120s）；视频渲染仅对超时重试一次
  （脚本错误是确定性的，不重试）。**eager 模式无 broker，Retry 异常会穿透到调用视图**——
  任务内必须用 `self.request.is_eager` 守卫（见 `apps/learning/tasks.py` / `apps/examination/tasks.py`
  的既有实现），eager 下直接发布 error 状态并吞掉异常；最终失败状态写入 cache 供前端轮询。
- 任务进度发布约定：`lesson_gen_status:<id>` / `course_design_status:<id>` /
  `exam_gen_status:<id>`，状态 `running | retrying | done | error`，TTL 1 小时。

### 6.6 视频生成管线

```
VideoAgent.generate_video_script()  # AI 生成脚本（围栏正则提取,不动字符串内反引号）
  → script_validator.validate_script()   # AST:禁 import/调用、必须 Scene 子类、长度上限
  → manim_engine.render_script()         # manim CLI 子进程 + 超时 + 归档 MANIM_OUTPUT_DIR
  → Video 记录（lesson/cell 关联、manim_script、generation_status）
```

渲染是重操作，始终在子进程进行并强制超时；输出 mp4 按 `场景名_时间戳` 归档。校验失败**直接拒绝渲染**并保留脚本供人工审查。

**Manim 动画单元格（2026-12-03，用户指示「自定义场景 AI 生成程序 / 自定义贴入程序」）**：新单元格类型 `manim`（`Cell.CELL_TYPES` + `apps/learning/cell_handlers/manim_cell.py`，data = `script`/`prompt`/`url`/`caption`）。工作流：

- **自写/粘贴程序**：编辑面板 CodeMirror 直接编辑 `cellData.script`（`x-codemirror` 指令已通用化——把编辑内容写回**表达式命名的属性**，而非硬编码 `cellData.source`；这是 2026-12-04 修复「程序编辑丢失」的根因点）；
- **AI 生成/修改程序**（`cell-ai-manim` 端点）：`VideoSkill.generate_script(instruction, existing)`——`existing` 为空按描述生成新脚本；非空按指令修改返回完整新脚本；校验器 + 修复循环沿用；
- **渲染**（`cell-manim-render` / `cell-manim-status`）：服务端先验脚本 → `render_cell_manim_task`（本地 Manim + FFmpeg，**不消耗 AI 密钥**）→ 回填 `cell.data.url` + Video 记录 + 站内通知；编辑器面板/视图模式/学生页三处播放；
- 指令文本 `cellData.prompt` 随单元格保存（生成后可继续改文本再生成——修订路径）。

### 6.7 Jupyter 内核会话（学习课堂）

学习课堂的代码单元格运行在**真实 ipykernel 会话**上（`apps/learning/jupyter_kernel.py`）：

- 每个 (user, lesson) 一个长生命周期内核：**变量跨单元格持久**、富输出（stream/execute_result/display_data/error）、In[n] 执行计数、matplotlib 内联图；**科学计算栈**（numpy/matplotlib/pandas）随 requirements.txt 与 `docker/kernel/Dockerfile` 同版本维护（本地 dev 内核与生产镜像能力一致，ClassLib 第七课等科学计算 notebook 可直接运行）；
- 生命周期：空闲 `JUPYTER_KERNEL_IDLE_TIMEOUT`（默认 15 分钟）回收、`JUPYTER_MAX_KERNELS`（默认 20）LRU 淘汰、`restart` 端点清空变量；
- 超时语义：`JUPYTER_EXECUTE_TIMEOUT`（默认 15 秒）→ interrupt 保留会话；**Windows 下 ipykernel 中断不可靠**，3 秒未恢复自动重启内核并告知（跨平台兜底已在实现中）；
- 双后端：`local`（ipykernel 子进程，**仅限开发**——完整 Python 权限）与 `docker`（`teaching-space-kernel` 镜像：五个 ZMQ 端口仅发布到 127.0.0.1、内存/CPU/PID 受限、cap-drop ALL、非 root）；
- **安全边界（有意为之）**：学习内核是完整 Python（与 Colab 同类产品一致），容器负责隔离宿主；容器网络出口未阻断（学员可 pip install 等），宿主与局域网不受影响。**判分路径（训练/考试）仍走 6.1 的严格沙箱**——两条执行链的安全模型不要混用；
- 输出截断：文本 ≤50KB、二进制 ≤5MB；前端只通过 `textContent` 插入内核文本，HTML 输出过 DOMPurify；
- 内核镜像含 numpy/matplotlib/pandas；构建：`docker build -f docker/kernel/Dockerfile -t teaching-space-kernel .`

### 6.8 AI 辅助课程设计（教师工作台流程）

```
【创建时】教师创建课程（勾选 AI 辅助；章节数 / 每章单元数 / 素材来源三参数）
  → design_course_outline_task（learning/tasks.py，缓存键 course_design_status:<id>）
      → CourseSkill().run(..., lessons_per_chapter=N)   # 分批 planner 求大纲（JSON）
          ↑ 接地：notebook_tools.find_related_sections(
                    主题, source_notebook=course.classlib_source or None)
            —— 指定来源时只扫该 notebook；空则扫 ClassLib 全库
            （按标题/关键词匹配相关小节，注入提示词）
  → 创建 Chapters + Lessons（全部草稿、无单元格）
  → 大纲确认页（instructor/outline.html）：徽标显示素材来源；空大纲给重试按钮
      重试端点 POST /learning/api/courses/<id>/ai-design/（course_design_retry）

【日常使用】课程详情页（教师工作区）每个章节都有「AI 生成本章」：
  ├─ 本章无课程单元 → CourseDesignAgent.design_chapter_lessons()
  │                    AI 先规划单元列表（编号继承章节，素材自动接地）
  └─ 本章有课程单元 → 逐单元调用 instructor_lesson_generate：
       LearningAgent.generate_lesson_content()   # 两阶段生成（见下）
       → 重建该单元 Cells（先清后建，重复生成幂等）
  单元级另有「AI 生成/重新生成」按钮 + 单元格数徽标
```

> `CourseDesignAgent` 只负责「AI 生成本章」的单元规划（其单元数区间硬编码 2-4）；课程级大纲
> 走 `CourseSkill`，两者的每章单元数控制相互独立。

**两阶段内容生成**（`LearningAgent.generate_lesson_content`，针对推理模型设计）：

1. **结构请求**（小响应、低思考预算）：返回 `{"cells": [{"type", "title"}]}`（6-10 格，max_tokens=800）；
2. **逐格内容请求**：每个单元格一次短请求（max_tokens=1200，代码格自动剥离围栏）——短提示下推理模型（deepseek-flash 等）输出稳定；
3. **降级链**：结构请求失败但有文本 → 按 ``` 围栏把 Markdown 切分为单元格；完全无文本 → 再发一次纯 Markdown 请求（`_generate_plain_lesson`）；单个单元格失败不影响其余格。

- 无 AI 密钥时自动回退手动流程（创建空课程 + 提示）；
- 生成调用经过 `BaseAgent` 统一管道（成本记录/日限额/缓存）；
- 新增 AI 能力遵循同样模式：Agent 类 + 视图内懒导入 + 无密钥降级 + mock 测试（参见 `apps/learning/tests.py::AICourseDesignFlowTests`）。

### 6.8.1 笔记本编辑器进阶（2026-12-03/04：拆分合并 / 指令式单元格 AI / 课程设置 AI）

**单元格拆分与合并**（用户指示）：

- 合并 `POST /learning/api/cells/merge/`（`cell_ids` ≥2、同单元、**相邻**）：文本+文本 → Markdown 拼接；代码+代码 → 源码拼接（输出重置）；混合 → 文本单元格（代码包入 ```python 围栏）；图片/视频拒绝；首格保留其余删除、顺序重编号（先删后降序/升序更新避免唯一约束碰撞）、合并前存版本快照；
- 拆分 `POST /learning/api/cells/<pk>/split/`（`position` 字符位，回退到行边界）：左半留在原格、右半成新格（后继顺移）；两侧必须都有内容；代码格输出重置；原内容入版本历史；
- 前端：工具栏「合并」复选框 + 浮动合并条；编辑面板「光标处拆分」（CodeMirror 视图实例挂 `el._cmView` 供读取光标）。

**指令式单元格 AI**（用户反馈「生成内容偏离小节内容」）：文本/代码单元格的 AI 输入框语义从「主题」变为「**指令**」：

- 端点 `cell-ai-text` / `cell-ai-code`：`instruction`（兼容旧 `topic` 字段）+ `current`（编辑器未保存内容，优先于 DB）；有内容 → `TextSkill.revise` / `CodeSkill.revise`（返回**完整**更新后内容，非补丁）；空单元格 → `run`（按指令围绕小节主题新写）；空指令 → 400；
- 小节上下文 `_cell_ai_context(cell)`：课程/章节/小节标题 + **前面单元格内容**（最近 4 个 ≤1500 字符，要求连贯不重复）+ 素材接地（`course_source` 选源，`find_related_sections` 支持 `upload:` 上传素材）。

**课程设置（简介与封面）+ AI 辅助**（用户指示）：

- 编辑 `POST /learning/instructor/course/<slug>/edit/`（multipart）：标题/难度/预计学时/简介/封面（≤5MB、可移除）；仅课程教师/管理员；保存即失效课程列表缓存；
- AI 生成简介 `…/ai-description/`：`CourseSkill.describe()` 基于课程**真实结构**（`_course_meta_context` 章节+单元摘要）+ 素材接地 + 可选教师指令——提示词要求只反映结构内内容、不得虚构；
- AI 生成封面 `…/ai-cover/`：复用 `ImageSkill`（Seedream 直出 / Manim 静帧回退），生成图复制进 `course_thumbnails/` 并直接设为封面；仅需文本密钥或 `doubao_pic` 其一。

### 6.9 v3 功能模块（学生闭环 / 教师工具链，2026-12 全部收口）

v3（OPTIMIZATION_PLAN T33-T51）新增的独立模块，均遵循「纯查询层 / 纯函数 + DB 免迁移（可免则免）+ 归属校验 + 坏输入不抛异常」的既有模式：

| 模块 | 位置 | 职责与关键决策 |
|------|------|----------------|
| 站内通知 | `apps/core/notifications.py`（唯一写入口）+ `accounts.Notification` | 五个 AI 任务完成/失败写通知带跳转链接；`notify_task(None, …)` 无收件人时 no-op，写失败只 warning 永不抛异常 |
| 错题本 | `apps/training/wrong_book.py` | 练习最新未通过（后做对自动清除）+ 考试错题（`is_correct=False`；未评分不入）；归档存 `User.preferences['wrong_book_archived']` 免迁移；T46 复习链接 = 知识点→章节→首个已发布单元 |
| 按知识点分析 | `apps/examination/kp_analysis.py` | 一次交卷的已判分作答按知识点聚合正确率，pending 不入比率，最弱优先；学生结果页与教师评阅台同源调用 |
| 前置关系 | `learning.KnowledgePoint.prerequisites`（M2M self）+ `models.prereq_would_cycle` | `PrereqSkill`（planner）只建议不落库；全部写路径（apply 端点/kp_update）先过环守卫——**循环依赖在服务器上不可能存在** |
| 题目质量评估 | `apps/ai_agents/skills/question_grader.py`（grader 角色）+ `Question.quality_*` | 0-100 分 + 优/良/需修改 + 问题/建议；整卷任务逐题跳过失败 |
| 难度校准 | `apps/examination/views.py::_calibration` + `question_difficulty_adopt` | 样本 ≥20 才提示（`CALIBRATION_MIN_SAMPLE`）；建议恒为**相邻难度档位**（极端档位不重复建议）；**人工确认制**——系统从不自动改难度 |
| 考试表单体验 | `apps/examination/exam_describe.py` + `exam_describe`/`exam_course_kp_info` 端点 | 标题→说明补全（worker 一次调用，坏响应返回空串）；课程→知识点计数 + 预览链接（跨教师 404，staff 任意） |
| 批量操作 | `examination.tasks.bulk_modify_questions_task` + 两个批量删除端点 | 批量 AI 修改逐题跳过失败、代码题仍沙箱验证、分值变更统一 `recompute_exam_scores`；删除端点**先 count 再 delete**（`QuerySet.delete()` 返回值含级联行，勿直接上报） |
| 聚合搜索 | `learning.views.instructor_search` | 六类内容各限 5 条、仅本人、`?q=` 空返回空组 |
| 模板过滤器 | `apps/examination/templatetags/exam_filters.py::stat_get` | 模板无法按下标取 dict——按 id 取统计/校准数据的统一入口 |

**申报书对齐批次新增模块（T62-T74，2026-12）**：

| 模块 | 位置 | 职责与关键决策 |
|------|------|----------------|
| 按角色凭证 | `apps/core/credentials_db.py` | 六类模型各自 token：文本角色（default/planner/worker/grader）各有 api_key+base_url，image/video 各有 token；解析链 = 用户角色 → 用户默认 → env → 管理员角色 → 管理员默认；`AICredentialMiddleware` + 8 个 Celery 任务 `set_ai_user(owner)` 传播当前用户（ContextVar）；harness 客户端缓存键含解析后 api_key——密钥不跨用户串用 |
| 自适应推荐 | `apps/training/recommender.py` | 「前置已满足 + 未掌握 + 有可操作资源」的推荐（重做错题/去练习/去学习），最弱优先；规则文案无 AI 依赖；错题集复用 wrong_book 的最新提交规则 |
| 学情报告 | `apps/training/learning_report.py` | 每课程聚合：掌握度分布、错题统计、练习/考试概览、薄弱诊断 + 纠正建议（规则文案） |
| 班级学情 | `apps/training/classroom.py` | 学生×知识点掌握度矩阵（≤12 列热力表）、按掌握率排序、预警名单（<30%）；仅课程管理者计算 |
| 路径图布局 | `apps/training/path_layout.py` | **方法注册表**：`chapter_tree`（默认：每章一列树形、前置箭头可跨列、未分章归组）与 `level`（前置层级 DAG）——新归类方法（分类树/随机森林）只需注册布局函数，模板零改动 |
| 知识点行为统计 | `apps/training/kp_stats.py` + `KnowledgePointStats`（training 0003） | 三记录点全部 F() 原子累加：打开单元→章节知识点点开+1；心跳→时长按章节知识点均摊（余数给首个）；判分完成→训练+1（通过时成果+1）；仅已选课学生入库 |
| 工程案例 | `apps/learning/models.py::EngineeringCase`（learning 0006） | 背景/操作步骤 JSON/图纸 JSON/动画 URL/知识点绑定；`generate_case_animation_task`（Seedance 直出或 Manim 回退 → `ai_animation_url`）；草稿课程案例对学生 404；聊天助手 digest 纳入案例清单 |
| 实验数据导出 | `apps/training/management/commands/export_teaching_data.py` | students/submissions/attempts 三 CSV，默认 SHA1 脱敏（--no-anonymize 可关），教师不入学生行 |

**约定备忘**：练习/考试列表的「按课程分组」统一用 `F('course_id').asc(nulls_last=True)`（SQLite 的 NULL 默认排最前，必须显式 `nulls_last`）；分组头用 `{% ifchanged %}` 渲染，勿在模板里做每行查询。

## 7. 管理命令参考

所有命令加 `--settings=config.settings.development`（生产用 production）。

| 命令 | 用途 |
|------|------|
| `create_instructor --username X [--password] [--make-superuser]` | 开通教师账号（唯一正规渠道，学生注册固定为 student） |
| `generate_lesson "主题" [--difficulty] [--course] [--notebook 名] [--section 1.2] [--publish]` | AI 生成课程单元（可接地真实素材），默认草稿 |
| `generate_exercises --topic X --count N [--course slug]` | AI 生成练习+测试用例+提示 |
| `generate_exam --course slug --question-count N` | AI 生成考试（**草稿**，后台审核发布） |
| `generate_video_script "主题" [--render] [--quality] [--lesson id]` | AI 生成/可选渲染 Manim 视频脚本 |
| `test_ai_agents` | AI 连通性检查（显示 provider/模型，1 token 探测） |
| `batch_generate_content --course-id N` | 课程批量生成练习+考试草稿 |
| `import_notebook <文件> [--course-name]` | 按 `X.Y` 小节拆分为多课程单元导入（幂等） |
| `load_notebook_data [--notebook 名]` | 整本导入为单课程单元（幂等） |
| `load_additional_content` / `load_sample_exercises` / `load_sample_exams` | 示例内容种子数据 |
| `export_notebook --lesson-id N [--format json\|md] [--output 文件]` | 导出课程单元 |

## 8. 测试

```bash
python -m pytest -q -m "not slow"   # 全量快速测试（865 个，无密钥/无外部服务）
python -m pytest                    # 含 slow 套件（真实 Manim 渲染，约数分钟）
python -m pytest apps/chat          # 单 app
python manage.py test apps.chat --settings=config.settings.development  # 备选通道
```

- 配置在 `pytest.ini` + 根 `conftest.py`（`django.setup()`；pytest-django 安装后自动增强）。
- 覆盖重点（新增功能必须补测试）：
  - `code_runner`：沙箱逃逸尝试（os 导入/gadget 链/open）、超时、双判分模式、返回键契约；
  - `training`：判分正确性、防刷（重复提交不加分）、提示扣分一致性；
  - `examination`：判断题 accessor、证书下载/验证/复用/未通过拒绝；
  - `accounts`：注册越权、开放重定向；`learning`：单元格重排唯一约束、权限、版本恢复；
  - `ai_agents`：provider 路由、成本上限；`chat`：工具循环（mock 客户端）、错误脱敏；`video_generator`：校验器 + 真实渲染（输出隔离到临时目录，不污染 media/）。
- 注意：Docker 沙箱路径依赖本机 Docker 与镜像，未纳入自动化测试；改动 runner 后除跑测试外，还应手动复验 docker 模式（见 6.1 验证清单）。

## 9. 部署

1. **服务器准备**：Python 3.11+、PostgreSQL、Redis（生产异步）、Docker（启用 docker 沙箱时）。
2. **构建沙箱镜像**：`docker build -f docker/sandbox/Dockerfile -t teaching-space-sandbox .`
3. **配置**：`.env` 按第 5 节全表填写；production 强制要求真实 `SECRET_KEY`。
4. **入口**：`wsgi/asgi` 默认指向 `config.settings.production`；启动前自动创建 `logs/`。
5. **静态文件**：WhiteNoise（CompressedManifestStaticFilesStorage）——`collectstatic` 后由 WSGI 直接服务。
6. **Worker**：`celery -A config worker -l info`（supervisor/systemd 托管）——**任务发现在主进程 `worker_init`**（评审 P1-6：此前延迟到 worker_process_init 使主进程注册表为空，生产 worker 丢弃全部任务；`config/celery.py::_autodiscover` 按 INSTALLED_APPS 显式发现，幂等）。
7. **上线检查清单**：
   - [ ] `SECRET_KEY` 为真实随机值，`.env` 未入库
   - [ ] `DEBUG=False`、`ALLOWED_HOSTS` 不含 `*`
   - [ ] 沙箱：生产建议 `CODE_EXECUTION_BACKEND=docker` 且镜像已构建
   - [ ] 每日 AI 成本上限按预算设置（`AI_COST_LIMIT_DAILY`）

### 9.1 LAN（校园网 http）部署要点（2026-12 安全评审整改）

- **入口文件已入库**（评审 P1-5）：`config/settings/lan.py`（ALLOWED_HOSTS、过渡期 http、Redis 缓存——Redis 已部署，旧注释「未部署 Redis」已修正）、`config/urls_lan.py`（/media/、/static/ 静态挂载）、`scripts/deploy-lan.sh`（`--dry-run`、DB 自动备份、逐页健康检查、失败自动回滚）。服务器上的旧副本应以仓库为准并删除。
- **P0-2 明文传输（待运维）**：前置 nginx + 内部 CA/自签证书，并切回 production 的 `SECURE_SSL_REDIRECT`/HSTS/Secure Cookie（删除 lan.py 中「过渡期 http」段）；过渡期至少把防火墙从 10.0.0.0/8 收窄到实际办公网段。
- **P0-3 media 无鉴权（部分缓解）**：上传文件名已带 `secrets.token_hex` 随机分量（`material_import.save_upload`），路径不可猜；长期方案 nginx `internal` + X-Accel-Redirect，Django 侧登录校验。
- **P0-4 密钥副本（服务器运维）**：`.env.bak-*` 移入 `backups/` 并 `chmod 600`（或删除）；`.env` 权限 600；`SECRET_KEY` 泄露 = 会话可伪造。
- **P0-1 建议**：把 admin 账号口令换成高熵随机密码；如需收紧入口，可改 `urls.py` 的 admin 路径（改后同步登录提示与文档）。
- 服务重启依赖本机 sudo NOPASSWD（systemctl 单元名见 `deploy-lan.sh` 头部变量）；换机器部署时写入服务器文档。
   - [ ] `manage.py check --deploy` 无高危项；Sentry DSN（可选）
   - [ ] 备份：SQLite 文件或 PostgreSQL 定期备份 + `media/`（证书与视频）

### 9.1 Docker Compose 全栈（T30）

`docker-compose.yml` 提供 web + celery + redis + postgres 四服务编排（应用镜像 `docker/app/Dockerfile`，gunicorn 3 workers、非 root）。首次部署：

```bash
docker compose up -d
docker compose exec web python manage.py migrate
docker compose exec web python manage.py createsuperuser
```

注意：执行类后端（沙箱/内核镜像）仍按第 6.1/6.7 节单独构建；`media/` 与 `pgdata` 为持久卷。

### 9.2 备份与恢复（T29）

- **数据库**：PostgreSQL 每日 `pg_dump`（cron 示例）：
  ```bash
  docker compose exec db pg_dump -U postgres teaching_space | gzip > backup_$(date +%F).sql.gz
  ```
  恢复：`gunzip -c backup_YYYY-MM-DD.sql.gz | docker compose exec -T db psql -U postgres teaching_space`
- **文件**：`media/` 卷（证书、视频、头像）随 pg_dump 同日归档（tar 或对象存储）；
- **演练**：每季度在测试环境执行一次恢复演练，验证备份可用。

### 9.3 密钥轮换（1.3）

- **轮换时机**：人员离职、疑似泄露、或至少每年一次。
- **步骤**：① 生成新值 `python -c "import secrets; print(secrets.token_urlsafe(50))"`；② 停机维护窗口内
  更新 `.env` 的 `SECRET_KEY`（以及 `deepseek_Api`/`ANTHROPIC_API_KEY` 等外部密钥在其供应商侧
  revoke + 重建）；③ 重启全部 web/worker 进程；④ 轮换后旧会话全部失效（用户需重新登录），提前在公告中说明。
- **注意**：`SECRET_KEY` 参与签名（session/cookie/CSRF），轮换会导致已签发证书验证码外的一切签名失效；
  证书验证码是随机 UUID 存库，不受影响。

### 9.4 依赖与基线更新（1.4）

- **季度升级流程**：① `pip install -U -r requirements.txt`（venv 内，记录 diff）；② 全量测试
  `pytest -m "not slow"` + 冒烟 `pytest -m slow`；③ `pip-audit`（CI 每次运行，本地可手动执行）；
  ④ 有修复项（security）则优先升；⑤ 升级后回归 AI 连通性 `manage.py test_ai_agents`；
  ⑥ 记录版本变更到 CHANGELOG。
- CI 的 pip-audit 步骤当前为非阻断（`|| true`）——安全告警由人工在 PR 页查看并跟进。

## 10. 开发规范

1. **权限**：学习课堂的教师权限用 `_can_edit_lesson()`（课程 instructor 或 staff）；所有单元格写接口必须校验；学生可见内容一律过滤 `is_published`。
2. **错误处理**：API 层统一 `_error_response`（学习）或 DEBUG 开关脱敏模式（训练/考试）——生产响应不泄露 `str(e)`，细节进日志。
3. **安全**：
   - 模板进 JS 一律 `json_script` 或 `escapejs_tick` 过滤器；`x-html` 内容必须过 DOMPurify；聊天 `innerHTML` 前必须 `escapeHtml()`。
   - 学生代码只经 `CodeExecutor` 执行；任何"临时放开"（如直接 `exec`）视为发布阻断。
   - 管理命令创建用户必须显式密码参数或随机生成并打印一次，禁止硬编码。
4. **模型**：slug 用 `save()` 内的兜底+去重逻辑（中文标题 slugify 为空）；JSONField 数据的键名变更需兼容旧数据。
5. **数据库操作**：涉及计数/积分的读改写一律 `F()` + `select_for_update()`；顺序字段批量移动用两阶段（先 +1,000,000 再归位）避免撞唯一约束。
6. **AI 提示词**：f-string 内的 JSON 示例必须双花括号（单花括号在 Python 3.12+ 会被当表达式求值）；函数型测试用例用 `expected` 键（不要 `expected_output`）。
7. **文档同步**：改公开行为后同步本手册、`docs/USER_MANUAL.md`、`CLAUDE.md` 与 `OPTIMIZATION_PLAN.md` 进度记录。
8. **质量门禁（6.5）**：`ruff check apps config` 必须零告警（配置见 `pyproject.toml`；`ruff format` 有意不启用——与既有风格冲突，改动 98 个文件收益为负）；本地提交前装 `pre-commit`（`.pre-commit-config.yaml`）；核心模块（code_runner/learning/training/examination）合并覆盖率 ≥80% 由 CI 强制（`sandbox_runner.py` 以子进程执行，从行覆盖中排除）。

## 11. 已知限制与路线图

| 项 | 状态 | 说明 |
|----|------|------|
| v3 路线图（T33-T51） | ✅ 全部收口 | 2026-12-01 五个冲刺完成（见 OPTIMIZATION_PLAN 执行记录）；快速测试 363 → 865 |
| 申报书对齐（T52-T74） | ✅ 全部收口 | 对照《AI 赋能土木工程软件改革》申报书：助手接入平台课程库（T52）、考试编辑/章节范围/题型分值（T58-T61）、按角色个人密钥（T62）、发布修复（T63）、逐小节提炼（T64）、推荐引擎/学情报告/班级看板（T65-T67）、数据导出（T68-T69）、工程案例库一期+AI 演示动画（T70/T74）、路径图与练习推荐（T71-T72）、知识点行为统计（T73）；计划文档 `docs/对照申报书改进计划.md` |
| 学习路径新归类方法 | 待排期 | 路径图布局注册表已预留（`path_layout.METHODS`），分类树/随机森林等机器学习归类方法按需注册新布局函数 |
| 视频 CDN/对象存储 | 未实现 | 渲染产物与缩略图本地存储；生产 CDN 归档待做 |
| 流式 AI 内容生成 | 未实现 | 生成类任务为异步+轮询（非 SSE）；聊天为打字机渐进渲染，真实 SSE 待做 |
| 静态资源本地化 | 待做 | 全部静态库走 cdn.bootcdn.net（1.4.2 止血方案）；内网部署前应 vendor 到本地 static/（WhiteNoise 已就绪） |
| 土木课件素材 | 1 个待处理 | `混凝土基本原理/3.ppt` 源文件损坏（HRESULT 0x80070570），替换后重跑 `scripts/convert_classlib_ppts.ps1`（幂等） |
| Docker 镜像源 | 视网络 | 国内环境需镜像源或代理拉取基础镜像（DaoCloud 已验证可用） |
| 多语言 | 中文为主 | 界面中英混杂，完整 i18n 未做（已决策归档，见 T23） |

---

*本手册由代码库审计同步生成；如有出入以代码与 `CLAUDE.md` 为准。*
