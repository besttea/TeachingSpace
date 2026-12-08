# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Python Learning Platform** - A Django-based web application for teaching and learning Python programming with three main sections:

1. **Learning Class**: Jupyter-style notebook interface with cell-based content (text, code, images, videos). Students and instructors can create, edit, and arrange content cells interactively. AI agent generates lessons, exercises, and educational videos using Manim (mathematical animation library).

2. **Training Class**: Coding exercises with auto-grading, hints, difficulty levels, and submission history. AI agent generates exercises and progressive hints. Uses notebook-style interface for exercise description and code submission.

3. **Examination Class**: Timed assessments with multiple question types, results analytics, and certificate generation. AI agent generates exam questions and evaluates student submissions with detailed feedback.

### Notebook-Style Interface

The platform adopts a **Jupyter-like cell-based interface** for maximum flexibility and interactivity:

- **Text Cells**: Markdown-based text with rich formatting, LaTeX math support
- **Code Cells**: Interactive Python code editor with execution and output display
- **Image Cells**: Upload or embed images with captions and annotations
- **Video Cells**: Embedded videos (YouTube, Vimeo) or AI-generated Manim animations
- **Manim Animation Cells**: 自写/粘贴 Manim 程序（CodeMirror 编辑，`cellData.script`）+ AI 生成/修改程序（`VideoSkill.generate_script`，指令式）+ 本地渲染（`render_cell_manim_task`，不消耗 AI 密钥）——描述文本存 `cellData.prompt` 随单元格保存
- **Cell Operations**: Add, delete, reorder, split (光标处拆分), merge (相邻多选合并，文本/代码/混合), type conversion, version restore
- **Collaborative Editing**: Real-time updates for instructor-student interaction
- **Version Control**: Track changes and restore previous versions

## Technology Stack

- **Backend**: Django 5.0 (Python web framework)
- **Database**: SQLite (development), PostgreSQL (production) with JSONField for cell storage
- **Frontend**: Django Templates + Bootstrap 5 + Alpine.js + HTMX
- **Notebook Interface**:
  - **SortableJS**: Drag-and-drop cell reordering
  - **CodeMirror 6**: Code cell editor with Python syntax highlighting
  - **Marked.js**: Markdown rendering for text cells
  - **KaTeX/MathJax**: LaTeX math equation rendering
  - **Prism.js**: Syntax highlighting for output
- **Code Execution**: Docker containers (for security) + RestrictedPython (for simple cases)
- **Video Generation**:
  - **Manim Community Edition**: Generate mathematical animations and educational videos
  - **FFmpeg**: Video encoding and processing
- **Task Queue**: Celery + Redis (for async operations, video generation)
- **PDF Generation**: WeasyPrint (for certificates)
- **File Storage**:
  - Local filesystem (development)
  - S3-compatible storage (production) for images and videos
- **AI/LLM Integration**: Anthropic Claude API (for content generation and evaluation)
  - **Learning Agent**: Generates lessons, explanations, code examples, and Manim video scripts
  - **Training Agent**: Creates coding exercises, test cases, and hints
  - **Examination Agent**: Generates exam questions and evaluates student answers
  - **Video Agent**: Generates Manim animation scripts from lesson content

## Project Structure

```
teaching_space/
├── config/                    # Django project configuration
│   ├── settings/
│   │   ├── base.py           # Common settings
│   │   ├── development.py    # Development settings
│   │   └── production.py     # Production settings
│   ├── urls.py               # Root URL configuration
│   ├── wsgi.py
│   └── asgi.py
├── apps/
│   ├── accounts/             # User authentication & profiles
│   ├── learning/             # Learning Class (courses, lessons)
│   │   ├── models.py         # Course, Lesson, Cell models
│   │   ├── views.py          # Notebook interface views
│   │   ├── serializers.py    # Cell CRUD API serializers
│   │   └── cell_handlers/    # Cell type handlers
│   │       ├── text_cell.py
│   │       ├── code_cell.py
│   │       ├── image_cell.py
│   │       ├── video_cell.py
│   │       └── manim_cell.py
│   ├── training/             # Training Class (exercises, submissions)
│   ├── examination/          # Examination Class (exams, certificates)
│   ├── code_runner/          # Code execution engine
│   ├── video_generator/      # Manim video generation
│   │   ├── manim_engine.py   # Manim script executor
│   │   ├── script_validator.py # Validate Manim scripts
│   │   ├── templates/        # Manim scene templates
│   │   └── output/           # Generated video files
│   ├── ai_agents/            # AI agent system for content generation
│   │   ├── learning_agent.py    # Lesson & exercise generator
│   │   ├── training_agent.py    # Exercise & hint generator
│   │   ├── examination_agent.py # Question & evaluation agent
│   │   ├── video_agent.py       # Manim script generator
│   │   ├── base_agent.py        # Base AI agent class
│   │   └── prompts/             # Prompt templates
│   └── core/                 # Shared utilities
├── templates/                # Django HTML templates
│   ├── notebook/             # Notebook interface templates
│   │   ├── notebook_editor.html
│   │   ├── cell_text.html
│   │   ├── cell_code.html
│   │   ├── cell_image.html
│   │   └── cell_video.html
├── static/                   # Static files (CSS, JS, images)
│   ├── js/
│   │   ├── notebook.js       # Notebook interface logic
│   │   ├── cell_manager.js   # Cell operations (add, delete, reorder)
│   │   ├── code-editor.js    # CodeMirror integration
│   │   └── markdown-renderer.js # Markdown + LaTeX rendering
├── media/                    # User-uploaded files
│   ├── images/               # Cell images
│   ├── videos/               # Generated and uploaded videos
│   └── notebooks/            # Exported notebooks
└── docker/                   # Docker configuration files
```

## Common Development Commands

### Environment Setup

```bash
# Activate virtual environment (Windows)
venv\Scripts\activate

# Activate virtual environment (Linux/Mac)
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### Database Commands

```bash
# Create migrations
python manage.py makemigrations --settings=config.settings.development

# Apply migrations
python manage.py migrate --settings=config.settings.development

# Create superuser
python manage.py createsuperuser --settings=config.settings.development
```

### Running the Development Server

```bash
# Run development server
python manage.py runserver --settings=config.settings.development

# Run on specific port
python manage.py runserver 8080 --settings=config.settings.development
```

### Testing Commands

```bash
# Run all tests
pytest

# Run specific app tests
pytest apps/accounts/tests/

# Run with coverage
pytest --cov=apps
```

### AI Agent Commands

```bash
# Generate lesson content for a topic (saved as Course→Chapter→Lesson→Cells)
python manage.py generate_lesson "Variables and Data Types" --difficulty beginner --settings=config.settings.development

# Ground the lesson in real ClassLib notebook material (uses the shared parser)
python manage.py generate_lesson "数字常量" --notebook 第一课_基本数据结构.ipynb --section 1.1 --settings=config.settings.development

# Generate coding exercises (function-based test cases + hints)
python manage.py generate_exercises --topic "Functions" --count 5 --difficulty intermediate --settings=config.settings.development

# Generate exam questions (saved as DRAFT — instructor must review/publish)
python manage.py generate_exam --course python-basics --question-count 20 --settings=config.settings.development

# Rebuild the QKV question index (v4 Phase 1 — idempotent full resync)
python manage.py rebuild_question_index --settings=config.settings.development

# Export anonymized teaching-experiment data (paper support, T69)
python manage.py export_teaching_data --output teaching_data --settings=config.settings.development
```

Planned (not yet implemented): `generate_video_script`, `render_manim_video`, `batch_generate_content`, `test_ai_agents`.

### Notebook & Video Commands

```bash
# Parse a ClassLib notebook into an AI-friendly digest (shared material parser)
python apps/core/notebook_parser.py "ClassLib/Python基础程序设计/第一课_基本数据结构.ipynb"
# Full structured JSON / section-grouped / learning-app Cell payloads
python apps/core/notebook_parser.py "ClassLib/Python基础程序设计/第一课_基本数据结构.ipynb" --format json|sections|cells
# PPT 课件同样可解析——先一次性转出文本伴侣文件（Windows + PowerPoint，幂等）：
powershell -File scripts/convert_classlib_ppts.ps1
python apps/core/notebook_parser.py "ClassLib/钢结构/01.ppt.slides.txt" --format digest

# 课程教学大纲（.docx）解析为建课总纲（见 .claude/skills/outline-reader）
python apps/core/notebook_parser.py "ClassLib/工程软件及应用/A252018_2024工程软件及应用大纲2020版本_拔尖班.docx"
python apps/core/notebook_parser.py "ClassLib/工程软件及应用/A252018_2024工程软件及应用大纲2020版本_拔尖班.docx" --format json

# Export notebook to various formats
python manage.py export_notebook --lesson-id 1 --format json --settings=config.settings.development
python manage.py export_notebook --lesson-id 1 --format pdf --settings=config.settings.development

# Import notebook from JSON
python manage.py import_notebook --file notebook.json --course-id 1 --settings=config.settings.development

# 共享课程数据包（用户需求：本地课程推送进仓库分支，他人 clone 一键部署）
python manage.py export_course_data --settings=config.settings.development        # -> seed_data/courses/*.json + seed_data/media/
python manage.py load_course_data --instructor <既有教师用户名> --settings=config.settings.development   # 幂等重建、绝不创建用户

# Generate video from existing lessons
python manage.py batch_generate_videos --course-id 1 --settings=config.settings.development

# Clean up old video renders
python manage.py cleanup_videos --older-than 30 --settings=config.settings.development

# Optimize images in cells
python manage.py optimize_cell_images --settings=config.settings.development
```

## Key Architecture Decisions

### Custom User Model
- **Location**: `apps/accounts/models.py`
- **Model**: `User` (extends AbstractUser)
- **Important**: The custom User model is referenced as `AUTH_USER_MODEL = "accounts.User"` in settings
- All user-related operations should use this custom model

### Django Apps Structure
- Each app in the `apps/` directory has its `name` configured as `apps.<app_name>` in `apps.py`
- Example: `AccountsConfig.name = "apps.accounts"`
- This ensures proper module resolution

### Settings Organization
- **Base settings**: `config/settings/base.py` - Common configuration
- **Development settings**: `config/settings/development.py` - SQLite, debug mode
- **Production settings**: `config/settings/production.py` - PostgreSQL, security hardening
- Use `--settings=config.settings.development` flag when running manage.py commands

### Notebook-Style Interface Architecture
- **Cell-Based Model**: Each lesson is composed of multiple cells stored as JSON
  - `Cell` model with polymorphic type field (text, code, image, video, manim)
  - JSONField stores cell-specific data (markdown content, code, image URL, video URL)
  - Order field for sequence management
  - Version tracking for edit history
- **Frontend Implementation**:
  - SortableJS for drag-and-drop cell reordering
  - Alpine.js for reactive cell state management
  - HTMX for dynamic cell CRUD without page reload
  - CodeMirror 6 for code cells with Python syntax
  - Marked.js + KaTeX for text cells with math support
- **Real-time Collaboration** (Future):
  - WebSocket connection for live updates
  - Operational Transform (OT) for conflict resolution
  - User presence indicators
- **Export/Import**:
  - JSON format compatible with Jupyter notebooks (.ipynb)
  - Export to PDF, HTML, or standalone Python script
  - Import from .ipynb files with cell conversion

### Jupyter Kernel Sessions (learning class execution)

- The learning class runs code in **real ipykernel sessions** (`apps/learning/jupyter_kernel.py`): per (user, lesson) kernel with persistent variables, rich outputs (matplotlib images, tracebacks), execution counts; idle reaping + LRU cap; restart endpoint.
- Two backends: `local` (dev-only subprocess kernel) and `docker` (`teaching-space-kernel` image, ZMQ ports published on 127.0.0.1 only, resource-capped). Production MUST use docker (`JUPYTER_KERNEL_BACKEND=docker`).
- Timeouts: interrupt first (Windows interrupts are unreliable → automatic kernel restart fallback, already implemented).
- Security boundary: the learning kernel is FULL Python inside a container (Colab-style); the strict sandbox (`apps/code_runner`) remains the only executor for training/exam grading. Never swap these.
- Frontend renders kernel outputs with textContent / DOMPurify only (no raw innerHTML of kernel text).

### Notebook Material Parsing (ClassLib → content)

- **Shared parser**: `apps/core/notebook_parser.py` (pure stdlib, no Django dependency) is the single source of truth for parsing ClassLib materials (category directories, scanned recursively). Management commands and the Claude Code skills `.claude/skills/notebook-reader/` (notebooks/slides) and `.claude/skills/outline-reader/` (教学大纲) use it.
- **Three material kinds**: `.ipynb` notebooks (original path); PowerPoint-derived `.ppt.slides.txt` companions (`parse_slides_txt`; produced once by `scripts/convert_classlib_ppts.ps1` via PowerPoint COM, idempotent, UTF-8 BOM script); and `.docx` course outlines (`parse_outline_docx`, stdlib zipfile+ElementTree — course metadata, goals↔毕业要求 support table, 教学内容/课内实践 tables, 学时分配, 课程思政, assessment rules, embedded 知识图谱). A `<课件>.ppt` next to its `<课件>.ppt.slides.txt` is a first-class material: chat tools can list/read/ground it, the course-create form's 素材来源 dropdown lists it, and `find_related_sections` accepts it as a pinned source; a PPT without a companion stays invisible. A teaching outline is the **建课总纲**: chapter skeleton + hours + goals come from the outline, lesson content then grounds in notebooks/PPT (大纲定骨架，素材定血肉).
- Grounding matching: section-title overlap first (5/3/2 points), then a conservative body fallback (exact query in body +2, all tokens in body +1) so slide decks whose first line is a chapter banner still ground correctly.
- Conventions it understands: `第X章` chapter headings (Chinese numerals OK), `X.Y 标题` lesson sections, `X.Y.Z` subsections; noise cells (LaTeX symbol tables, pasted README pages, `!pip` cells, TOC links, empty cells) are flagged and excluded from AI-generated content.
- Management commands `import_notebook` (splits into lessons at X.Y headings) and `load_notebook_data` (single lesson) share it; both are idempotent (re-run clears and rebuilds cells) and never create users with hardcoded passwords.
- **In-app AI tool use**: the chat assistant (`apps/chat/ai_service.py`) calls the parser through Anthropic tool-use tools defined in `apps/chat/notebook_tools.py` (`list_notebooks` / `get_notebook_digest` / `get_notebook_section` — ClassLib materials; `get_course_digest` / `get_course_section` — published platform courses, T52). Tools are safe server-side functions (filename whitelist, size caps, noise filtering; course tools expose published courses only — drafts never leak to students); the model only picks tool + arguments. AI agents reuse this layer when wired up.
- **新建课程文件上传（素材建课）**: the course-create form accepts an uploaded material and builds the course by file type — the app-side mirror of the skills: `.docx` 大纲 → chapter skeleton from the teaching table (content filled later via 「AI 生成本章」); `.ipynb` 讲义 → chapters + lessons + cells imported (noise dropped, draft status); `.ppt`/`.pptx` 课件 → grouped into lessons by 第X章 / X.Y headings (converted via `convert_classlib_ppts.ps1 -InputFile`, Windows + PowerPoint) or a direct `.ppt.slides.txt` upload. Implementation: `apps/learning/material_import.py`; uploads land in `media/uploads/materials/` and are recorded in `Course.uploaded_material` (learning 0007). Grounding follows: `course_source(course)` picks ClassLib pin → upload (`upload:<path>`) → auto-match; `find_related_sections` reads uploaded outlines via `OutlineDoc.to_sections()` (teaching rows become pseudo-sections), so AI generation grounds on the upload with zero special-casing.

### Video Generation Architecture
- **Manim Integration**:
  - Manim Community Edition for mathematical animations
  - Python-based scene generation from scripts
  - Render queue managed by Celery for async processing
  - Multiple quality levels (low/medium/high) for different use cases
- **AI-Generated Video Scripts**:
  - Video Agent generates Manim Python code from lesson content
  - Script validation before execution (syntax check, security)
  - Template-based generation for common animation patterns
  - Scene composition: intro → content → examples → summary
- **Video Storage**:
  - Local filesystem for development
  - S3/CloudFront for production (CDN delivery)
  - Video metadata stored in database (duration, resolution, file size)
  - Thumbnail generation for preview
- **Rendering Pipeline**:
  1. AI generates Manim script → 2. Validate script → 3. Queue Celery task →
  4. Execute Manim in isolated environment → 5. Encode with FFmpeg →
  6. Upload to storage → 7. Update database → 8. Notify user
- **Video Cell Display**:
  - HTML5 video player with custom controls
  - Lazy loading for performance
  - Fallback to YouTube/Vimeo embed if URL provided
  - Interactive annotations (future: clickable timestamps)

### Code Execution Security
- **Subprocess isolation**: User code runs in a fresh `python -I` subprocess — never inside the Django process ([apps/code_runner/executor.py](apps/code_runner/executor.py))
  - Hard wall-clock timeout enforced by the parent (kills the subprocess)
  - Strict builtins whitelist: no `__import__` except a small module allowlist (math/random/json/re/collections/...), no `open`/`eval`/`exec`/`compile`, no introspection (`type`/`getattr`/`dir`)
  - AST check rejects access to `_`-prefixed attributes (blocks `().__class__.__mro__` gadget chains)
  - Optional RestrictedPython hardening: installing the package (already in requirements.txt) strengthens compilation automatically
  - Known limitation: the subprocess runs as the same OS user (file/network access at OS level possible); full isolation requires the Docker mode (stub `_execute_docker`)
- **RestrictedPython**: Optional hardening layer for code compilation (used when installed)
- **Security measures**: Network disabled, memory limits, CPU quotas, timeout enforcement (planned for Docker mode)

### AI Agent Architecture
- **AI Harness**（`apps/ai_agents/harness.py`，DeepSeek-harness 模式，所有 AI 调用的唯一通道）：
  - 角色→模型路由：`planner`（推理规划，默认 deepseek-reasoner）/ `worker`（内容生成，默认 deepseek-flash）/ `grader`（评分校验，默认随 provider）——由 `AI_PLANNER_MODEL` / `AI_WORKER_MODEL` / `AI_GRADER_MODEL` 配置；
  - 每角色**回退链**（`AI_FALLBACK_MODELS`，逗号分隔）；单次失败自动切换下一模型；
  - 内置推理模型兼容：temperature 拒绝重试、ThinkingBlock 跳过、思考耗尽预算去 temperature 重试、`_extract_json` 容错（围栏/裸对象序列/丢包装）、每次调用审计入库（`harness:<model>` 记入 AIGenerationHistory）。
- **Skills 层**（`apps/ai_agents/skills/`，AI 落地的生产管道，DB-free、可测）：
  - `CourseSkill`：大纲(planner) → 逐单元两阶段内容(worker) → Markdown 降级；素材接地（ClassLib `find_related_sections`）；
  - `ExerciseSkill`：生成(worker) → **沙箱验证** → 失败注入反馈修复循环（≤2 次）→ 返回验证状态；
  - `ExamSkill`：题型分布(planner) → 逐题短请求(worker) → 代码题沙箱验证。
- **BaseAgent 是 harness 之上的薄适配层**：`generate/generate_json` 签名不变（新增 `role` 参数），既有 Agent（Learning/Training/Examination/CourseDesign/Video）与调用方零改动。
- 管理命令（`generate_lesson`/`generate_exercises`/`generate_exam`）已切换到 Skills；教学台流程继续走 Agent（经 harness 自动获得角色路由与回退）。
- **推理模型兼容**（`BaseAgent.generate`/harness 内置）：见上；两阶段内容生成是长内容（课程单元/整卷）的标准模式（`LearningAgent.generate_lesson_content` 与 `CourseSkill` 均实现）。
- **Instructor AI flow**：课程详情页（教师工作区）有 per-chapter 「AI 生成本章」 (plans lessons when empty via `CourseDesignAgent.design_chapter_lessons`, then fills content per lesson) and per-lesson 「AI 生成/重新生成」 buttons; creation form has AI-assisted outline design; all generation auto-grounds in ClassLib material via `find_related_sections`. **单元格级指令式 AI**（2026-12-03）：文本/代码单元格输入框为**指令**（非主题），`cell_ai_text/code` 端点结合小节上下文（`_cell_ai_context`：课程/章节/小节 + 前序单元格 + 素材接地）与当前内容走 `TextSkill/CodeSkill.revise`（返回完整更新内容）；**课程简介/封面 AI**：`instructor-course-ai-description`（`CourseSkill.describe`，基于真实章节结构）+ `instructor-course-ai-cover`（`ImageSkill` Seedream/Manim 回退 → course_thumbnails）；**Manim 单元格 AI**：`cell-ai-manim`（`VideoSkill.generate_script` 生成/修订）+ `cell-manim-render`（本地渲染任务，无 AI 密钥要求）。
- **Base Agent Class**: `apps/ai_agents/base_agent.py` - Common functionality for all AI agents
  - API client management (Anthropic Claude)
  - Error handling and retry logic
  - Token usage tracking
  - Response validation
- **Specialized Agents**:
  - **Learning Agent** (`learning_agent.py`): Generates lesson content, explanations, code examples
  - **Training Agent** (`training_agent.py`): Creates exercises, test cases, hints, and solutions
  - **Examination Agent** (`examination_agent.py`): Generates questions, evaluates answers, provides feedback
  - **Video Agent** (`video_agent.py`): Generates Manim animation scripts from lesson topics and content
- **Prompt Engineering**: Structured prompts in `apps/ai_agents/prompts/` directory
  - Templates for different content types
  - Context-aware generation based on difficulty level
  - Few-shot examples for consistency
- **Content Validation**: Generated content is validated before saving to database
  - Code syntax verification
  - Test case execution
  - Content quality checks
- **Async Processing**: AI generation tasks run asynchronously via Celery to avoid blocking
- **Caching Strategy**: Cache frequently requested generations to reduce API calls and costs
- **Documentation**: See `apps/ai_agents/README.md` for detailed usage and examples

## AI Agent Workflow

### Content Generation Flow

1. **Request Initiation**
   - Instructor or system triggers content generation
   - Request saved to `AIGenerationRequest` model with status "pending"
   - Task queued in Celery with priority

2. **Agent Processing**
   - Appropriate agent selected (Learning/Training/Examination)
   - Prompt template loaded with context variables
   - API request sent to Anthropic Claude
   - Response streamed or received in full

3. **Content Validation**
   - Syntax validation for code blocks
   - Test case execution for exercises
   - Quality scoring algorithm applied
   - Results saved to `ContentValidation` model

4. **Storage & Review**
   - Valid content saved to respective model (Lesson/Exercise/Question)
   - Generation history logged with token usage and cost
   - If validation fails, retry with adjusted prompt or flag for manual review
   - Critical content (exams) queued for instructor approval

5. **Monitoring & Analytics**
   - Track success rate per agent and content type
   - Monitor API costs and token usage
   - Analyze generation time and quality scores
   - Update prompt templates based on performance

### Example Workflows

**Instructor Generates a Lesson:**
```
Instructor → Form Submit → Celery Task → Learning Agent →
Claude API → Validation → Save Lesson → Notify Instructor
```

**Batch Generate Course Content:**
```
Admin → Batch Command → Multiple Celery Tasks → Agents Process →
Validation Pipeline → Database Storage → Report Generated
```

**Student Exam Evaluation:**
```
Student Submits → Examination Agent → Claude API →
Evaluate Answer → Calculate Score → Generate Feedback → Save Result
```

## Database Models

### Accounts App
- `User`: Custom user model with user_type (student/instructor/admin)
- `StudentProfile`: Extended profile with points, experience level, streak tracking
- `Notification`: Lightweight in-app notifications (T40) — async AI tasks write on completion/failure (`apps/core/notifications.py` is the single write path); navbar bell badge + list page + mark-read

### Learning App (✅ Implemented)
- `Course`: Course container with difficulty levels
- `Chapter`: Sections within courses
- `Lesson`: Notebook-style lesson container
  - Title, description, course/chapter relationship
  - Status (draft, published, archived)
  - Version tracking
  - Export format preferences
- `KnowledgePoint`: Course-scoped knowledge points (the indexed backbone for exercise/exam generation)
  - Course FK + optional chapter link, title/description/difficulty/order, unique per course
  - `prerequisites` M2M self (T35): AI-suggested (PrereqSkill, planner role, suggest-only) + instructor-confirmed; all write paths guarded by `prereq_would_cycle` (cycles can never be stored); student course page renders the learning path with mastery states + unmet-prerequisite highlights
  - AI extraction via `extract_knowledge_points_task` (T64: **逐小节提炼** — one worker call per lesson: section text → ClassLib grounding → autonomous by title; chapters without sections fall back to one chapter-level call; grounding chain: lesson cells → ClassLib → autonomous), instructor-reviewed CRUD in the course manage page
  - `Exercise.knowledge_points` / `Question.knowledge_points` M2M + `Exam.course` FK; ExamSkill distributes questions across KPs distinct-first (mechanical dedup)
- `Cell`: Individual content cells within lessons (Jupyter-style)
  - **Polymorphic types**: text, code, image, video, manim
  - **Common fields**: lesson_id, order, created_at, updated_at
  - **Type-specific data** (stored in JSONField):
    - **Text Cell**: markdown content, rendered HTML cache
    - **Code Cell**: Python code, output, execution status, execution_time
    - **Image Cell**: image_url, caption, alt_text, dimensions
    - **Video Cell**: video_url, video_type (uploaded/manim/youtube/vimeo), duration, thumbnail_url
  - Version history for undo/redo
  - Metadata (author, last_editor, edit_count)
- `CellVersion`: Track cell edit history
  - Cell snapshot (JSON)
  - Editor user
  - Change description
  - Timestamp
- `EngineeringCase`（T70/T74 申报书）：工程案例——背景/操作步骤 JSON/图纸 JSON/AI 演示动画 URL/知识点绑定；教师课程页增删改 + 学生详情页（草稿 404）+ 聊天助手摘要纳入；`generate_case_animation_task`（Seedance 直出/Manim 回退）生成演示动画
- `Video`: Video tutorials and Manim animations
  - Source type (manim_generated, uploaded, external)
  - Manim script (if AI-generated)
  - File path or external URL
  - Metadata (duration, resolution, file_size)
  - Thumbnail image
  - Generation status (pending, rendering, completed, failed)
  - Associated lesson/cell
- `Enrollment`: Student course enrollment
- `LessonProgress`: Track lesson completion and cell interaction
  - Time spent per cell
  - Code cells executed
  - Progress percentage

### Training App (✅ Implemented)
- `Exercise`: Coding challenges
- `Hint`: Progressive hints
- `Submission`: Student code submissions
- `HintUsage`: Track hint views
- `KnowledgePointStats`（T73）：学生×知识点行为统计（打开次数/学习时长/训练次数/训练成果，F() 原子累加）——记录点：打开课程单元（kp_stats.record_open）、学习心跳（record_study_time 按章节知识点均摊）、判分完成（record_practice）；路径图节点展示统计行

### Examination App (✅ Implemented)
- `Exam`: Timed assessments
- `Question`: Base question model (polymorphic) — `exam` nullable since v4 Phase 2 (bank questions = exam NULL, `source_question` provenance self-FK; `promote_to_bank`/`use_in_exam`/`promote_exam_to_bank` are the bank lifecycle, never share typed rows)
- `MultipleChoiceQuestion`, `CodingQuestion`, `ShortAnswerQuestion`
- `QuestionIndex`: QKV 索引（v4 Phase 1）——一题一行的 AI 提取查询面（Q 本体 / K 课程+kp 快照+难度 / V 质量+规范化指纹+作答统计），信号同步 + `rebuild_question_index` 重建；`apps/examination/question_bank.py` 是抽题统一入口（`query_questions`/`find_duplicates`/`near_duplicates`/`index_digest`/`promote_to_bank`/`use_in_exam`/`bank_candidate_text`/`fingerprint_exists_in_course`）；教师题库页 `/examination/bank/`（T56/T57 看板+筛选+入库+克隆），规划见 `docs/QUESTION_BANK_PLAN.md`（v4 四阶段全部落地）
- `ExamAttempt`: Student exam sessions
- `Answer`: Student answers
- `Certificate`: Generated PDFs

### Chat App (✅ Implemented)

- `ChatConversation`: Chat conversation sessions
  - User reference
  - Title (auto-generated from first message)
  - Created and updated timestamps
  - Active status
- `ChatMessage`: Individual messages in conversations
  - Role (user, assistant, system)
  - Content text
  - Metadata (suggested resources)
  - Created timestamp
- `LearningResource`: Available learning resources
  - Title, filename, file path
  - Description and topics
  - Difficulty level

### AI Agents App (✅ Implemented)
- `AIGenerationHistory`: Audit log of all AI generations (agent, prompt, response, tokens, cost, duration) — admin-registered read-only view
- Model routing: env base (`AI_PROVIDERS` providers, `AI_MODEL_ROLES`/`AI_*_MODEL` harness roles, `AI_FALLBACK_MODELS` fallback chains) + a **web settings-page DB override** (`ai_models` PlatformSetting — keys `default`/`planner`/`worker`/`grader`/`image`/`image_backend`/`video`/`video_backend`, read per call by `ai_config.ai_models_override()` — highest priority; blank fields fall through). **Credentials are role-aware and per-user** (T62 round 3): `apps/core/credentials_db.py` — text roles (default/planner/worker/grader) each have api_key+base_url, image/video each have a token; resolution = **user role → user default → env → admin role → admin default**; the current user travels via `AICredentialMiddleware` + `set_ai_user(owner)` in 8 Celery tasks; `ai_config.role_api_key/role_base_url/image_token/video_token` are the consumers; the harness client cache keys on (model, base_url, api_key) — a user's key can never leak into another user's call; settings page has 「我的 API 密钥」(per-role table, instructors+admins) + 「平台全局 API 密钥」(admin, per-role fallback), values never echoed.
- Prompts are module constants in each agent/skill (e.g. `_EXERCISE_CONTRACT` in training_agent.py) — a `PromptTemplate` DB model was considered and deliberately NOT implemented (code-reviewable prompts beat DB-managed ones at this scale)
- Generation tracking requests (`AIGenerationRequest`) / `ContentValidation` / `ManimScript` / `VideoRenderJob` models are NOT implemented — the harness audit log + sandbox validation cover the same needs (see OPTIMIZATION_PLAN T19)

## Environment Variables

Create a `.env` file based on `.env.example`:
- `SECRET_KEY`: Django secret key
- `DEBUG`: Debug mode (True/False)
- `DB_*`: Database configuration
- `REDIS_URL`: Redis connection for Celery
- `EMAIL_*`: Email configuration
- **AI/LLM Configuration** (multi-provider, see `apps/ai_agents/ai_config.py`):
  - `AI_PROVIDER`: active provider — `anthropic` (default) or `deepseek`
  - `ANTHROPIC_API_KEY`: Anthropic API key (or a compatible proxy's key)
  - `ANTHROPIC_MODEL`: Anthropic model version (default: claude-sonnet-4-5-20250929)
  - `ANTHROPIC_BASE_URL`: optional custom/proxy endpoint
  - `deepseek_Api`: DeepSeek API token (read from this env var; DeepSeek's Anthropic-compatible endpoint is used, default `DEEPSEEK_MODEL=deepseek-chat`)
  - `AI_MODEL`: optional global model override for the active provider
  - `AI_MAX_TOKENS`: Maximum tokens per request (default: 4096)
  - `AI_TEMPERATURE`: Generation temperature 0-1 (default: 0.7)
  - `AI_CACHE_ENABLED`: Enable response caching (True/False)
  - `AI_COST_LIMIT_DAILY`: Daily cost limit in USD (optional, enforced in `BaseAgent`/chat)
  - `doubao_pic`: Doubao (Volcengine Ark) token — shared by the default text-to-image backend `doubao-seedream-5-0-pro-260628` and the default text-to-video backend `doubao-seedance-2-5-260628` (also `DOUBAO_IMAGE_*`/`DOUBAO_VIDEO_*` base-url/model overrides); Seedream/Seedance failures auto-fall back to the Manim still-frame / animation path
  - Switching example: set `AI_PROVIDER=deepseek` + `deepseek_Api=sk-...` in `.env` — all agents, the chat assistant, and essay grading follow automatically
- **Video Generation Configuration**:
  - `MANIM_QUALITY`: Default render quality (low/medium/high/production)
  - `MANIM_OUTPUT_DIR`: Directory for rendered videos
  - `FFMPEG_PATH`: Path to FFmpeg executable
  - `VIDEO_STORAGE_BACKEND`: Storage backend (local/s3)
  - `S3_BUCKET_NAME`: S3 bucket for video storage (if using S3)
  - `CDN_URL`: CloudFront or CDN URL for video delivery

## Current Implementation Status

**Completed:**
- ✅ Django project structure
- ✅ Settings organization (base/dev/prod)
- ✅ Custom User model and StudentProfile
- ✅ Database migrations applied
- ✅ Admin interface for User management
- ✅ Authentication views (register, login, dashboard)
- ✅ **Notebook-Style Interface**:
  - ✅ Cell model and database schema
  - ✅ Cell type handlers (text, code, image, video, manim)
  - ✅ Frontend notebook editor with cell operations
  - ✅ Drag-and-drop cell reordering
  - ✅ Real-time cell execution
  - ✅ Markdown + LaTeX rendering
  - ✅ Notebook import from .ipynb files
- ✅ Learning app models and views
- ✅ Training app models and views
- ✅ Examination app models and views
- ✅ Certificate PDF generation (reportlab + STSong-Light CJK font, lazy on-demand download, public verification-code page, 403 for non-passing attempts)
- ✅ Code execution engine (subprocess isolation by default; Docker full isolation via `CODE_EXECUTION_BACKEND=docker` — image built & verified; dual-mode testing)
- ✅ **AI Chat Assistant**:
  - ✅ Chat interface with conversation history
  - ✅ AI-powered responses with resource recommendations
  - ✅ AJAX-based conversation management
  - ✅ Custom API endpoint support
- ✅ **AI Agent System**:
  - ✅ Base agent class with Anthropic API integration (custom base URL support, temperature/max_tokens overrides)
  - ✅ Learning agent (lesson generation, wired to `generate_lesson` command, optional notebook grounding)
  - ✅ Training agent (exercise generation with function-based test cases + hints, wired to `generate_exercises`)
  - ✅ Examination agent (question generation wired to `generate_exam` command AND the instructor web flow — `exam_create` form + per-exam「AI 生成题目」async button on the manage page, shared `exam_assembly.save_generated_questions`; drafts only; essay answers AI-graded on exam submit when an API key is configured, else `needs_review`)
  - ✅ Custom API base URL support
  - ✅ **学生侧闭环（v3）**: 知识点掌握度 + 薄弱一键练（training/mastery.py）+ 错题本（training/wrong_book.py：练习最新未通过 + 考试错题自动收集、课程→知识点分组、「已掌握」归档存 User.preferences、去练习/看解析/复习单元（T46））+ 考试结果按知识点分析（examination/kp_analysis.py：已判分作答按知识点聚合、最弱优先，学生结果页 + 教师评阅台同源视图）+ **申报书 P0 三件套（T65-T67）**：自适应推荐引擎（training/recommender.py：前置满足+未掌握+有资源，重做/练习/学习三动作，仪表盘建议卡）、学生学情报告（training/learning_report.py，/training/learning-report/）、教师班级学情看板（training/classroom.py，课程管理页热力矩阵+预警名单）
  - ✅ **教师工具链（v3 全部收口）**: 站内通知（T40）+ 工作台全局搜索（T41）+ 考试管理筛选分组（T48）+ 练习列表课程分组（T51）+ 新教师引导横幅（T42）+ 考试表单 AI 补全/课程联动/即时校验（T43）+ 题目批量删除与批量 AI 修改、练习批量删除（T44）+ 题目质量评估（T36）+ 难度自动校准（T37，样本≥20 人工确认采纳）
  - ✅ 865 fast tests (sandbox escapes, grading, auth, permissions, XSS filter, AI tool loop, knowledge-point pipeline, outline parser, material-upload course building, cell split/merge, rate-limit registry, view/command coverage for examination/training/learning, notifications, wrong-book, bulk ops, calibration, KP behavior stats, engineering cases, recommendation engine) + slow suite (real Manim render); core-module coverage gate ≥80% in CI (currently 85%) — run via `pytest` or `manage.py test`

**In Progress/Pending:**
- ⏳ **Video Generation System（剩余工程项）**:
  - ✅ Manim integration and rendering pipeline (`script_validator` + `manim_engine`, real-render verified)
  - ✅ AI video script generation (Video Agent + `generate_video_script` command)
  - ✅ Async video rendering with Celery（2.3 任务化 + 超时重试）
  - ⏳ Video storage and CDN integration（本地存储可用，生产 CDN 待做）
  - ✅ Thumbnail generation（FFmpeg 首帧抽帧）
  - ✅ Video cell display and playback（学生页 HTML5/YouTube/Vimeo/Seedance/Manim 全适配）
- ✅ Docker configuration for isolated code execution (`docker/sandbox/Dockerfile`, `CODE_EXECUTION_BACKEND=docker`, image built & verified)
- ✅ **Advanced AI Features**:
  - ✅ Prompt template management — 归档：有意不实现（prompts 为代码内常量，见 AI Agent Architecture）
  - ✅ Content validation pipeline — 归档：沙箱验证 + 质量评估（T36）替代（T19 决策）
  - ✅ AI generation tracking and analytics (`AIGenerationHistory`: prompts, tokens, cost)
  - ✅ Cost monitoring and rate limiting (`AI_COST_LIMIT_DAILY` enforced)
  - ✅ Batch content generation (`batch_generate_content` command)
  - ✅ Response caching (`AI_CACHE_ENABLED`)

## Next Steps

> 以下为项目初期的原始路线图（历史存档，均已实现）；现行路线图见 `OPTIMIZATION_PLAN.md`（v2/v3 全部收口，2026-12-01）。

1. Implement authentication views and templates
2. **Create Notebook-Style Interface**:
   - Design and implement Cell model with polymorphic types
   - Build cell type handlers (text, code, image, video, manim)
   - Create frontend notebook editor with Alpine.js/HTMX
   - Implement drag-and-drop with SortableJS
   - Add markdown rendering with KaTeX for math
   - Build cell CRUD API endpoints
   - Implement version control for cells
   - Add export/import functionality (.ipynb compatible)
3. Create models for Learning, Training, and Examination apps
4. **Build Video Generation System**:
   - Set up Manim Community Edition
   - Create video generation pipeline with Celery
   - Implement Manim script validator
   - Build video storage system (local/S3)
   - Add thumbnail generation with FFmpeg
   - Create video cell display component
5. **Build AI Agent System**:
   - Set up Anthropic API integration
   - Create base agent class with error handling
   - Implement learning agent for lesson generation
   - Implement training agent for exercise generation
   - Implement examination agent for question generation
   - **Implement video agent for Manim script generation**
   - Build prompt template system
   - Add content validation pipeline
   - Implement cost tracking and rate limiting
6. Build code execution engine with Docker
7. Create frontend templates with Bootstrap and CodeMirror
8. Implement views for all three main sections
9. **Integrate AI agents with notebook interface**:
   - Admin interface for content generation
   - Instructor tools for AI-assisted notebook creation
   - Real-time generation progress tracking
   - Bulk generation for courses
10. Add tests (including AI agent tests with mocking, Manim rendering tests)
11. Deploy to production with CDN for video delivery

## Notes for Future Development

- Always use the custom User model (`apps.accounts.models.User`)
- Run commands with appropriate settings module
- Code execution must be properly sandboxed (use Docker)
- Test security features thoroughly before production
- Keep models DRY - use abstract base classes where appropriate
- **Notebook Interface Best Practices**:
  - Store cell data as JSON for flexibility and versioning
  - Implement optimistic updates for better UX
  - Use WebSocket for real-time collaboration features
  - Cache rendered markdown and LaTeX for performance
  - Implement auto-save every 30 seconds
  - Validate cell order integrity on save
  - Support keyboard shortcuts (Shift+Enter to run code, etc.)
  - Implement cell output truncation for large results
  - Add cell execution timeout to prevent hanging
  - Store cell execution history for analytics
- **Video Generation Best Practices**:
  - Always validate Manim scripts before execution
  - Use sandboxed environment for Manim rendering
  - Implement render queue with priority levels
  - Generate multiple quality versions for adaptive streaming
  - Store raw Manim output for re-rendering if needed
  - Implement automatic retry on render failure
  - Monitor disk space for video output directory
  - Clean up failed renders automatically
  - Generate thumbnails at consistent timestamps
  - Implement video preview before full render (low quality)
  - Track render time and cost per video
  - Consider video compression to reduce storage costs
- **AI Agent Best Practices**:
  - Always validate AI-generated content before displaying to students
  - Monitor API costs and set appropriate rate limits
  - Cache frequently generated content to reduce API calls
  - Use appropriate temperature settings (lower for factual content, higher for creative)
  - Implement retry logic with exponential backoff for API failures
  - Store prompts and responses for debugging and improvement
  - Regularly review and update prompt templates based on output quality
  - Consider using streaming responses for better UX on long generations
  - Implement human review workflow for critical content (exams, grading)
  - Track token usage per user/course for cost allocation
  - **Video Agent Specifics**:
    - Validate generated Manim code syntax before queuing render
    - Include error handling in generated scripts
    - Test common animation patterns regularly
    - Maintain library of reusable scene components
    - Document Manim version compatibility
- **Content Quality**:
  - AI-generated code must pass syntax checks before saving
  - Test cases should be executed to verify correctness
  - Manual review required for exam questions before use
  - Implement feedback loop to improve prompt quality over time
  - **Video Quality**:
    - Review generated videos before publishing
    - Check audio sync if narration added
    - Verify animation accuracy for mathematical content
    - Test video playback across devices
- **Scalability Considerations**:
  - Use Celery for async AI generation and video rendering
  - Implement queue priorities (urgent vs batch generation)
  - Consider implementing a content approval workflow
  - Plan for multi-LLM support (fallback to OpenAI if needed)
  - Use CDN for video delivery to reduce bandwidth costs
  - Implement lazy loading for video cells
  - Consider video streaming protocols (HLS/DASH) for large files
  - Archive old videos to cold storage
  - Implement cell-level caching strategy
  - Use database indexing for cell queries
  - Consider sharding for large-scale deployments