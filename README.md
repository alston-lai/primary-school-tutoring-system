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

- 默认只使用公司内部模型：Luxsan 的 `Luxbuddy_Qwen3.5-397`、`Luxbuddy_Qwen3.8`、`Luxbuddy_DPV4-Flash`，以及 GPUStack 的 `deepseek-v4-flash-0731`、`Qwen3.8-27B-FP8`。
- 允许**唯一的付费最后兜底**：`deepseek_private_high`（`deepseek-flash`，DeepSeek V4.1 Flash 1214 Private High，`reasoning_effort=high`）。它只能挂在 `routing.last_resort`：只有主模型与公司备用模型都失败/未返回合法 JSON 时才会被调用，不能作为任何主路由或公司备用路由。API Key 不写入仓库，优先 `DEEPSEEK_PRIVATE_API_KEY` 环境变量，其次读取 `~/.config/xiaoxue-fudao/deepseek_private.key`（600 权限）。
- 其他 Private/付费/未知模型仍在加载时被过滤，路由指向非法位置会直接报错。
- 默认路由依据公司模型测试档案：视觉与主编写使用 GPUStack DeepSeek（最快、最省、识别召回最高），独立审校使用 Luxsan Qwen3.5-397，Qwen3.8 作为文本备用；DPV4 因视觉测试不合格只开放文本能力；27B-FP8 保留为视觉备选。
- 语文、英语和数学现在共用同一套证据链：视觉识别（含页码、栏目、批改痕迹、图示文字）→ 批改复核/原图复核 → 核心讲解 → 知识梳理 → 分层练习 → 独立审校。模型输出经过 Python 结构校验；不清晰证据保留“待核对”。
- 新教材使用优化版 A4 排版：封面学习档案、作业全景、薄弱点雷达、卡片式错题门诊、对比表方法卡、独立打印的分层练习与答案、家长指南。系统统一只生成并交付 PDF 文件。
- 每次模型调用写入 `model_usage_logs`（阶段、模型、输入/输出/总 Token、耗时、降级、错误码）；默认不限制任务总 Token（`budgets.weekly_task_tokens: null`），公司模型不设置单次输出上限（`max_tokens: null`），仅付费兜底模型保留单次输出上限（当前 32768）。

## 卷面识别经验（2026-12）

- 图片识别与复核已内置人工核查经验：区分学生自改（2 条及以上短划线）、老师批改（1 条长划线）和旁注订正（无划线、大概率正确）；蓝笔/红笔订正都记录。
- 填空题保留首字母提示与横线空格关系：`a____` 是首字母提示（如 autumn），`a ____` 才是冠词 + 名词空格。
- 跨照片续写按文件名与 `continuation_of_previous` 合并为同一题，完整记录续写内容和订正痕迹。
- 阅读题必须依据原文关键句并保留完整原文到 `context_text_raw`，不能用生活常识替代原文；复核逐题返回，不漏老师已判错的题。
- 规则代码见 `src/recognition_experience.py`，说明与本次核查案例见 `docs/题目识别经验.md`。
- **持续成长机制**：每次任务复核前，系统从 SQLite `recognition_experience` 表按学科/年级/题目关键词检索历史经验规则和已通过审校的解析范例，注入复核提示词（见 `src/experience_store.py`）；每次任务成功并通过独立审校后，系统自动把错题解析范例写回经验库，审校修订通过的案例也会沉淀为经验规则。随着任务积累，可用范例和规则会持续增长并自动复用。
- 题目本身使用①②③序号时，正确思路步骤编号自动改用 `1. 2. 3.`，避免与题目序号混淆。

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
  --model qwen38_luxsan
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
按题复核原作答，必要时重看原图，再生成包含错题精讲、知识卡、分层练习和答案的 PDF。
从 Web 的「学习资料」可直接下载 PDF；输出目录不再生成 `.docx` 文件。
新版数学教材的文件名包含 `_个性化`，同目录的旧教材可以保留对照。
重新提交曾由旧版生成的数学任务，会创建新版任务。

复核和编写分别使用 `config/models.yaml` 的 `review` 和 `material` 路由。
证据不足会标记待核对；无法生成完整且通过计算检查的讲义时，任务会报告失败原因。
PDF 优先使用可用的 LibreOffice；未安装时使用 `office` 依赖中的内置 PDF 排版。
内置排版会嵌入中文字体；若系统未提供可用字体，可通过 `TUTORING_PDF_FONT` 指向中文 TrueType 字体文件。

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
