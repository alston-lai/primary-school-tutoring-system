# 小学辅导系统

本项目是一个本地运行的家庭小学作业辅导系统。

## 当前实现

当前完成基础运行框架（M1）：

- SQLite数据库初始化；
- 哥哥、妹妹基础档案；
- 年级档案和学科教材表结构；
- 任务幂等键；
- 核心处理状态；
- 独立归档状态；
- 文件清单和SHA256；
- 源文件夹校验；
- 审计事件；
- 命令行任务工具。
- 模型配置和模型网关；
- 公司Luxsan/Qwen和GPUStack/DeepSeek预设；
- 图片识别缓存；
- 图片预处理副本；
- 基础四则运算、单位几何验证；
- 视觉识别和JSON解析；
- 真实作业图片影子识别。
- 错题、知识点、学习表现和掌握度档案；

## 公司模型与优化版教材（2026-12）

- 默认只使用公司内部模型：Luxsan 的 `Luxbuddy_Qwen3.5-397`、`Luxbuddy_DPV4-Flash`，以及 GPUStack 的 `deepseek-v4-flash-0731`、`Qwen3.8-27B-FP8`。
- 允许**唯一的付费最后兜底**：`deepseek_private_high`（`deepseek-flash`，DeepSeek V4.1 Flash 1214 Private High，`reasoning_effort=high`）。它只能挂在 `routing.last_resort`：只有主模型与公司备用模型都失败/未返回合法 JSON 时才会被调用，不能作为任何主路由或公司备用路由。API Key 不写入仓库，优先 `DEEPSEEK_PRIVATE_API_KEY` 环境变量，其次读取 `~/.config/xiaoxue-fudao/deepseek_private.key`（600 权限）。
- 其他 Private/付费/未知模型仍在加载时被过滤，路由指向非法位置会直接报错。
- 默认路由依据公司模型测试档案与 2026-12-30 的 11 模型摸底复测：视觉与主编写使用 GPUStack DeepSeek（最快、最省、识别召回最高），独立审校使用 Luxsan Qwen3.5-397；`material`/`practice` 的备用为 27B-FP8（独立 qwen4-35b 后端），DPV4 因视觉测试不合格只开放文本能力。
- **网关实际后端与配置名不一致（2026-12-30 实测响应体 `model` 字段）**：`Luxbuddy_Qwen3.5-397` → `luxbuddy-qwen38fn-*`（`Luxbuddy_Qwen3.8` 是它的重复条目，已移除）；`Luxbuddy_DPV4-Flash` → `deepseek-v41-flash-1017-fp4fp8`；`Qwen3.8-27B-FP8` → `qwen4-35b-a3b-fp8`；只有 `deepseek-v4-flash-0731` → `deepseek-v4.1-flash-1017` 名称与后端一致。选 fallback 要按后端判断，不能按配置名判断：`material`/`practice` 的备用是独立后端的 27B-FP8，而非与审校同后端的 Qwen 系。
- 语文、英语和数学现在共用同一套证据链：视觉识别（含页码、栏目、批改痕迹、图示文字）→ 批改复核/原图复核 → 核心讲解 → 知识梳理 → 分层练习 → 独立审校。模型输出经过 Python 结构校验；不清晰证据保留“待核对”。
- 新教材使用优化版 A4 排版：封面学习档案、作业全景、薄弱点雷达、卡片式错题门诊、对比表方法卡、独立打印的分层练习与答案、家长指南。系统统一只生成并交付 Word（DOCX）文档。
- 每次模型调用写入 `model_usage_logs`（阶段、模型、输入/输出/总 Token、耗时、降级、错误码）；默认不限制任务总 Token（`budgets.weekly_task_tokens: null`），公司模型不设置单次输出上限（`max_tokens: null`），仅付费兜底模型保留单次输出上限（当前 32768）。

## 卷面识别经验（2026-12）

- 图片识别与复核已内置人工核查经验：区分学生自改（2 条及以上短划线）、老师批改（1 条长划线）和旁注订正（无划线、大概率正确）；蓝笔/红笔订正都记录。
- 填空题保留首字母提示与横线空格关系：`a____` 是首字母提示（如 autumn），`a ____` 才是冠词 + 名词空格。
- 跨照片续写按文件名与 `continuation_of_previous` 合并为同一题，完整记录续写内容和订正痕迹。
- 阅读题必须依据原文关键句并保留完整原文到 `context_text_raw`，不能用生活常识替代原文；复核逐题返回，不漏老师已判错的题。
- 规则代码见 `src/recognition_experience.py`，说明与本次核查案例见 `docs/题目识别经验.md`。
- **持续成长机制（SQLite + FTS5 轻量 RAG）**：每次任务复核前，系统从 SQLite `recognition_experience` 表按学科/年级/题型/知识点元数据过滤，并结合 SQLite FTS5 全文检索和关键词打分做混合检索，将最相关的历史规则与解析范例注入复核提示词（见 `src/experience_store.py`）；每次任务成功并通过独立审校后，系统自动把错题解析范例写回经验库，审校修订通过的案例也会沉淀为经验规则。`experience_usage_logs` 记录每次检索命中的经验、得分和任务结果反馈；`success_count` 累计经验在成功任务中的贡献次数。随着任务积累，可用范例和规则会持续增长并自动复用。
- 题目本身使用①②③序号时，正确思路步骤编号自动改用 `1. 2. 3.`，避免与题目序号混淆。
- 教材不再包含“我的周末学习契约”。未纳入已通过审核的错题精讲的错题和待核对题，另列“人工讲解题目”，仅呈现原题、题目材料和卷面答案，不刊登未通过审核的诊断或解析；即使全部精讲均不可用，也能生成可打印的人工讲解题单。
- 英语听力/听写题在识别输出、复核、题目入库和教材生成阶段跳过，旧听力经验也不再检索注入。此规则作用于新任务，不自动删除历史记录。
- 用户人工核查可按图片 SHA-256 精确绑定，三年级数学已核查的八道错题见 `docs/manual_reviews/math_g3_20261229.json`；只匹配原图、学科和年级，不将人工答案套用到其他作业。
- 四年级语文 U8 第10、11、12题的人工核查事实见 `docs/manual_reviews/chinese_g4_u8_20261229.json`（原答 C/A/C，答案 D/B/D）。人工事实与模型解析分开：不得覆盖原题或把订正当原答；解析仍需生成和审校，未通过则转人工讲解区，不把该过程当成识别盲测。
- 四年级英语人工核查见 `docs/manual_reviews/english_g4_20261229.json`（6/8 跨页翻译、首字母题、六对话五个小题、阅读八A-4/八B-2/八B-4、书面表达九）。`src/gold_evaluation.py` 可逐题评估原答、对错、答案，不与 PDF 字数或任务完成状态混用。
- 复核证据链：`question_bbox` 局部裁剪复核、明确的 `context_ref` 原文引用、作答链 `answer_trace`、印刷前缀/学生补写/补全词分列；切片多个结果冲突时降级待核对，不按返回先后决定。
- 解析类型校验：禁止根据模型答案修改排序选项或删除首字母提示；纯文本复核不得改写原题。审校状态区分 `passed/rejected/not_selected/unavailable`，题目记录在最终裁决后更新。
- 经验库：经验初始 `pending`，DOCX 生成、归档成功后且审校通过才 `verified`；失败/取消/归档失败按来源任务 `quarantined`；任务完成只记执行结果，质量成败需 `record_quality_feedback()` 独立反馈。

## 安装

项目使用Python标准库实现M1，不需要额外安装依赖。

可选Web、Office和配置依赖：

```bash
python3 -m pip install -e '.[web,office,config,test]'
```

## 初始化

```bash
cd /Users/alston/Documents/Alston_Docker/小学辅导系统
python3 -m src.cli init-db
```

## 创建任务

```bash
python3 -m src.cli create-task \
  --student 哥哥 \
  --grade-profile 1 \
  --subject 数学 \
  --date "12 月 25 日" \
  --folder "/Users/alston/Documents/Alston_Docker/小学辅导/已完成/四年级/数学/12 月 25 日"
```

## 查询任务

```bash
python3 -m src.cli show-task TASK_ID
```

## 识别作业图片

```bash
python3 -m src.cli recognize-image \
  --image "/path/to/homework.jpg" \
  --model qwen35_luxsan
```

重复识别相同图片、相同模型配置和相同Prompt版本时会命中本地识别缓存。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

## 查询薄弱知识点

```bash
python3 -m src.cli weak-points --student 哥哥 --subject 数学
```

## 生成个性化数学教材

在 Web 界面选择数学作业的日期目录并提交。系统复用可用的图片识别缓存，
按题复核原作答，必要时重看原图，再生成包含错题精讲、知识卡、分层练习和答案的 Word（DOCX）文档。
从 Web 的「学习资料」可直接下载 Word 文档；输出目录不再生成 `.pdf` 文件。
新版数学教材的文件名包含 `_个性化`，同目录的旧教材可以保留对照。
重新提交曾由旧版生成的数学任务，会创建新版任务。

复核和编写分别使用 `config/models.yaml` 的 `review` 和 `material` 路由。
证据不足会标记待核对；无法生成完整且通过计算检查的讲义时，任务会报告失败原因。
最终交付使用内置 DOCX 排版直接生成标准 Word 文档；历史旧任务仍保留 PDF 下载兼容。

## 启动桌面Web界面

```bash
python3 -m src.cli serve --host 127.0.0.1 --port 5050
```

在桌面浏览器打开 `http://127.0.0.1:5050`。

后台日志会同时：

- 打印到终端；
- 保存到 `reports/system.log`；
- 通过Web界面的“后台日志”页面查看；
- 按DEBUG、INFO、WARNING、ERROR筛选；
- 每2秒自动刷新。

## 设计基线

- [架构与数据设计](/Users/alston/Documents/Alston_Docker/小学辅导系统/docs/小学辅导系统架构与数据设计_V2.2.md)
