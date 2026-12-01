# 考题库 AI 提取与 QKV 索引规划（v4 主线）

> 版本：v4.0 ｜ 日期：2026-12-02 ｜ 适用代码库：v1.4.5
> 定位：考题库 AI 提取问题的专项规划（用户指示：**最重要的是考题库的 AI 提取问题**，通过数据库管理建立合理的 QKV，方便 AI 提取）。执行记录与 v3 同机制（OPTIMIZATION_PLAN 第 6 章），完成后逐项 ✅。

## 0. 问题诊断（现状盘点）

| # | 现状 | 对 AI 提取的阻碍 |
|---|------|------------------|
| 1 | `Question` 挂在 `Exam` 下（FK CASCADE）——题目**不能脱离考试独立存在** | 没有「题库」这一层：AI 只能逐考试遍历，无法跨考试检索/复用 |
| 2 | 知识绑定（KP M2M）、质量评估（quality_*）、难度校准（difficulty）已具备 | 但这些 QKV 要素**分散在多个表**，没有统一的查询面 |
| 3 | 作答统计（正确率/样本）每次在视图里**现算**（`InstructorExamListView` 内聚合） | AI 抽题无法按「通过率区间」过滤 |
| 4 | 跨卷去重只有 `text_similarity.py` 的 SequenceMatcher（生成时逐题比对） | 无规范化指纹，全库查重要全量两两比对 |
| 5 | 跨考试复用只有「克隆」（`import_exam_questions` 复制题目） | 复用=制造副本，题库无限膨胀 |

**QKV 含义**（本规划定义）：

- **Q（Question）**：题目的规范化本体（题干 + 题型 + 答案/测试用例，`question_ai.question_to_dict` 已有序列化）
- **K（Knowledge）**：知识点（`knowledge_points` M2M）+ 所属课程 + 难度
- **V（Value）**：质量分/结论、作答统计（样本/正确率）、**规范化指纹**（去重）、更新时间——让 AI 能按条件「提取」而非盲扫

## 1. 数据库优化设计（QKV 索引）

新增 **`QuestionIndex`**（examination 表，一行一题）：

| 字段 | 角色 | 说明 |
|------|------|------|
| `question` OneToOne | Q 本体 | 指向 Question（CASCADE） |
| `course` FK(SET_NULL) | K | 反规范化：exam.course（无则取首个 KP 的课程） |
| `kp_ids` JSONField | K | 知识点 id 快照（展示/注入用；过滤走 M2M join，避免 SQLite JSON 查询） |
| `difficulty` | K | 与 Question.difficulty 同步 |
| `quality_score` / `quality_verdict` | V | 质量评估快照 |
| `fingerprint` CharField(64, 索引) | V | 规范化指纹：`sha1(归一化题干 + 题型)`——跨卷查重的 O(1) 入口 |
| `answer_total` / `answer_correct` | V | 作答统计快照（信号刷新） |
| `updated_at` | V | 变更时间 |

**同步机制**（不侵入既有落库路径）：

- `Question.post_save` → 同步索引行（题干/难度/质量/指纹/课程）
- `Question.knowledge_points` m2m_changed → 刷新 `kp_ids`
- `ExamAnswer.post_save` → 刷新 `answer_total`/`answer_correct`（单题聚合一次）
- 管理命令 `rebuild_question_index`：全量重建（幂等，兜底任何信号漏失）

**AI 提取统一入口**：`apps/examination/question_bank.py`（纯查询层，DB 免模型）——`query_questions(kp_ids / course / difficulty / min_quality / pass_rate 区间 / 排除列表 / limit)`、`find_duplicates(question)`（指纹命中）、`near_duplicates(text, threshold)`、`stats_for(question)`。所有 AI 抽题（ExamSkill 改造、组卷命令、未来的题库检索）都走这一层。

## 2. 分阶段实施

### Phase 1（本规划首批 ✅ 2026-12-02）
`QuestionIndex` 表 + 信号同步 + `rebuild_question_index` 命令 + `question_bank.py` 查询层 + 测试 + 文档。**不改动任何既有页面与命令行为**——纯增量地基。

### Phase 2（✅ 2026-12-02）：题目跨考试复用（题库一级化）
- `Question.exam` 改 `null=True`（题库题 exam 为空）；`Question.source_question` 自引用（克隆出处溯源）
- **实现决策（克隆语义）**：题库题 = `exam=None` 的独立副本；考试使用题库题 = `use_in_exam` 克隆进卷内（`_clone_question` 深拷贝题型详情行 + 知识点 M2M + 难度，**不走 `save_generated_questions`**——其难度硬编码 medium）。真共享语义（一题多卷引用 + 分值下沉 through 表）推迟：需动分值与全部查询路径，收益与风险不成比例，见本文件 4. 风险与护栏
- **幂等入库**：`promote_to_bank` 按指纹查重（同指纹题库题已存在则返回既有）；命令 `promote_exam_to_bank --exam-id N` 整卷入库（新增/复用计数）
- 索引课程回退：题库题无 exam → `course` 取首个知识点的课程（信号层）
- 既有行为零回归：`exam.questions`（FK）自动排除题库题；`get_total_points`/判分/视图全部不受影响
- 测试 6 个：入库克隆完整性（题型行/难度/知识点/出处）、指纹幂等、取用克隆与出处、非题库题拒绝、bank_only 查询、命令幂等

### Phase 3：AI 提取深化（生成前先查题库 ✅ 2026-12-02 / 看板 ⏳）
- ✅ **生成前先查题库**：`generate_exam_questions_task` 为每个目标知识点调用 `bank_candidate_text`（QKV 条件：该 KP × 质量 ≥60 × 题库题，限 3 条）→ 作为 `bank_material` 传入 `ExamSkill.run`——**Skill 层保持 DB-free**，素材由调用方取（沿用 CourseSkill 接地模式）；逐题提示词注入「Reference questions from the course question bank（借鉴风格与覆盖，勿逐字复制）」
- ✅ **指纹去重替代兜底**：生成后 `fingerprint_exists_in_course` 机械去重——同课程（题库或任何考试）已存在同指纹题目即丢弃并计入 `duplicates_skipped`（负面清单仍保留，机械兜底在其上叠加）；跨课程同题不视为重复
- ⏳ **题库看板**：教师/管理员视角覆盖矩阵（KP × 题量 × 质量分布 × 通过率带）——待排期（T57）

### Phase 4（✅ 2026-12-02）：题库管理 UI
- 教师「题库」页 `/examination/bank/`（考试管理页入口）：**覆盖看板**（各课程题库题数 + 平均质量徽标，T57）+ **QKV 筛选浏览**（课程/知识点/难度/质量门槛/题干搜索）+ 题目行徽标（题库 or 所属卷、质量、通过率带、知识点）
- 「**入库**」按钮（`bank_promote_question`，指纹幂等，外课题目 403）；「**克隆到考试**」按钮（`bank_clone_to_exam`，非题库题 400、他人考试 403）
- 管理后台 QuestionIndex 只读视图未做（数据审计可用命令与页面替代，后续有需要再补）

## 3. 验收标准（每阶段）

沿用 OPTIMIZATION_PLAN 执行机制：能写测试的场景必须写测试；模板 JS 改动做渲染语法验证；语义化 commit 引用编号（T53 起）；CHANGELOG/手册/CLAUDE.md 同步；无密钥环境全量测试保持绿色。

## 4. 风险与护栏

- **信号同步性能**：ExamAnswer.post_save 每笔作答一次聚合更新——单题聚合查询有索引，规模可控；若未来作答量大可改为 Celery 批量刷新（Phase 3 评估）
- **SQLite JSON 查询**：过滤一律走 M2M join 与普通列，JSON 字段仅做快照展示——避免后端差异
- **既有行为零回归**：Phase 1 只新增不改；Phase 2+ 的语义变更必须带迁移与回归测试
