# Changelog

All notable changes to the Python Learning Platform will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.4.6] - 2026-12-02

### Added (试卷可重新生成与手动添加 — 用户指示「生成后应能用 AI 重新搞，还能编辑添加」)
- **AI 重新生成**：草稿考试已有题目时「AI 生成题目」按钮变为「重新生成」——前端确认（清空现有 N 道题不可恢复）后携带 `replace` 标记提交，服务端清空旧题（级联题型行）再走既有生成管道；**已发布考试拒绝**（先下线，防止进行中尝试失效）；不带 replace 的旧行为不变
- **手动添加题目**：草稿考试卡片新增「添加题目」下拉（选择/判断/编程/简答四类）→ 新 `question_create` 视图（复用 question_form 模板，`question_type` 变量通用化）——编程题保存前沙箱验证（修复了 validate_code_question 依赖 `type` 键的坑）、知识点按关联课程过滤、与编辑同等的权限/发布校验
- 测试 9 个：replace 清空再生成/无 replace 拒绝/已发布拒绝、四类表单渲染/选择题创建与知识点绑定/编程题沙箱通过与拒绝/已发布拒绝/他人 403；快速测试 870 → 879

### Fixed (AI 生成试卷只能生成 10 道题 — 用户反馈)
- **根因**：题型分布规划模型的 `plan_max_tokens=300`——30 道题的题型数组（~300+ token）被输出预算截断，只回来 ~10 个条目，后续逐题生成就只做 10 道
- **修复**：① `exam_generation.plan_max_tokens` 300 → **2000**；② **防御性补齐**——规划返回的题型数 < 要求数时用默认配比（选择为主 + 末尾 code/essay）补齐，绝不静默少出题；**规范模式（教师显式配置题型分值）不补齐**，严格遵循配置
- 测试：规划只返回 10 个题型、要求 30 道 → 仍生成 30 道（1 次 planner + 30 次 worker、补齐段含 code/essay）；快速测试 869 → 870

### Added (Prince HTML→PDF 导出 — 用户「prince 已安装但 princexml 无法使用」)
- **根因**：Prince 的可执行文件名是 **`prince.exe`**（`princexml` 是 2011 年前的旧名），且不在 PATH——已定位本机 `C:\Program Files\Prince\engine\bin\prince.exe`（Prince 17，非商用许可）
- **`export_notebook --format pdf-prince`**：单元单元格渲染为完整 HTML（Markdown 排版 + 代码块/输出 + 图片 + A4 打印样式/页码）→ Prince 引擎转 PDF；`PRINCE_BIN` 环境变量可指定完整命令（含参数）；未找到引擎时给出「prince.exe 加入 PATH」的明确指引并提示可回退 reportlab 版 `--format pdf`
- 真实引擎冒烟通过（单元 332 → 192KB PDF）；测试 4 个（env 发现/伪脚本调用参数/缺失提示/HTML 转义与渲染），快速测试 865 → 869

### Added (共享课程数据包 — 用户指示「本地部署的课程推送进分支，他人下载部署」)
- **`export_course_data`**：导出已发布课程（章节/单元/单元格/知识点/前置关系）为 `seed_data/courses/<slug>.json` + 单元格引用的本地媒体复制进 `seed_data/media/`（本次真实导出 6 门课程、3.7MB 媒体）
- **`load_course_data`**：从 seed 数据包一键部署——按 slug 幂等重建（清空重载语义）、**绝不创建用户**（挂靠 `--instructor` 既有教师，找不到即报错）、媒体复制进 MEDIA_ROOT（已存在跳过）、知识点按标题回连前置（环检测守卫）
- 测试 3 个：导出→删除→加载往返（含媒体与前置恢复）、幂等双载、无教师不创建用户；快速测试 865 → 868

### Fixed (安全评审整改批次 — P0/P1/P2，按建议顺序执行)
- **P1-6 Celery 任务发现（生产丢任务根因）**：发现延迟到 `worker_process_init` 使主进程注册表为空，生产 worker 把全部任务当 unregistered 丢弃——改为 `worker_init`（主进程）+ 子进程幂等兜底，并按 INSTALLED_APPS **显式强制发现**（Celery 惰性 fixup 的 `import_modules` 信号在 worker_init 之前就已触发，接上去永远不会执行）；12 个项目任务已验证入主进程注册表
- **P0-1 登录限流接入注册表**：登录限流本就存在（用户名+IP、5 次、15 分钟，T4 有测试）——评审误判；本次把它接入 `ENDPOINT_DEFAULTS['login_attempt']`，参数设置页限流卡可覆盖（含窗口），锁定提示随生效窗口动态显示
- **P1-8 测试环境隔离**：新增 `config/settings/test.py`——Celery eager、LocMemCache、独立 test.sqlite3、临时 media/static；固定命令 `DJANGO_SETTINGS_MODULE=config.settings.test python -m pytest -q -m "not slow"`，不再受 .env 影响
- **P2-11 统一「AI 服务未配置」**：19 处收敛到 `apps/core/ai_errors.py`——文案指明「参数设置 → 我的 API 密钥」+「平台不代付」，响应带 `action` 字段供前端跳转
- **P2-12 GET 编辑 URL 302**：`instructor/course/<slug>/edit/` 的裸 GET 改为 302 回课程管理页（原为 405）
- **P0-3 上传文件名随机化**：`save_upload` 加 `secrets.token_hex(8)` 分量（media 无鉴权静态提供的过渡缓解；长期 nginx X-Accel 已写入部署文档）
- **P1-7 manim pin 对齐**：`requirements.txt` 0.19.1 → **0.22.1**（服务器实际版本），本地升级并跑通 slow 真实渲染套件
- **P1-5/P1-9/P1-10 LAN 部署文件入库**：`config/settings/lan.py`（Redis 缓存、过渡期 http 段、过期注释修正）+ `config/urls_lan.py`（media 静态挂载 + 安全说明）+ `scripts/deploy-lan.sh`（--dry-run、DB 自动备份保留 5 份、逐页健康检查、失败自动回滚数据库与代码）
- **P2-14 验收**：load_sample_exercises（12 题）/ load_sample_exams（7 卷 55 题）已装载；工程软件及应用大纲 docx 走上传向导 → 7 章骨架自动建成（验收后已清理）
- 文档：DEVELOPER_MANUAL 部署节新增 9.1 LAN 部署要点（P0-2 TLS/防火墙、P0-3 nginx 方案、P0-4 密钥处置、P0-1 admin 口令与路径建议）
- 测试新增 4 个：登录限流 DB 覆盖、Celery 主进程注册表+幂等、AI 未配置 action 字段、GET 编辑 302；快速测试 861 → 865

### Fixed (Manim 单元格：程序编辑丢失 + 指令文本被清 — 用户反馈「生成完，原来的文本给清了」)
- **根因 1（程序编辑丢失）**：`x-codemirror` 指令把编辑内容硬编码写回 `cellData.source`——Manim 单元格绑定的是 `cellData.script`，在 CodeMirror 里粘贴/修改的程序从未进入数据，保存即丢、AI 也拿不到「已有程序」做修改。**修复**：指令改为把内容写回**表达式命名的那个属性**（`cellData.source`/`cellData.script` 通用），代码单元格行为不变
- **根因 2（指令文本被清）**：AI 描述文本是纯 UI 状态，保存/刷新即丢失。**修复**：指令文本绑定 `cellData.prompt`（ManimCellHandler/新建默认/类型转换默认同步补齐），随单元格保存——生成后可继续修改文本、再次点「AI 生成程序」即按新文本**修改现有程序**（`generate_script(existing=…)` 修订路径）
- 测试更新：类型转换默认含 prompt、编辑器模板断言指令框绑定 cellData.prompt；learning 全套通过

### Added (Manim 动画单元格 — 用户指示「自定义场景 AI 生成程序 / 自定义贴入程序」)
- **新单元格类型 `manim`**（Add Manim Cell）：`Cell.CELL_TYPES` 新增 Manim Animation；`ManimCellHandler`（data: script/url/caption）；类型转换与新建默认数据补齐
- **自写/粘贴程序**：编辑面板 CodeMirror 编辑器直接编写/粘贴 Manim 程序（`x-codemirror` 指令改为隐藏任意相邻 `textarea[x-model]`，兼容新字段）
- **AI 生成程序**（`cell-ai-manim` 端点，指令式）：`VideoSkill.generate_script(instruction, existing)`——描述场景生成新脚本；已有程序时按指令修改返回**完整新脚本**；校验器 + 修复循环不变（抽取自 `VideoSkill.run` 的 Manim 分支）
- **本地渲染**（`cell-manim-render` / `cell-manim-status`）：脚本校验（服务端先验，坏脚本 400）→ `render_cell_manim_task` 异步渲染（Manim + FFmpeg，纯本地、不依赖 AI 密钥）→ 回填 `cell.data.url` + Video 记录 + 站内通知；编辑器面板与视图模式双预览，学生页播放；限流 `cell_ai_manim` 200/h、`cell_manim_render` 20/h（注册表）
- 测试 16 个：新建默认/类型转换/AI 生成与指令传递/权限与未配置/渲染落盘与 Video 记录/坏脚本与空脚本 400/状态端点/编辑器与学生页模板渲染/技能提示词/限流注册表；快速测试 845 → 861

### Fixed (视频预览无法播放 — 用户反馈；根因：本地文件被 source_type 标签误导)
- **根因**：历史数据存在「本地 mp4 路径 + source_type 误标 youtube」的组合——预览按类型拼出 `youtube.com/embed//media/...` 坏嵌入地址，播放器无法加载（文件本身完好，已验证 media 服务返回 200 video/mp4）
- **修复（三处预览统一规则：本地媒体路径一律按直链视频播放，不被类型标签误导）**：编辑器 JS 预览（`videoPreviewHtml`，含 `media/` 无前导斜杠归一化 + 加载失败 onerror 提示「文件不存在或格式不支持」）、编辑器视图模式、学生课程页（lesson_detail）
- **历史数据修复**：1 条「本地文件 + youtube/vimeo 标签」的视频单元格已按文件位置修正为 doubao_seedance/manim_generated
- 测试扩展：坏数据组合（youtube 标签 + /media/ 与 media/ 两种本地路径）断言渲染 `<video>` 且不出现坏嵌入地址

### Fixed (视频单元格：多行描述 + 编辑器内预览 — 用户反馈「无法预览」「文本应可换行编辑」)
- **AI 生成动画描述框改为多行 textarea**（3 行）：可写分镜描述（如「梯度下降\n先展示损失函数曲面…」）、生成后可继续编辑再重新生成；生成后标题（caption）自动把多行折叠为单行填入标题框
- **编辑器内视频预览**：编辑面板新增 Preview 区（`videoPreviewHtml`，随 source_type/URL 实时渲染——YouTube/Vimeo 用 16:9 iframe，Direct/Manim/Seedance 用 `<video controls>`）；**视图模式**（保存后收起编辑面板）同样渲染播放器，不再只显示 URL 文本；学生页播放器此前已具备
- 测试 2 个（渲染断言扩展 + 三种来源的视图模式播放器 HTML）；快速测试 844 → 845

### Added (课程简介与封面的 AI 辅助 — 用户指示「复用课程编辑里的 AI」)
- **AI 生成课程简介**（`instructor/course/<slug>/ai-description/`）：`CourseSkill.describe()` 基于课程**真实结构**（章节+单元标题摘要）+ ClassLib/上传素材接地 + 可选教师指令（如「突出土木工程特色」）生成 2-4 句中文简介——提示词要求只反映结构内内容、不得虚构；结果回填简介文本框，检查后保存
- **AI 生成课程封面**（`instructor/course/<slug>/ai-cover/`）：复用 `ImageSkill`（豆包 Seedream 直出，失败自动回退 Manim 静帧渲染）——提示词由课程标题+简介（或教师画面描述）构成；生成图复制进 `course_thumbnails/` 并直接设为封面；同步请求 + 按钮转圈
- 两个端点接入限流注册表（`course_ai_description` / `course_ai_cover`，默认 200 次/小时，设置页可配）；仅课程教师/管理员；未配置密钥时 400 提示
- 测试 8 个：简介结构接地与指令传递/权限/未配置、封面 Seedream 与 Manim 回退两条路径落盘为 thumbnail/权限/未配置/限流注册表；快速测试 836 → 844

### Added (课程简介与封面可在课程编辑中维护 — 用户指示)
- **教师工作区新增「课程设置（简介与封面）」卡片**（`instructor/course/<slug>/edit/`，multipart）：标题/难度/预计学时/课程简介/封面图片（≤5MB，移除勾选恢复默认图标）；仅课程教师或管理员可改；保存即失效课程列表缓存
- **展示侧补齐**：课程浏览页卡片显示封面 + 简介（中文按 80 字符截断，「（暂无描述）」占位不再显示）；课程详情页头部沿用封面与简介；「Edit Course」按钮从 Django 后台链接改为站内编辑器锚点
- 测试 9 个：元数据+封面上传落盘/他人教师与学生 403/移除封面/空标题拒绝/超 5MB 拒绝/管理页表单渲染/列表展示与占位隐藏；快速测试 827 → 836

### Changed (单元格 AI 改为指令式处理 — 用户反馈「生成内容偏离小节内容」)
- **输入框语义从「主题」变为「指令」**：文本/代码单元格的 AI 按钮改为「AI 处理」，指令如「补充示例」「改成表格」「总结本小节要点」「改成函数形式」「补充注释」；单元格为空时按指令围绕小节主题新写
- **生成时携带小节上下文**（`_cell_ai_context`）：课程/章节/小节标题 + **前面单元格的内容**（最近 4 个，共 ≤1500 字符，提示词要求连贯且不重复）+ ClassLib/上传素材接地（`course_source` 选源）——结果不再偏离小节
- **TextSkill/CodeSkill 新增 `revise(instruction, existing, context)`**：返回**完整**更新后单元格内容（非补丁）；前端回传编辑器里**未保存**的当前内容（已保存内容以 DB 为准）
- 兼容保留：`topic` 字段仍可作指令；空指令 → 400 提示「请输入处理指令」
- 测试 6 个：指令/当前内容/上下文传递、空单元格按小节生成、未保存内容优先、空指令拒绝、两个 skill 的 revise 提示词完整性；快速测试 821 → 827

### Added (单元格拆分与合并 — 用户指示「章节编辑里增加 cell 编辑的拆分合并功能」)
- **合并**（`POST /learning/api/cells/merge/`，`cell_ids` 多选）：文本+文本→Markdown 拼接；代码+代码→源码拼接（输出重置）；**混合合并**→文本单元格，代码段自动包入 ````python 围栏；仅限**相邻**单元格（顺序连续性服务端校验），图片/视频拒绝；首单元格保留其余删除、顺序重编号、先存版本快照可恢复
- **拆分**（`POST /learning/api/cells/<pk>/split/`，`position` 字符位）：在**光标处**按行边界拆为两个单元格（CodeMirror 光标 / textarea selectionStart）；两侧必须都有内容；代码单元格输出重置（原内容存档于版本历史）
- **编辑器 UI**：单元格工具栏「合并」复选框 + 黄色浮动条（已选 N 个 → 合并所选/取消勾选）；编辑面板新增紫色「光标处拆分」按钮（文本/代码单元格）；CodeMirror 视图实例挂到元素供拆分读取光标
- 测试 14 个：拆分位置/行边界回退/代码输出重置/边界拒绝/图片拒绝/学生 403、合并三类型/相邻校验/图片拒绝/单选拒绝/学生 403/编辑器控件渲染；快速测试 807 → 821

### Fixed (AI 生成限流过紧 + 限流配置收口 — 用户反馈「每 60 分钟最多 20 次太唐突，自己的 token」)
- **默认值单一来源**：`apps/core/rate_limit.py::ENDPOINT_DEFAULTS` 注册表——装饰器与设置页共享同一张表（此前装饰器 17 个端点各写默认值、设置页只列 9 个且两份数字可能漂移）
- **AI 生成类默认放宽**：20 次/小时 → **200 次/小时**（lesson/chapter/exam 生成、知识点提炼、单元格 AI 四类、习题/题目修改与评分、批量修改、考试描述补全——教师自备 token 按次付费，真实成本由 `AI_COST_LIMIT_DAILY` 兜底）；判分提交 10 次/分钟、内核执行 60 次/5 分钟保持严格（平台资源保护）
- **设置页限流卡覆盖全部 17 个端点**（此前缺 cell_ai_*、exam_describe、question_ai_grade、exam_ai_grade_all、批量修改 8 个，无法网页配置）；每行显示默认值占位与说明
- **修复空输入被存成 limit=1 的缺陷**：双空输入现在**删除覆盖回退默认**（与页面提示一致）；单字段留空取默认值
- 测试 5 个：注册表默认/装饰器取注册表默认（200 次上限生效）/设置页全端点渲染/清除回退/部分留空取默认；快速测试 802 → 807

### Added (新建课程文件上传——按大纲/讲义/PPT 自动建课，用户指示)
- **建课表单素材上传**：上传 `.docx` 教学大纲 / `.ipynb` 讲义 / `.ppt`/`.pptx` 课件，系统按类型自动选择建课流程（三个 Claude Code skill 的应用内版本，`apps/learning/material_import.py`）——大纲→章节骨架（教学内容表每行一章，标题/简介自动回填）；讲义→章节+单元+单元格直接入库（噪音剔除、草稿状态）；课件→PowerPoint COM 单文件转换（`convert_classlib_ppts.ps1` 新增 `-InputFile` 参数）或 `.ppt.slides.txt` 直接上传，按 第X章 / X.Y 标题分组建单元
- **落盘与记录**：`media/uploads/materials/`（20MB 上限、文件名消毒）；`Course.uploaded_material`（learning 0007）；素材建课优先于 AI 大纲设计
- **接地链贯通**：`course_source()` 统一选源（ClassLib 钉选 → upload: → 自动匹配）；`find_related_sections` 支持 `upload:<path>` 来源（越界拒绝），大纲经 `OutlineDoc.to_sections()` 转为伪节参与同一匹配——上传素材的课程 AI 生成零特判接地
- 端到端冒烟：真实大纲 docx 上传 → 7 章骨架自动建成（已清理）
- 测试 8 个：三种类型建课/类型拒绝/学生 403/无文件原行为/上传接地/越界拒绝；快速测试 794 → 802

### Added (教学大纲解析与建课总纲 — 用户指示「读入大纲的 skill 以方便生成课程」)
- **`parse_outline_docx`**（`apps/core/notebook_parser.py`，纯标准库 zipfile+ElementTree）：解析 ClassLib 中的课程教学大纲（如 `工程软件及应用/A252018_2024工程软件及应用大纲2020版本_拔尖班.docx`）——按大纲自身标题行分节（教学内容/课内实践/学时分配/课程思政/考核方式/改革标识/知识图谱），产出 `OutlineDoc`（课程元信息、教学目标↔毕业要求支撑表、7 章教学内容表、8 项实践表、学时分配、思政融入点、考核规则、知识图谱结构形式条目）；兼容「议教材」缺字、双冒号、合并单元格与落款行排除
- **CLI 与分发**：`parse_material` 按后缀分发 `.docx`；`--format digest|json`（大纲不支持 sections/cells，给出明确报错）
- **`outline-reader` skill**（`.claude/skills/outline-reader/`）：**大纲定骨架、素材定血肉**——教学内容表行→章节骨架、学时分配表核定学时、知识图谱→知识点素材、实践表→练习/工程案例、考核方式→考试形态；接地链联动 notebook-reader
- **两处既有测试漂移修复**（HEAD 上即失败）：路径图文案断言（「左 → 右为先修关系」→「箭头为先修 → 后继」）与知识点提炼上限断言（T64 逐小节提炼后以 `max_points_per_section` 为准）
- 测试 6 个（元信息/三表分节/知识图谱/落款排除/digest/分发）；无密钥环境全量 **794** 个快速测试通过

### Added (考题库 QKV 索引 — v4 Phase 1，用户指示「AI 提取问题最重要」)
- **规划成文**：`docs/QUESTION_BANK_PLAN.md`——考题库 AI 提取专项规划（问题诊断 5 条、QKV 定义、数据库设计、四阶段路线、风险护栏）
- **`QuestionIndex` 表**（examination 0005）：一行一题的 QKV 索引——Q（题目本体 OneToOne）/ K（课程反规范化 + `kp_ids` 快照 + 难度）/ V（质量分快照 + **规范化指纹**（sha1 归一化题干+题型，跨卷查重 O(1) 入口）+ 作答统计）。索引非数据源：全部字段派生自既有表，信号保持新鲜，命令可全量重建
- **信号同步三通道**（既有落库路径零改动）：`Question.post_save` → 行同步；`knowledge_points` m2m_changed → kp 快照刷新；`ExamAnswer.post_save` → 作答统计刷新（未评分不计数）
- **`rebuild_question_index` 命令**：幂等全量重建（真实数据 27 题入索引）
- **`apps/examination/question_bank.py` 查询层**（AI 提取统一入口）：`query_questions`（课程/知识点/难度/质量门槛/通过率带/排除列表）、`find_duplicates`（指纹命中）、`near_duplicates`（SequenceMatcher 兜底）、`stats_for`、`index_digest`（AI 注入用 Q+K+V 载荷）
- 测试 13 个：信号同步/指纹刷新/m2m 快照/统计刷新/待评分不计数/全部查询条件/查重/重建幂等。无密钥环境全量 663 个快速测试通过

### Added (题库一级化：题目跨考试复用 — v4 Phase 2)
- **`Question.exam` 可空**（examination 0006）：题库题以 `exam=None` 存在；`Question.source_question` 自引用记录克隆出处（溯源链）
- **`promote_to_bank`**：题目入库（指纹幂等——同指纹题库题已存在则复用，不产生副本）
- **`use_in_exam`**：题库题克隆进任意考试（`_clone_question` 深拷贝题型详情行 + 难度 + 知识点 M2M；**不走 `save_generated_questions`**——其难度硬编码 medium 会丢失原难度）；非题库题拒绝入卷
- **`promote_exam_to_bank --exam-id N`** 命令：整卷入库（新增/复用计数，幂等）
- **零回归**：`exam.questions`（FK）自动排除题库题——判分/总分/全部既有视图不受影响；题库题课程回退取首个知识点（信号层）
- **决策归档（真共享 vs 克隆）**：真共享（一题多卷引用）需把分值下沉 through 表并改动全部查询路径，收益与风险不成比例——采用「题库题 + 卷内克隆快照 + 出处链」语义，见 `docs/QUESTION_BANK_PLAN.md`
- 测试 6 个：入库克隆完整性/指纹幂等/取用克隆/非题库题拒绝/bank_only 查询/命令幂等

### Added (生成前先查题库 — v4 Phase 3，AI 提取实质环节)
- **候选注入**：`generate_exam_questions_task` 为每个目标知识点调用 `bank_candidate_text`（QKV 条件：该 KP × 质量 ≥60 × 题库题，限 3 条），作为 `bank_material` 传入 `ExamSkill.run`——**Skill 层保持 DB-free**（沿用 CourseSkill 接地模式：素材由调用方取）；逐题提示词注入候选题库题，要求借鉴风格与覆盖、勿逐字复制
- **同课程指纹去重**：生成后 `fingerprint_exists_in_course` 机械兜底——同课程（题库或任何考试）已存在同指纹题目即丢弃并计入 `duplicates_skipped`；跨课程同题不视为重复；负面清单（提示词层）之上再叠加这一层
- 题库看板（KP×题量×质量分布×通过率带）拆出为 T57 待排期
- 测试 4 个：候选接地与质量过滤/课程作用域指纹（含空白归一化）/提示词注入验证/任务级去重跳过。无密钥环境全量 673 个快速测试通过

### Added (题库管理页 — v4 Phase 4，T56/T57)
- **教师「题库」页**（`/examination/bank/`，考试管理页入口）：**覆盖看板**（各课程题库题数 + 平均质量徽标）+ **QKV 筛选浏览**（课程/知识点/难度/质量门槛/题干搜索）+ 题目行徽标（题库 or 所属卷、质量、通过率带、知识点）
- **「入库」按钮**：考试题目一键入题库（指纹幂等；外课题目 403）；**「克隆到考试」按钮**：题库题克隆进自己任意考试（非题库题 400、他人考试 403）
- 测试 9 个：学生 403/看板聚合/筛选/入库与克隆端点归属三重校验/重建后索引保持

### Fixed (考试草稿无法修改 — T58，用户反馈)
- 用户报障：**生成后的草稿无法修改**——题目可编辑（question_edit）但**考试本身**（标题/说明/时长/通过线/尝试次数/关联课程/开关）从创建起就没有任何编辑入口
- 修复：新增 `exam_edit` 视图（复用考试表单，编辑模式预填 + 「保存修改」）+ 考试管理页草稿卡片「编辑」按钮；**已发布考试禁止编辑**（提示先下线——防止进行中的尝试因改时长/通过线而失效）；范围校验与服务端完全一致
- 测试 8 个：表单预填/全字段更新/已发布拒绝/范围拒绝/越权 403/管理页按钮显隐

### Added (考试按章节划定范围 — T59，用户需求)
- 用户需求：**生成和编辑考试时应能选择章节，按章节生成相应内容的考试**（如期中只考前 5 章）
- `Exam.chapters` M2M（examination 0007）：考试声明覆盖章节；创建/编辑表单选择课程后**联动加载章节复选列表**（每章显示知识点数，编辑模式自动预选）
- `exam_course_chapters` 端点（归属校验：跨教师 404、学生 403）；服务端解析 posted 章节（外课章节静默剔除、无课程时丢弃）
- **生成任务章节过滤**：声明章节后 AI 只从这些章节的知识点出题（与弹窗勾选的知识点取交集；不勾章节 = 全部章节）
- 管理页考试卡片「覆盖 N 章」徽标（悬停列出章节名）
- 测试 11 个：端点归属/创建与编辑章节绑定/外课章节剔除/无课程丢弃/生成过滤（含显式勾选取交集）/管理页徽标

### Fixed (AI 生成被空知识点选择卡死 — T60，用户报障)
- 用户报障：**知识点加载失败后点生成报「所选知识点均不存在或不属于关联课程」，无法真正出题**——根因：弹窗加载失败时前端提交 `knowledge_point_ids: []`，视图把空列表当作「有选择但全部无效」而 400 硬阻断
- 修复：**空列表/非列表 = 无范围选择**（按标题自主出题），仅非空选择才校验知识点归属；弹窗知识点端点**感知章节范围**（考试声明覆盖章节后只显示这些章节的知识点，与生成范围一致）
- 回归测试 5 个：空列表放行/非列表容错/真无效 id 仍 400/弹窗章节过滤/无范围全量

### Added (题型与分值配置 — T61，用户需求)
- 用户需求：**考试应可输入题型及分数，方便生成合适的考题**
- `Exam.question_specs`（examination 0008）：`[{"type","count","points"}]` 配置——**创建/编辑考试表单**有「题型与分值配置」区（选择题/判断题/编程题/简答题各一行数量+分值；数量 0 = 该题型不生成；全 0 = AI 自动配比原行为）
- **AI 生成弹窗**预填考试的配置、可当场调整（以弹窗为准并持久化回考试）
- **ExamSkill spec 模式**：配置非空时**跳过题型分布 planner**，按配置逐题生成；每题分值**服务端强制**（提示词声明 + 落库覆盖模型返回值）；非法题型/数量/分值（>100）静默剔除
- 测试 10 个：spec 模式跳过 planner 与分值强制/归一化剔除/空配置走 planner/任务持久化与读取/端点归一化/表单保存与编辑预填/弹窗预填

### Added (API 密钥按角色个人化 — T62，两轮用户修正后的终版)- 用户需求演进：①上线后没有 token 入口 → ②**每个教师要设自己的 token，各用各的** → ③**平台模型不止一个（聊天/规划/生成/评分/生图/视频），token 也各不同，不能只设一个**
- **按角色分层解析**（`apps/core/credentials_db.py`）：文本角色（默认/规划/生成/评分）各有 api_key+base_url，生图/视频各有 token；解析链 = **用户角色密钥 → 用户默认密钥 → 环境变量 → 管理员角色密钥 → 管理员默认密钥**；生图/视频 token 链 = 用户角色 token → 用户旧版 doubao token → env `doubao_pic` → 管理员角色 token
- **「当前用户」贯穿调用链**：`AICredentialMiddleware`（请求）+ `set_ai_user(owner)`（8 个 Celery 任务）；harness 客户端缓存键加入解析后的 api_key——**一个用户的密钥绝不会串到另一个用户的调用**
- 设置页「我的 API 密钥」卡重做为**按角色表格**（教师+管理员：默认/规划/生成/评分 + 生图 token + 视频 token，留空保持、勾选清除、永不明文回显）；管理员「平台全局密钥」卡同样按角色
- 测试 12 个：角色密钥优先与逐层回退/生图视频 token 链/harness 客户端隔离/角色卡保存与不回显/学生无入口

### Fixed (发布按钮静默失效 — T63，用户报障)
- 用户报障：**点发布课程没有结果**——根因：前端 fetch 发 **JSON body**，而端点读 `request.POST`（JSON 请求下恒为空），action 静默回落默认值 `'publish'`：草稿课程点发布碰巧能成、**已发布课程点「下线为草稿」完全无反应**
- 修复：`learning._post_field`（JSON/表单双兼容解析）应用于课程发布与单元发布端点；`exam_publish` 同源修复（考试上线/下线同样受此病影响）
- 回归测试 5 个：课程 JSON 下线/发布、单元 JSON 下线、表单 body 兼容、考试 JSON 下线

### Changed (知识点提炼逐小节化 — T64，用户反馈)
- 用户反馈：**AI 总结知识点应该每章每个小节都要总结**——原实现每章只调一次 AI（且受每章 8 条上限截断），小节级知识点被遗漏
- 提炼任务改为**逐课程单元调用**：每个小节用「小节文本 → ClassLib 接地（文本 <200 字符时）→ 无内容按标题自主提炼」的完整接地链；无小节的章节走章节级兜底调用——**每章每小节都有总结**
- 新增 `max_points_per_section` 旋钮（默认 5，兼容旧仅设 per_chapter 的配置）；跨小节去重保持；状态新增 `sections_processed`（`chapters_processed` 语义改为「至少一节提炼成功」）

### Added (申报书 P0 三件套：推荐引擎 + 学情报告 + 班级看板 — T65/T66/T67)
- 对照《AI 赋能土木工程软件改革》申报书补齐三项核心承诺（计划文档 `docs/对照申报书改进计划.md`）：
- **自适应推荐引擎（A1）**：`training/recommender.py`——「前置已满足 + 未掌握 + 有可操作资源」的知识点推荐（重做错题 / 去练习 / 去学习三动作），最弱优先；学生仪表盘「下一步学习建议」卡；规则文案、无 AI 依赖
- **学生学情报告（B1）**：`/training/learning-report/`——掌握度分布、错题统计、练习/考试概览、**薄弱知识点诊断 + 纠正建议**（按课程切换）
- **教师班级学情看板（B2）**：课程管理页「班级学情」卡——学生 × 知识点掌握度热力矩阵（✓/…/·）、按掌握率排序、**预警名单**（<30%）；仅教师工作区渲染
- 测试 17 个：前置解锁/重做优先/无资源不推荐/最弱优先/报告聚合与课程切换/矩阵与预警/师生可见性

### Added (申报书批次②：数据支撑 — T68/T69)
- **班级学情 CSV 导出（F1）**：课程管理页「班级学情」卡「导出 CSV」按钮——每个学员一行（掌握率、已掌握/总知识点、各知识点状态、练习提交/通过、考试次数/通过），UTF-8 BOM Excel 直接打开；越权 403
- **`export_teaching_data` 管理命令（G1）**：导出 students/submissions/attempts 三个 CSV 支撑研究论文——**默认脱敏**（用户名 SHA1 哈希，`--no-anonymize` 可关闭）；教师不进入学生聚合行

### Added (申报书批次③：工程案例库一期 — T70)
- `EngineeringCase` 模型（learning 0006）：工程背景 + 软件操作步骤（JSON）+ 图纸图片（JSON）+ AI 演示动画 URL + 知识点绑定——「虚拟仿真实验」在软件平台内的实践资源形态
- 教师课程管理页「工程案例库」卡：添加/编辑/删除案例（步骤与图纸用 JSON 数组编辑，绑定课程知识点）；学生课程页「工程案例」列表 + 案例详情页（背景/步骤/图纸/动画；草稿课程案例对学生 404）
- 聊天助手 `get_course_digest` 纳入案例清单——问「这门课有什么案例」时助手可见
- AI 演示动画生成（二期）待排期；测试 8 个：CRUD/越权/坏 JSON 容错/学生可见性与草稿隔离/教师管理卡/助手摘要

### Added (申报书批次④：路径图 + 自适应练习推荐 — T71/T72)
- **学习路径 SVG 图（A2）**：`training/path_layout.py` 分层 DAG 布局（前置节点在左、环安全的有界松弛）；课程页学习路径卡从列表升级为**交互式 SVG 路径图**——节点按掌握状态着色（绿/黄/灰）、点击跳转对应课程单元
- **自适应练习推荐（C1）**：练习列表对匹配学生**薄弱知识点**的练习打「推荐」徽标 +「只看推荐」筛选（?recommended=1）；教师视角无此功能；考试侧自适应明确不做（公平性）

### Added (知识点行为统计落库 — T73，用户需求)
- 用户需求：**知识点上应标注学习时长、点开次数、每次总时长、训练次数、训练成果，并建到数据库**
- `KnowledgePointStats`（training 0003，学生×知识点唯一）：open_count / total_study_seconds / practice_count / practice_passed / last_activity_at
- 三个记录点（全部 F() 原子累加）：打开课程单元 → 章节下知识点点开 +1；学习心跳 → 时长按章节知识点数**均摊**；练习判分完成 → 训练次数 +1（通过时训练成果 +1）
- 展示：学习路径图知识点节点下方显示「打开N · 秒数 · 练N(过N)」，悬停显示明细；仅已选课学生的行为入库
- 测试 9 个：记录增量/时长均摊（含余数）/训练成果/钩子三处/未选课不计/节点统计渲染

### Added (工程案例 AI 演示动画 — T74，D1 二期)
- 案例详情页（课程管理者）「AI 生成演示动画」按钮：基于案例名称与简介生成动画——豆包 Seedance 文生视频直出，失败自动回退 Manim 本地渲染；异步任务 + 轮询 + 站内通知；生成结果写入 `case.ai_animation_url`，学生页自动播放
- 越权 403 / 未配置 400；测试 6 个：权限/未配置/Seedance 落库与通知/Manim 回退/失败发布错误/按钮渲染

## [1.4.5] - 2026-12-01

### Added (生成完成站内通知 — T40)
- **`Notification` 模型**（accounts 0003：user/ntype/message/link/is_read/created）+ `apps/core/notifications.py` 唯一写入口（`notify`/`notify_task`，best-effort 永不抛异常）
- **五个 AI 异步任务接入**：课程大纲、课程单元、知识点提炼、整卷生成、视频单元格——**完成与失败都写通知**（失败通知让教师不再错过生成失败），每条带跳转链接（大纲页/单元编辑器/课程管理/考试评阅）
- **导航栏铃铛**：未读徽标（context processor，索引查询）+ 通知列表页（分页、仅本人可见）+「全部标为已读」；教师离开轮询页也能在铃铛里看到生成结果

### Added (学生错题本 — T39)
- **自动收集**（`apps/training/wrong_book.py` 纯查询层，无新模型）：练习**最新一次提交未通过**（后做对自动移出错题本）+ 已交卷考试中**判错的作答**（未评分简答题不收集——无法判定对错），按**课程 → 知识点**分组（未绑定知识点的归入独立组）
- **错题本页**：导航栏学生专属「错题本」入口；每条错题带「去练习」（跳练习详情）或「看解析」（跳考试结果页）、时间与状态徽标；「已掌握 ✓」归档后折叠显示，可一键恢复
- **归档存储**：`User.preferences['wrong_book_archived']`（免迁移）；归档端点带**归属校验**（外键 key 404，不泄露他人条目存在性）

### Added (考试结果按知识点分析 — T45)
- **`apps/examination/kp_analysis.py`** 纯查询层：一次交卷的已判分作答按知识点聚合正确率（未评分简答计 pending、不入比率），**最弱优先排序**；未绑定知识点的题目单独统计
- **学生结果页**：得分卡后新增「按知识点分析」卡——每个知识点进度条 + 状态徽标（需加强 <60% / 良好 / 扎实 ≥85%）
- **教师评阅台**：每个待评阅学生头部显示其知识点徽标（与结果页同源视图）——评阅时一眼看到该生薄弱点

### Added (知识点前置关系与学习路径 — T35)
- **`KnowledgePoint.prerequisites`** M2M self（learning 0005）+ `prereq_would_cycle` 环守卫——所有写路径（采纳端点/编辑接口）都不允许自环与成环边，服务器永远存不出循环依赖
- **PrereqSkill**（planner 角色）：AI 分析课程知识点先后依赖，输出 (after, before) 建议对——**只建议不落库**（人工确认制），坏响应/越界 id/自环/重复全部静默过滤
- **教师工作台「AI 建议前置」**：异步任务 + 轮询（完成后站内通知），逐条「采纳」立即生效（三重校验：归属 403 / 跨课 400 / 成环 400）；`kp_update` 支持手动改绑前置（自动剔除非法边）；知识点行显示「← 先修」徽标
- **学生课程页「知识点学习路径」卡**：每个知识点的掌握状态徽标 + 前置知识点清单（**红色 = 尚未掌握**，顶部提示先学前置）

### Added (题目质量评估 — T36，grader 角色落地)
- **`QuestionGradeSkill`**（grader 角色）：检查表述歧义、答案唯一性、难度标注合理性 → 0-100 分 + 结论（优 ≥90 / 良 70-89 / 需修改 <70）+ 问题清单 + 修改建议；坏响应/模型失败返回中性结果，永不抛异常
- **`Question` 三字段**（examination 0004：quality_score/quality_verdict/quality_feedback JSON）——评估结果落库，徽标持久显示
- **考试管理页**：每道题「评估」按钮（同步，弹出分数/问题/建议）+「整卷质量评估」（异步任务逐题评估，**单题失败跳过不中断**，轮询进度 + 站内通知）；题目行显示质量徽标（优绿/良黄/需修改红，悬停显示问题清单）

### Added (教师工作台全局搜索 + 考试管理筛选 — T41/T48)
- **工作台全局搜索**：顶部搜索框（防抖 300ms）聚合搜索本教师自己的课程/章节/课程单元/练习/考试/知识点（每类最多 5 条），分组下拉结果点击直达（Esc/点击外部关闭）；跨教师内容严格隔离
- **考试管理筛选栏**：课程下拉（仅列出本教师有考试的课程）、状态（草稿/已发布）、排序（最新/最早/题量/参加量）；「按课程分组」勾选后按课程分组渲染（未关联课程排最后）；一键清除筛选
- **练习列表课程分组**（用户反馈：练习也应该分课程）：筛选栏新增课程下拉（仅有练习的课程）+「按课程分组」勾选——课程排前、未关联课程排最后、组内保持难度递进；分页链接保留筛选参数

### Added (v3 全部剩余 P2 收口 — T37/T42/T43/T44/T46)
- **错题复习指引（T46）**：错题本每条错题经知识点反查章节→首个已发布课程单元，新增「复习〈单元名〉」按钮直达；无章节/无已发布单元时不显示
- **新教师引导（T42）**：教师工作台首次访问展示三步上手横幅（建课→提炼知识点→生成内容），可关闭 + localStorage 记忆
- **表单体验（T43）**：考试创建表单——标题失焦 AI 自动补全说明（可关闭开关）、选择课程即时显示该课程知识点数量与「预览知识点库」链接、提交前前端即时校验（范围与服务端一致）
- **批量操作（T44）**：考试管理页题目复选框——批量删除（计数不含级联行）+ 批量 AI 修改（异步任务逐题执行同一条指令、单题失败跳过、编程题仍沙箱验证、分值变更统一重算、站内通知）；练习列表教师批量删除（有提交历史 409 提示 + force 二次确认）
- **题目难度自动校准（T37）**：作答正确率统计（样本 ≥20）——偏简单/偏难徽标 + 相邻难度档位建议 + 教师一键采纳（人工确认制，系统从不自动改难度；已到极端档位不重复建议）

### Fixed (AI 助手看不到平台课程 — T52，用户反馈)
- 用户报障：**明明有「离散微分几何」课，助手找不到**——根因：聊天助手的工具链只扫描 ClassLib 素材文件，对平台课程库（DB 中的课程/章节/单元/单元格）完全失明。
- 修复：`list_notebooks` 结果新增 `courses` 组——列出**已发布**平台课程（含单元结构概览；草稿课程永不外泄）；新增两个工具 `get_course_digest`（结构摘要：简介/章节/单元/单元格统计）与 `get_course_section`（按编号或标题读取某一单元的真实内容：讲解/代码示例/图片说明），AI 问答与素材接地同一套白名单解析语义
- 真实数据验证：助手现可见 6 门平台课程（离散微分几何 39 单元、钢结构设计 30 单元、大数据基础 27 单元等）并可读出单元内容

## [1.4.4] - 2026-12-01

### Added (ClassLib PPT 课件接入 AI 素材链)
- **PPT 课件成为一等素材**（ClassLib 新增土木三门课 21 个 .ppt，此前对 AI 全链路不可见）：新解析器 `parse_slides_txt`（每页幻灯片 = 一个 Section，备注追加进单元格，空页/符号页噪音打标）+ `parse_material` 按后缀分发；`scripts/convert_classlib_ppts.ps1`（PowerPoint COM，幂等，UTF-8 BOM）一次性把课件转成 `<课件>.ppt.slides.txt` 伴侣文件（19/20 成功；`混凝土基本原理/3.ppt` 源文件损坏 HRESULT 0x80070570，替换后重跑脚本即可）
- **全链接入**：聊天工具 `list_notebooks`（kind=slides）/`get_notebook_digest`/`get_notebook_section`、建课表单「素材来源」下拉、`find_related_sections` 接地（可指定 PPT 为课程素材来源）——无伴侣文件的 PPT 保持不可见
- **接地匹配正文回退**：标题匹配（5/3/2 分）之后增加保守正文回退（精确短语 +2、全 token 命中 +1）——幻灯片首行常是章节横幅（如「第 4 章」），术语在正文里，此前匹配落空

### Fixed (测试封闭性 — CI 恢复绿色)
- 3 个 AI 端点测试（`test_cell_ai.py` 两个、`training/tests.py` AI 草稿）mock 了 Skill 却未 mock `is_configured`，在无密钥环境（CI、新机器）必然 400 失败——补上与其余几十个 AI 测试一致的 `is_configured` mock；无密钥环境全量 538 个快速测试验证通过

## [1.4.3] - 2026-09-23

### Added (视频 AI 接入豆包 Seedance)
- **豆包 Seedance 文生视频后端**（用户需求：视频的 AI 采用豆包 `doubao-seedance-2-5-260628`，token 读环境变量 `doubao_pic`）：新模块 `apps/ai_agents/video_backends.py`（纯 stdlib urllib，零新依赖）直连火山方舟 Ark 的**任务式**接口——`POST contents/generations/tasks` 提交、`GET …/tasks/{id}` 轮询（5s 间隔）至终态、成功后**即时下载**落盘 `media/videos/ai/`（Ark url 仅 24h 有效且 Seedance 2.5 限 100 次下载）。轮询预算 `seedance_timeout`（默认 300s）以墙上时钟 + 轮询次数双重设限；缺密钥/HTTP/网络/超时/失败态一律 warning 后**自动回退**原 Manim 动画路径，后端永不抛异常
- **视频分支落在 Celery 任务内**（`generate_cell_video_task`）：种子结果自带已落盘文件，任务直接写 cell（`source_type='doubao_seedance'`）+ 建 `Video` 记录 + 缓存 done 状态，**前端轮询零改动**；`Video.SOURCE_TYPES` 与 `VideoCellHandler.VALID_SOURCES` 同步新增该来源（learning 0004 迁移）；编辑器 source_type 下拉与生成回填、学生页 HTML5 播放器均已适配
- **设置页「模型选择」卡新增视频模型 / 视频后端**：可选「豆包 Seedance（直接文生视频，默认）」或「Manim 动画（AI 脚本 + 本地渲染）」，存于 `ai_models['video']`/`['video_backend']`；`video_generation` skill 新增 `backend`/`model`/`resolution`/`ratio`/`seedance_duration`/`watermark`/`seedance_timeout` 旋钮（走既有四层分层）。视频单元格 AI 门槛放宽为「文本模型密钥 或 `doubao_pic` 任一」

## [1.4.2] - 2026-09-22

### Fixed (网页样式丢失 — 海外 CDN 不可达)
- 页面全部样式/脚本原依赖 `cdn.jsdelivr.net` 与 `cdnjs.cloudflare.com`，二者在国内网络不可达（本机实测连接超时），整页裸渲染。全部 13 处静态资源切换到国内 CDN `cdn.bootcdn.net`（逐一实测可达；KaTeX/Alpine 采用无 `dist/` 的 cdnjs 目录布局）。CodeMirror 6 的 ESM 源暂无国内可达替代，保留原引用（编辑器已有优雅降级兜底）
- **单元格拖拽排序不持久**（用户报障：新加的图片 cell 拖到最前面后「过一会自动跑回去」，保存再打开仍回原处）：拖拽 `onEnd` 原来只更新 DOM 外观，持久化依赖手点「Save Cell Order」按钮；而编辑器的每次单元格操作（添加/保存/删除）都会 `location.reload()`，于是任何一次刷新就恢复了服务端旧顺序。现在拖拽结束**立即静默持久化**（失败仍弹错），并同步刷新 `cellsData` 快照（否则拖拽后再插 cell 会用过期顺序算插入位）

### Added (多模型架构 — 设置页模型选择 + 豆包 Seedream 生图)
- **设置页「模型选择」卡**（用户需求：所有模型都可以在设置里设置大模型的选择）：默认（聊天/兜底）、规划 planner、生成 worker、评分 grader、生图模型五个输入（datalist 建议 + 自由填写）＋ 生图后端下拉。存于 PlatformSetting `ai_models`（DB 覆盖层，优先级最高），留空回退 env/默认、全空复位；保存即时生效（路由每次调用都重读）。API 密钥/提供商仍只读自 .env
- **豆包 Seedream 文生图后端**（默认生图模型 `doubao-seedream-5-0-pro-260628`，密钥读环境变量 `doubao_pic`）：新模块 `apps/ai_agents/image_backends.py`（纯 stdlib urllib，零新依赖）直连火山方舟 Ark `images/generations` 接口，支持 url/b64_json 两种响应、图片即时落盘 `media/images/ai/`（Ark URL 仅 24h 有效）；缺密钥/请求失败/下载失败**自动回退**原有 Manim 静帧路径，永不 500。图片单元格的 AI 门槛放宽为「文本模型密钥 或 doubao_pic 任一」
- `image_generation` 新增 `backend`/`model`/`size`/`watermark` 旋钮（走既有分层：设置页 JSON 文本域 > env > 默认；`ai_models['image_backend'/'image']` 优先于旋钮）

## [1.4.1] - 2026-09-18

### Fixed (建新课无法生成大纲 — 静默空大纲 + 真实 404)
- **AI 大纲静默失败**（用户报障「建立新课无法生成大纲，全是404」）：一次请求 10 章导致响应被输出预算截断，JSON 抢救只捞回单个章节对象，`outline.get('chapters')` 得空列表，任务却发布 `done/chapters:0` —— 页面空大纲 + 无限刷新 + 用户重复建课。修复分四层：
  - 大纲**分批请求**（`outline_batch_size`，默认 3 章/批），单次响应不再触顶；批内不合格（截断/章节缺单元）自动带「上次回答不可用」提示重问（`outline_repair_attempts`）
  - 批次**回填**：planner 是推理模型，思考会吃掉一部分输出预算，某批只回 6/10 是常态 —— 现在按缺口继续追问直到凑齐（每轮都把「本课程已设计章节」清单交给模型，避免后批重复前批主题；重复章节**先剔除再截断**，因此模型重列整份大纲时新章节不会被切掉），一轮毫无新增即停（有界，不会空转）
  - `max_lessons` 改为**纯内容预算**：只决定多少单元生成单元格，不再丢章节/单元 —— 原先「要 10 章」会静默变成 8 章（同一类静默缩水）
  - `_normalize_outline` 容错：包装对象 / 裸数组 / 抢救出的单个章节对象都算数，空大纲**抛错**而不是返回空课程
  - 任务状态改为**回读数据库真实计数**；0 章一律发布 `error`（含「大纲为空」原因），前端据此提示而不是假装成功
  - 大纲页新增「重新生成大纲」（无需重建课程）——`POST /learning/api/courses/<id>/ai-design/`（`course_design_retry`），并把刷新风暴限制为最多 3 次
- **静态 CSS 404**：`templates/base.html` 链接了并不存在的 `static/css/main.css`（static/ 只走 CDN），每次页面加载都产生 404 —— 已删除该链接

### Added
- **每章单元数可控**（用户反馈：AI 生成课程的设置里只有章没有节）：建课表单 / 大纲页重试 / 个人偏好三处都可选「自动（2-4）」或「固定 2-5 个单元/章」；自动范围由 `min_lessons_per_chapter` / `max_lessons_per_chapter` 旋钮控制，固定值写进大纲提示词并按值校验（不达标的章节丢弃后重问）
- **ClassLib 素材来源可指定**（用户反馈：ClassLib 定位要更具体、来源要确定）：`Course.classlib_source`（learning 0003）持久化选定的 notebook（`分类/第X课_….ipynb`），建课表单新增素材下拉（默认「自动匹配全部素材」），大纲页显示来源徽标；大纲、单元内容、知识点兜底三处接地调用都按课程来源限定检索。来源失效（改名/删除）→ 记 warning 并回退全库扫描，永不报错
- **AI 参数设置页结构化**（`course_design`）：从裸 JSON 文本域改为 8 个常用旋钮的结构化表单（每章单元数上下限、每批章节数、重试次数、单元/单元格上限、两档温度）+ 可折叠「高级 JSON」覆盖层（JSON 优先，非法 JSON 拒绝保存）；其余 skill 组维持 JSON 文本域
- 每章单元数新增个人偏好 `default_lessons_per_chapter`（建课表单预填）

### Note
- `CourseDesignAgent`（课程详情页「AI 生成本章」的单元规划）仍保留其硬编码 2-4 单元区间——本次大纲管线只走 `CourseSkill`，该 Agent 不在范围内

## [1.4.0] - 2026-09-17

### Fixed (notebook polish — Jupyter parity)
- **Local kernel import failures**: the dev venv now carries the scientific stack (numpy/matplotlib/pandas, versions synced with docker/kernel/Dockerfile) — ClassLib 科学计算 notebooks run locally; the matplotlib rich-output kernel test now passes for real
- **Editor JS never initialized**: an inline script comment contained the literal `</script>` sequence, which terminates the script block in every browser — the entire notebookEditor Alpine component (edit/save/sort) was dead. Reworded the comment; a template-wide scan found no other occurrences
- Cell type conversion (Jupyter-style) via `update_cell` with `cell_type`, data reset to the new type's defaults, and the version snapshot recording the OLD type so conversions stay restorable

### Added (notebook polish — Jupyter parity)
- CodeMirror 6 in the lesson editor (Python syntax highlighting via an Alpine x-codemirror directive; hidden x-model textarea stays the save-safe source of truth)
- Jupyter-style keyboard shortcuts: editor Ctrl+Enter saves the cell, Shift+Enter runs it; student view Ctrl+Enter runs the selected code cell (click to select, left-border highlight)
- Instructor-run code cells in the editor with rich inline outputs (stream/images/html-sanitized/error tracebacks) and live In[n] execution labels

### Added (v3 sprint 1 — knowledge-point closed loop)
- **知识点覆盖矩阵** (plan v3 1.1): course manage page KP rows show bound-exercise/question counts, submission count and pass rate; zero-coverage KPs get a red「未出题」badge linking to the exercise create form with the KP preselected
- **考试按知识点勾选出题** (1.2): the AI-generate dialog is now a modal with KP checkboxes (select all/clear), count and difficulty; server validates KP ownership and scopes generation to the selection
- **学生知识点掌握度** (2.1): `apps/training/mastery.py` maps latest exercise submissions + submitted exam answers onto KPs (未开始/学习中/已掌握, boundary 70%); My Progress page renders per-course mastery bars with counts
- **薄弱知识点一键练** (2.2): mastery view「去练习」links to the exercise list filtered by `?knowledge_point=`, with a banner and a "请向教师反馈" empty state
- OPTIMIZATION_PLAN upgraded to v3 (usability/functionality-first roadmap, debt table T33-T48); docs refresh (README rewrite, version headers, archived NOTEBOOK_INTERFACE)



### Added
- **知识点数据库 (KnowledgePoint)**: course-scoped knowledge-point model (learning 0002) — the indexed backbone the user asked for. Instructor-triggered AI extraction (per-chapter worker calls) with the grounding chain *lesson text cells → ClassLib related sections → autonomous model knowledge* (no material never means no output), near-duplicate merge, async task + 3s polling, and manual CRUD in the course manage page's new 知识点库 card
- **Knowledge-point-driven generation** (the mechanical fix for duplicate questions): ExamSkill distributes questions across knowledge points distinct-first (one question, one KP — repeats impossible by construction) plus per-question "target knowledge point" prompt injection; `generate_exercises` iterates course KPs one exercise each; exercise AI-draft accepts a knowledge_point_id
- **Exam ↔ course link**: optional `Exam.course` (examination 0003) — the exam create form gains a course select, the manage page shows course + KP badges per question, question edit binds/unbinds KPs, question cloning copies them
- **Exercise ↔ KP binding** (training 0002): create/edit forms gain a KP multi-select (own courses only), drafts preselect the generated KP
- **ClassLib category directories**: notebooks now live under `ClassLib/<category>/` (existing seven → `Python基础程序设计/`); all scanners walk recursively, display names carry the category, traversal whitelist preserved
- `knowledge_extraction` skill knobs in skill_config (temperature/max_tokens/max_points_per_chapter/chapter_char_cap/dedup)

### Changed
- Shared text-similarity util (`apps/ai_agents/skills/text_similarity.py`) now backs exam/exercise/KP dedup — one implementation, same thresholds
- Test suite: 318 → 363 tests; core-module coverage gate still ≥80% (85%)

## [1.3.0] - 2026-09-17

### Added
- **Skill 参数化可调机制** (user feedback): `apps/ai_agents/skill_config.py` exposes every skill's knobs (temperatures, max_tokens, caps, validation toggles, dedup thresholds) in three layers — code defaults ← `AI_SKILL_PARAMS` JSON setting ← per-knob env vars `AI_SKILL_<NAME>_<KEY>`; ExamSkill/ExerciseSkill/CourseSkill all read their knobs through it (documented in DEVELOPER_MANUAL §5.2, .env.example)
- **Celery task-failure alerting** (plan 6.4): `task_failure` signal logs CRITICAL with task id/name/exc — captured by the production file handler and Sentry's logging integration
- Exam web flow, AI audit dashboard banner, task retry policy, quality gates (see 1.3.0 section below)

### Fixed
- **Exam questions repeated 5-6 times** (user feedback): per-question generation had no awareness of previous questions. Two-layer fix — every per-question prompt now carries the already-generated questions as negative examples, and a post-generation SequenceMatcher filter (threshold 0.85, tunable) drops near-duplicates with `duplicates_skipped` reported
- Same duplication fix applied to batch exercise generation (`generate_exercises` passes existing titles + `is_duplicate` guard)
- Lesson heartbeat stale value, Http404 swallowing, instructor submission-detail access, exam draft preview 404, eager-mode Celery retry propagation, start_exam 500, essay `needs_review` consistency (see sprint notes)

### Changed
- Test suite: 160 → ~300 tests; core-module coverage 83% → 85% (CI gate ≥80%)

## [1.2.0] - 2026-09-16

### Security
- **Sandboxed code execution rewritten**: student code runs in an isolated subprocess (default) or Docker container (`CODE_EXECUTION_BACKEND=docker` — network disabled, memory/CPU/PID limits, read-only rootfs, non-root, capabilities dropped). Strict builtins whitelist, AST private-attribute blocking, optional RestrictedPython hardening, enforced timeouts
- **XSS fixes**: json_script for cell data, `escapejs_tick` filter (backtick/`${` breakout), DOMPurify sanitization of rendered markdown, chat `innerHTML` escaping
- **Registration privilege escalation fixed** (student-only self-signup + password validators), login open-redirect fixed, logout POST-only
- **Authorization**: lesson detail/edit, cell execution (enrollment required), unpublished course/exam visibility all enforced
- Hardcoded credentials removed from management commands; API error responses sanitized (DEBUG-gated)

### Fixed
- **Grading correctness**: training submissions read the executor's real result keys (were always-passing due to `0==0`); exam code questions read `passed_tests` (were always 0 points); true/false question accessor typo fixed
- **Cell ordering**: insert/delete/reorder no longer violate the unique constraint (two-phase updates); reorder validates full permutations
- **Exams**: server-side timer enforcement (refresh no longer resets), atomic submit (no double-grading/lock-out races), attempt-number race fixed, per-attempt RNG (no global seed pollution)
- **Points system**: first-pass-only awarding (no farming), hint penalties consistent with actual hint values, atomic counter updates
- Chat history uses the most recent 20 messages; `course_detail` N+1 eliminated; slug collisions for Chinese titles; `video_cell` accepts `manim_generated`; `Enrollment.completed_at` set at 100%; prev/next lesson navigation and progress bar restored
- Production config: wsgi/asgi point to production settings, SECRET_KEY enforced, logs dir auto-created, LOGIN_REDIRECT_URL corrected
- **Reasoning-model compatibility** (DeepSeek reasoner/flash): automatic retry without `temperature` when rejected, ThinkingBlock skipping, retry-without-temperature on thinking-only responses, empty-text clear errors, robust JSON extraction (fences / bare object sequences / missing wrappers), and a two-phase content generation mode (structure request → per-cell short requests) with a markdown-splitting fallback
- `_error_response` self-recursion (any learning API error became a 500 HTML page — e.g. "Unexpected token '<'" seen by browsers) fixed with a regression test

### Added
- **AI multi-provider support**: switch between Anthropic / DeepSeek / custom proxies via `AI_PROVIDER` (`deepseek_Api` env var for DeepSeek keys); agents, chat, and essay grading follow automatically
- **AI notebook tool-use**: the chat assistant queries real ClassLib materials (list/digest/section tools on the shared notebook parser) and cites sources
- **AI generation commands**: `generate_lesson` (optional notebook grounding), `generate_exercises`, `generate_exam` (drafts), `generate_video_script`, `batch_generate_content`, `test_ai_agents`
- **AI tracking & cost control**: `AIGenerationHistory` audit log, daily cost limit enforcement, response caching
- **Certificates**: PDF generation (reportlab + STSong-Light CJK), on-demand download, public verification-code page
- **Video pipeline**: Manim script validator + rendering engine (real-render verified), VideoAgent fixes
- **Celery integration**: eager-by-default task wiring with graceful fallback; grading via worker when a broker is configured
- **Cell version restore** endpoint; `export_notebook` command; pytest configuration (69 tests)

### Changed
- Requirements pruned to used dependencies and aligned with the dev environment; HTMX/CodeMirror dead CDN includes removed; TIME_ZONE=Asia/Shanghai
- Documentation: `docs/USER_MANUAL.md`, `docs/DEVELOPER_MANUAL.md`, rewritten README

## [1.1.0] - 2026-01-23

### Added

#### Learning Class
- **Notebook Import Feature**: Import Jupyter notebooks (.ipynb) with automatic chapter and lesson detection
- **Cell Handlers**: Modular architecture for different cell types (text, code, image, video)
- **Enhanced Content Management**: Management commands for loading course content
- **Version Control**: Track cell edit history with restore capability

#### Training Class
- **Dual-Mode Testing**: Support for both stdin/stdout and function-based testing
- **Enhanced Code Executor**: Improved test execution with better error handling
- **Training Agent**: AI-powered exercise generation with test cases and hints

#### Examination Class
- **Complete Implementation**: Full examination system with timed assessments
- **Multiple Question Types**: Support for multiple choice, coding, and short answer questions
- **Examination Agent**: AI-powered question generation and evaluation
- **Results Analytics**: Detailed performance analysis and scoring
- **Status Tracking**: Track exam status (draft, published, archived)

#### AI Chat Assistant
- **Interactive Chat Interface**: Real-time Q&A with AI learning assistant
- **Conversation History**: Save and manage multiple chat sessions
- **AJAX-Based UI**: Smooth conversation experience without page reloads
- **Resource Recommendations**: AI suggests relevant learning materials from ClassLib
- **Context-Aware Responses**: AI understands student learning needs and progress

#### AI-Powered Features
- **Base Agent Class**: Shared functionality for all AI agents
- **Learning Agent**: Generates lesson content and code examples
- **Training Agent**: Creates coding exercises with test cases
- **Examination Agent**: Generates exam questions and evaluates answers
- **Custom API Support**: Configure custom LLM API endpoints (ANTHROPIC_BASE_URL)

### Changed

- **Code Executor**: Refactored to support both stdin/stdout and function-based testing modes
- **Test Case Format**: Flexible test case format supporting both input/output and function evaluation
- **AI Service**: Enhanced with support for custom API base URLs
- **Settings Configuration**: Added comprehensive AI/LLM configuration options

### Fixed

- **Template Syntax Error**: Fixed Django template filter syntax in course_detail.html
- **TypeError in ExerciseDetailView**: Fixed query slicing issue causing type errors
- **Completed Lessons Count**: Fixed calculation and display of completed lessons
- **Chat API Integration**: Fixed environment variable loading for Anthropic API
- **Code Execution**: Fixed stdin input handling in RestrictedPython mode

## [1.0.0] - 2025-12-15

### Added

#### Core Features
- **Authentication System**: User registration, login, and role-based access control
- **Custom User Model**: Extended user model with student/instructor/admin roles
- **Student Profiles**: Profile with points, experience level, and streak tracking

#### Learning Class
- **Jupyter-Style Interface**: Cell-based content with text, code, image, and video support
- **Course Structure**: Organize content into courses → chapters → lessons
- **Cell Management**: Create, edit, delete, and reorder cells
- **Code Execution**: Execute Python code cells with RestrictedPython
- **Progress Tracking**: Track lesson completion and time spent

#### Training Class
- **Coding Exercises**: Create programming challenges with descriptions
- **Auto-Grading**: Automated test case execution and scoring
- **Progressive Hints**: Multi-level hint system with point penalties
- **Submission History**: Track all student submissions and attempts
- **Difficulty Levels**: Beginner, intermediate, and advanced exercises

#### Code Execution Engine
- **RestrictedPython**: Safe code execution with sandboxing
- **Security Features**: Restricted imports, no file I/O, no network access
- **Resource Limits**: Timeout controls and output truncation
- **Test Execution**: Run test cases against student code

#### User Interface
- **Responsive Design**: Bootstrap 5 with mobile-friendly layout
- **CodeMirror Editor**: Syntax highlighting for Python code
- **Markdown Support**: Rich text formatting with KaTeX for math
- **Drag-and-Drop**: SortableJS for cell reordering

### Technical Stack
- Django 5.0 web framework
- Python 3.11+
- SQLite database (development)
- Bootstrap 5 UI framework
- Alpine.js for reactive components
- HTMX for dynamic updates

---

## Version History

- **[1.1.0]** - 2026-01-23 - AI features, examination class, enhanced code execution
- **[1.0.0]** - 2025-12-15 - Initial release with learning and training classes

---

**Note**: For detailed commit history, see the Git log or GitHub releases page.
