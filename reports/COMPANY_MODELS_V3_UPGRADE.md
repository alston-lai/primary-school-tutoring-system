# 公司模型专用版升级说明（2026-12-28）

## 1. 目标与依据

依据：

- `docs/小学辅导系统架构与数据设计_V2.2.md`：Python 优先、模型按需、识别缓存、局部复核、摘要优先、Token 日志与预算；
- `/Users/alston/Documents/默认项目/模型测试档案.md` 与 `model_benchmark/reports/model_vision_report.md`；
- 初版要求：默认只使用公司内部 5 个模型；作业照片是样例，系统要能泛化处理同类、不同日期/页码/题型的小学作业照片。
- **2026-12-28 追加要求**：把付费 `DeepSeek V4.1 Flash 1214 Private High`（`deepseek-flash`，High 档）配置为**最后一级兜底**；只有主模型和公司备用模型都失败/无法返回合法 JSON 时才允许调用，日常仍优先公司模型。

本次不改变顶层架构，只在既有模块内修复与增强：Model Config / Gateway、Task Runtime、Language Material（新增）、Math Material、Document Service、Learning Repository/DB。

## 2. 模型与路由（公司模型优先＋付费第三级兜底）

| 模型 | Provider | 能力配置 | 默认路由 | 依据 |
|---|---|---|---|---|
| `deepseek-v4-flash-0731` | GPUStack | chat, vision, structured | vision_primary、review（语言首批复核）、material、practice、audit（数学/常规练习） | 视觉测试题目召回 100%、平均 7.7s、3131 tokens；综合性价比第一 |
| `Luxbuddy_Qwen3.5-397` | Luxsan | chat, vision, structured | quality_audit（语言错题/例题核心审校、数学复核）、review_fallback、vision_fallback | 视觉/文本质量第一梯队，状态准确率 94.4% |
| `Luxbuddy_Qwen3.8` | Luxsan | chat, vision, structured | material_fallback、practice_fallback、quality_audit_fallback | 同为质量第一梯队，作为高可靠文本备用 |
| `Luxbuddy_DPV4-Flash` | Luxsan | chat, structured（**无 vision**） | 不自动路由，保留为文本可选 | 视觉测试手写/复杂页 0 字节正文、JSON 仅 33%，只开放文本 |
| `Qwen3.8-27B-FP8` | GPUStack | chat, vision, structured | 不自动路由，保留为视觉备选 | 快但复杂页题目召回 86.7%、手写召回 76.6%，会丢公共题干 |
| `deepseek_private_high`（付费兜底） | deepseek_private（官方兼容端点） | chat, vision, structured | **仅 `last_resort` 第三级兜底** | 主模型与公司备用均失败/返回非法 JSON 时才调用；`model_id=deepseek-flash`、`reasoning_effort=high`、`max_tokens=16384` |

配置位于 `config/models.yaml`。`ModelConfigStore` 在加载时：

1. 接受 `luxsan`、`gpustack` 两个公司 Provider，以及唯一付费兜底 Provider `deepseek_private`；
2. 公司模型只接受上述 5 个公司模型 ID；付费兜底只接受 `deepseek-flash` 一个模型，并标记 `paid_fallback: true`；
3. 自动过滤其他 Private/付费/未知 Provider 与模型；
4. 普通路由（视觉主/备、教材主/备、复核主/备、练习主/备、审校主/备）只能指向公司模型；`last_resort` 只能指向付费模型，放错位置直接 `ValueError`；
5. 网关按 `主模型 → 对应公司备用模型 → last_resort` 依次尝试；任意非最后一步成功都不会调用付费模型；降级与付费触发均写入 `model_usage_logs`（Provider/模型可区分）；
6. API Key 只从环境变量 `DEEPSEEK_PRIVATE_API_KEY` 或受保护文件 `~/.config/xiaoxue-fudao/deepseek_private.key`（600 权限）读取；不写入仓库、YAML、SQLite、日志。Web 保存模型时拒绝白名单之外的模型。

## 3. 语文/英语新增完整生成链路

旧系统对语文/英语只使用硬编码的通用模板（无识别错题、无个性化），本次新增 `src/language_material.py`：

```text
照片 → 视觉识别(v2：page_title/section_title/teacher_mark/teacher_correction/diagram/layout)
    → 分批复核（每批12题，覆盖全部题，最多96题）
    → 只对明确需要看原图、且不是听力的题做原图复核（最多3张图、每图最多6个指定编号）
    → 核心讲解（概况、闪光点、薄弱雷达、目标、错题标题/标签、学习/家长文案）
    → 知识梳理（4个方法卡；每个4-6条规则+对比表+2道针对性例题）
    → 分层练习（基础8/巩固6/挑战4，按题型分栏，自动生成答案与思路）
    → 独立审校（事实/答案错误才退回；错误退回后自动重做）
    → Python 结构校验 + premium 数据组装 + 优化版 DOCX/HTML/PDF 排版
```

- **证据状态**：只有作答、答案、依据清晰且经独立复核的条目才用于错题精讲；空白、听力音频缺失、阅读/图示缺失等进入“待核对”，不硬判。
- **教师批改与学生掌握分离**：批改痕迹只作为观察记录；批改与独立判断冲突时保留冲突标记并待核对。
- **原图复核只复核点名题号**：不看整页，不浪费 Token；听力题即使看照片也无音频，直接排除。
- **防幻觉**：模型只输出结构化 JSON；Python 校验字段形状、案例 ref 是否属于已复核集合、模块表格列数、练习题去重、答案字段齐全；独立审校退回的错题/例题/练习题会被删除或触发重做。
- **空输出兜底**：模型缺失核心结构时最多两次补全；不完整内容不冒充已完成教材。

## 4. 数学链路增强（保留原 7 次调用测试兼容）

- 修复了 `study_steps` 与新 `study_rounds` 的校验兼容，避免新版提示词通过补全但被旧字段校验误杀。
- 当模型 `case_order` 不足时，由 Python 按已确认错题顺序补齐（不把模型“没列完”误判为教材失败）。
- 知识讲解最多三次校验重试，并记录每个被拒模块的具体原因（rules 不足 / 有效 checks 不足 / refs 不合法），便于提示模型修正。
- 数学模型输出在保留原有 `checks` 独立复算、审校、分层练习校验的基础上，映射到优化版排版；简单/旧格式输出自动回退旧版排版，不破坏既有测试与历史行为。

## 5. 优化版排版与 PDF

- `src/premium_docx.py`、`src/premium_html.py` 把模型产出的**同一份结构化内容**分别渲染为 Word 和可打印 HTML；DOCX 仍是中间文件。
- DOCX 新增：封面主题横幅、学习档案、学习路线、目标与契约、作业全景、薄弱点雷达、卡片式错题门诊、方法卡对比表、保留书写行的分层练习、独立答案页、学习建议/家长页/微课说明。
- PDF 优先用 Chrome 无头模式打印隐藏 HTML 伴随文件（与 Word 同源，保留颜色/卡片/分页）；找不到 Chrome 时回退原 DOCX 转换链路。
- 修改 `document.py`：`MaterialData.premium` 为空时旧版渲染完全不变（保证 `test_m4_m5`、`test_real_english_end_to_end`、`test_pdf_delivery` 等旧回归）；有 `premium` 时进入新排版。
- 修复了 PDF 中“正确思路”列表显示成 Python 列表字符串的问题；内部 `Q001-1` 编号在正文中统一替换为“错题01”或来源说明；亮点卡最多保留 5 条，避免页面失衡。

## 6. Token 用量与成本控制

- 网关 `_post` 每次调用写入 `model_usage_logs`：Task、阶段、Provider、Model、Prompt版本、图片hash、温度、max_tokens、耗时、prompt/completion/total tokens、finish_reason、响应hash、是否降级、错误码。
- `ModelGateway.begin_task(task_id, budget)` 按任务预置预算；默认 **260,000 tokens/任务**（`config/models.yaml` 的 `budgets.weekly_task_tokens`），到 80% 告警，用尽前拒绝新调用并保留现有证据。
- 已落地/保持的策略：
  1. 识别缓存按 图片SHA256＋预处理版本＋模型ID＋配置指纹＋Prompt版本＋Schema版本 命中，缓存命中不重复视觉调用；
  2. 局部复核仅点名题号、最多看限定图片数；
  3. 文本阶段只传已复核精简案例，不传数据库、原图或整页文字（视觉首次识别除外）；
  4. 数学的数值 checks 与算术验证始终由 Python 完成，不调用模型；
  5. 审校按批处理：语言类的核心错题/例题每批 6 项给 Luxsan Qwen3.5（`quality_audit`，避免其隐藏 thinking 耗尽 8192 输出上限）；常规练习答案和数学审校走 GPUStack DeepSeek（`audit`），既快又能被 Python checks 独立复算兜底；
  6. 数学复核优先走 Qwen3.5（状态准确率最高），模型超时/长度超限时网关自动降级到 DeepSeek；
  7. 公司网关降级链：主模型失败时仅切到另一公司模型并记录 `fallback_used=1`。

## 7. 真实公司模型端到端验证

以下运行全部走公司模型，不使用 Private DeepSeek；数据在临时副本, 不修改原始作业目录。

### 7.1 三年级英语（4 张：同步练习、素养练习1-2、随堂练习）

- 调用统计（视觉缓存命中复测）：**18 次调用，59,957 tokens**（输入 28,844 / 输出 31,113），耗时约 **149 秒**；
  - GPUStack DeepSeek：`material`阶段 11 次（7 个复核批次＋3 张原图定向复核＋1 次核心讲解）、`modules` 1 次、`practice` 2 次、常规练习审校 2 批；
  - Luxsan Qwen3.5：核心错题/例题独立审校 2 批（9,208 tokens）；
  - 降级 0 次，调用错误 0 次。
- 冷启动视觉另需约 16,308 tokens（4 图首次识别），合计约 7.6 万 tokens，仍在 26 万预算内。
- 结果：状态 `completed`；PDF **14 页**；结构化错题卡 3 张（独立审校从 4 张中退回了 1 张语法判断不成立的错题）、方法卡 4 张、三层练习与答案页、封面/全景/雷达/学习建议/家长页齐全。
- 独立审校真实拦截：模型误把肯定疑问句“Can ... too?”判成 either 错误，Luxsan Qwen3.5 审校明确退回“错题02”和对应例题；系统删除被退回项，保留其余已审内容，没有把错误语法写进讲义。
- 已知取舍：本次 73 条识别题中听力/缺阅读原文/缺图示的条目按要求标待核对，因此部分原卷题（如 Here you are 大小写）不在个别任务中成为“确错”，属于证据优先的保守设计。

### 7.2 三年级数学（3 张：练习2、练习3、试一试）

- 调用统计（视觉缓存命中复测）：**18 次调用，70,987 tokens**（输入 34,147 / 输出 36,840），耗时 **293 秒**；降级 2 次（Luxsan Qwen3.5 复核批次因隐藏 thinking 触及 8192 上限，自动切到 GPUStack DeepSeek），错误调用 0 次。
  - DeepSeek：复核 4 批次左右、知识讲解 2 次、分层练习 2 次、数学审校 8 批；
  - Qwen3.5：数学复核 3 批（含被长度上限截断的尝试）；
  - 视觉 3 张已命中缓存；冷启动另需约 9,342 tokens。
- 结果：状态 `completed`；PDF **14 页**；结构化为 **1 张错题卡、5 张方法卡、18 道分层练习及完整答案**，另有封面、作业全景、雷达、学习契约、学习建议和家长指南。
- 独立审校与 Python 复算实际拦截：
  - 审校退回两份“复核阶段给出但诊断/答案不一致”的候选错题，系统把它们转入待核对，只保留经审校的 1 道典型题（“自拟两步问题、束与朵混用”）；
  - 分层练习经过 Python `checks` 复算＋审校，最终允许在“每层最多差 1 题、至少覆盖 2 个知识模块”的容差内发布，避免因 1 道子题被退回就丢弃整份已生成讲义；
  - 修复了新版讲解不再返回旧字段 `study_steps`、以及审校退回已有错题时不应让模型反复修改不可变更案例的问题。
- 说明：该样本的复核模型在部分题上会把教师批改/笔迹误当错因，所以“审校退回→待核对”比强行凑够错题数量更符合设计基线。不同任务的实际错题卡数量取决于清晰证据数量；本轮已验证“少错题但仍然完整”的路径，不是每次都能达到优化版的 7 张错题卡。

## 8. 自动测试

- 原 45 项回归 + 新增：`tests/test_language_material.py`（真实流水线结构模拟、独立审校退回、DOCX生成、Chrome PDF验证、内部ref清洗）、`tests/test_company_models_usage.py`（五模型加载/Private过滤/路由拒绝/Token日志/预算/阶段推断）。
- 目前 `pytest -q`：**53 passed**；Chrome PDF 测试在已安装 macOS Chrome 时执行。
- 付费兜底新增测试：`test_paid_deepseek_is_third_fallback_only` 验证仅当主模型与公司备用都失败时才按顺序调用 `deepseek-flash`；`test_paid_model_cannot_be_primary_and_last_resort_must_be_paid` 验证路由限制；并已用公司配置通过网关实际调用 `deepseek_private_high` 得到合法 JSON。
- 原有 `tests/test_m2.py` 更新为“五模型＋新默认/备用路由、DPV4 无视觉能力”的公司模型基线断言。
- 真实模型验证输出与用量保存在 `reports/company_e2e/`（英语）与 `reports/company_e2e_math/`（数学），仅使用公司模型。

## 9. 尚未覆盖 / 后续建议

- 真实端到端本轮验证了英语与数学的代表性样本；语文与英语共用同一 pipeline，已用结构模拟测试覆盖，建议下周真实作业运行后抽检审校退回率。
- 视觉模型对极复杂跨页阅读原文的召回仍受模型能力限制（公司测试 DeepSeek 复杂页题目召回 100%、手写答案落入字段 8/11）；当前通过原图复核和“待核对”兜底，后续可增加局部裁剪，但不在本轮扩大架构。
- “原图复核”当前调用视觉主模型，最多 3 张图；后续如 Qwen 视觉延迟下降，可将高风险错题的原图复核切到 Qwen3.5 以提高状态准确率（配置已有能力，不改代码）。
