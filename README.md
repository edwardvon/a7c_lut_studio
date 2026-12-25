# A7C LUT Studio

> [!WARNING]
> **处理链临时妥协修正声明（`temp-2026-12-24`）**
> 当前输入链与 AI 评价链为临时妥协修正方案：跨机型 DCP 已按 ForwardMatrix 分流到 `base_dcp`/bridge port，cube `display+edit` 评价 BEFORE/TARGET 已临时改用 `edit14` 基准，AI 评价默认仅做 `style_fidelity`（BEFORE+特征卡，无 TARGET）；raw DCP 的 target oracle 尚未接入，TARGET 模式已禁用。
> 所有 fit 摘要、数据库溯源/评价记录（`chain_status=temporary_compromise`、`requires_engineering_audit=1`、`chain_revision=temp-2026-12-24`）与评价 manifest 均带此标记。
> **后续必须重新做一次工程性审计**：统一 target oracle、对齐所有 base/cube/DCP 链、实现 raw DCP oracle、逐源物理验证；在审计完成前不得把当前链当作最终生产口径。

**面向 Sony A7C（ILCE-7C）的本地 LUT 工作台** —— 把 Look 套到你的照片上即时对比，管理本地包库，按槽位顺序组包，并直接推送到相机 SD 卡。

全部运行在本机：Python 服务 + 浏览器，不依赖云端、不登录账号；只有你明确点击「上传 / 推送 / 删除」时才会写入相机。

`Python 3.10+` · `React 19` · `Vite 6` · `Tailwind CSS v4` · `SQLite` · `本地优先`

![预览工作台](docs/screenshots/preview.png)

---

## 为什么用它

- **所见即所得**：同一张照片最多并排对比 6 个 Look，原图与渲染图放在同一张卡片里等高排布，差异图一键展开。
- **贴近机身的输入域**：ARW 由内置 A7C 解码器（`rawpy` + Sony SR2 标签解析）进入相机线性域；JPG / PNG 走 inverse-ST 近似入口，不用凭感觉猜颜色。
- **手动渲染，结果可控**：调整参数或增删 Look 不会偷偷刷新，点「渲染预览」才真正执行一次渲染，避免连续任务堆积。
- **内置 5 张样张**：横竖构图 RAW 全部提前解码并缓存，进入页面秒开，切到任意内置图立即显示。
- **从预览到出片一条链**：在素材库挑 Look → 组包生成 ZVLOOK01 v2 → 下载或直接推送相机，全程在同一个窗口完成。

---

## 五个工作区

### 预览工作台 · 把 Look 套到你的照片上

![预览工作台](docs/screenshots/preview.png)

- 支持上传 **JPG / PNG / ARW**，或从「内置图」里切换预置样张，也可一键「恢复默认图」。
- 可搜索、多选 Look（最多 6 个），已选 Look 以标签形式展示，可随时移除或清空。
- 右侧调整面板：强度、反差、高光、阴影、饱和、褪色；未调整项显示「自动」，跟随各 Look 自带默认值，拖动后作为统一参数覆盖全部对比项。
- 差异图默认隐藏；「专注模式」可折叠右侧面板，把空间留给画面。
- 点击任意画面进入灯箱，用 `←` `→` 切换原图、各 Look 渲染图与差异图。
- 选图、选 Look、改参数后仅提示「有未应用的更改」，点击「渲染预览」才执行渲染。
- 每个 Look 预览卡片右下角有「高清」按钮：按该卡片当前效果原分辨率渲染并下载 PNG（ARW 用全分辨率相机线性域解码，JPG / PNG 保持原始像素尺寸；24MP RAW 约需 20–30 秒）。

### 滤镜工坊 · 把 `.cube` / `.dcp` 加工成机内 Look

- 五步草稿流程：导入校验 → 预览微调 → 训练拟合 → 对比验收 → 入库；草稿保存在 `data/drafts/`，未入库不进入素材库。
- 对比验收：左侧主画布支持原片 / 分屏对比 / 目标参考 / 机内模拟 / 差异 ×4，可切换训练样张或上传本地 RAW / JPG 样张（不修改训练结果）；右侧检视栏提供画面分析（Gamma / RGB 曲线、直方图、CIELAB 色彩分布、矩阵热图）与拟合指标（all / train / dev / test 的 ΔE00、P95、网格门禁等）。
- 入库以 Look 为单位：第 5 步只需填写 Look 信息并确认入库，无需填写包名；后端自动派生单 Look 机内包名并生成 v2 包写入素材库，已入库后可下载 v2 / v1 兼容包。
- 从已有 Look 微调（`/studio/look`）：从素材库选 Look 或上传 `.bin`，左侧机内渲染预览（预览样张支持内置 RAW，也可从下拉里导入自己的 `.ARW`；可拖动浮动直方图 / gamma），右侧「调参 / 参考初调」检视面板；满意后进入独立「入库 Look」页面确认入库（不覆盖源 Look）。
- 微调烘焙精度：以源 Look 的浮点显示域渲染为拟合目标，扩充高光/饱和色/记忆色合成色立体并纳入内置 RAW 与本地帧缓存样本；最终高精度烘焙会评估多个初始候选，并按验证集 ΔE00 做自适应加权的联合细化（matrix / gamma96 / coef8 / 405 网格交替优化），快速预览仍保持轻量；超出 405 网格容量的强分离色调等调整仍会显示烘焙质量告警。
- **自动 AI 评价**：入库页可点击「运行 AI 评价」，用固定评价帧集渲染原图 / 机内 Look（cube / DCP 源额外带目标参考，DCP 按 Studio v17 口径渲染），生成联系表与局部放大图，调用 OpenAI 兼容视觉模型 API，分「成片质量」「滤镜风格还原」双轴独立评分（`quality_score` / `style_score`），覆盖风格符合度、效果强度与方向、肤色、高光、暗部、色相饱和、中性灰、伪影 8 个维度 1–5 分；结果由后端规则复核（效果缺失/风格错位/严重画质问题不得判 pass）。评价结果随 Look 入库写入 `evaluations` 表，评价**仅警告不阻断**，详见 `backend/studio/look_eval.py`。
- **规范溯源与标签**：每个 Look 入库时统一归一为英文规范键（如 `fujifilm.classic_negative`、`hasselblad.hncs.x2d_100c`、`sony.st`），中文名与常见缩写（如「富士NC / ClassicNeg / NC / 经典负片」）作为别名归并；品牌、族、特征、用途与来源信息分别落入 `taxonomy_terms`、`look_provenance`、`look_tags` 表。未知名称进入 `other.unclassified` 待整理队列。
- 当前精训入口暂隐藏（管线待优化），快速拟合可直接使用。

### 相机 · 7790 端口管理 SD 卡上的包

![相机](docs/screenshots/camera.png)

- 输入 IP / 端口 / 网页口令连接相机；口令在相机屏「LUT 管理 → 网页」页面查看，连接信息保存在本机浏览器。
- 状态卡片：连接地址与目录、SD 卡挂载状态、当前使用的包、相机端网页资源是否完整。
- 上传 `.bin` 包（≤ 64 KB）：可拖入/选择本机文件，也可「从素材库选择」已有包直接上传（无需先下载到本地）；实时进度条，同名包先弹确认再覆盖。
- SD 包列表：有效 / 无效 / 旧版 / 当前使用一目了然；支持详情弹窗（逐个 Look 查看默认参数、网格、coef24、v2 标记）与删除确认（当前包删除会提示回落规则）。
- 预览与素材库操作完全不接触相机；只有本页的上传、删除以及组包页的「推送到相机」会写入相机。

### 照片接收 · DLNA 图库下载

- 相机菜单进入「发送到智能手机 / Send to Smartphone」模式并开启热点，电脑连接相机 Wi-Fi 后，在「照片接收」页输入相机地址（默认 `192.168.122.1:64321`）连接 DLNA MediaServer；该模式与 7790 包管理 / PC Remote 互斥，连接相机热点时电脑会暂时断网。
- 连接后递归扫描 `PhotoRoot` 日期目录，显示照片缩略图、日期、尺寸与文件大小；支持**按日期筛选**、文件名搜索、多选与批量下载。同一张照片的 JPG / RAW（相机枚举出独立 ARW 条目，或由 `ORG_*.JPG` 推导）合并为一张卡片，图库默认只展示 JPG。
- 批量下载：默认按 JPG 打包 ZIP，也可切换 RAW 或 JPG + RAW；后台线程流式下载并写 ZIP，前端显示当前文件、文件计数与字节进度，完成后自动触发保存（也可手动点「保存 ZIP」）；单张卡片也支持直接下载 JPG / RAW。
- RAW（`.ARW`）下载依赖相机侧 DLNA RAW 补丁。连接时后端会校验：优先探测枚举出的 ARW 链接；若枚举中没有 RAW 链接，再抽取最多 3 张照片探测推导的 ARW 地址（检查 HTTP 状态与 TIFF 文件头）。探测通过才启用 RAW；全部失败则返回 `raw_supported=false`，前端将 RAW / JPG+RAW 格式与卡片 RAW 按钮置灰，并显示不可用原因提示。
- 缩略图严格使用原机 DIDL `<res>` 提供的缩略图/小图资源链接（按原机顺序优先 `JPEG_SM`，失败再尝试 `JPEG_TN`），URL 原样使用且完整读到 EOF；没有原机缩略图链接时返回无缩略图，不会改写链接、不会回退下载 `ORG` 原图或本地生成缩略图。缩略图与原图下载均由本地后端代理，不向前端暴露相机资源 URL。
- 本页只读取相机图库，不删除或写入相机；批量 ZIP 临时保存在 `tmp/photo_downloads/`，仅保留最近任务并在启动时清理过期文件。

### 素材库 · 本地 SQLite 包库

![素材库](docs/screenshots/library.png)

- 拖入或选择多个 `.bin` 批量导入，按 MD5 自动去重；包列表支持按名称、摘要、来源搜索。
- 包详情展示版本、来源（导入 / 组包生成 / 工坊训练）、大小、digest、MD5、入库时间，支持下载 `.bin` 与删除。
- 包内 Look 表格支持按名称 / ID / 短码搜索，展示短码、规范键、默认调整参数、v2 / 网格特性、溯源标签与 AI 评价徽章（待评价 / pass / warn / fail / 评价过期及分数）。
- Look 列表接口支持按 `brand`、`family`、`tag`、`eval_status` 过滤：`GET /api/library/looks?family=Classic%20Negative&tag=高反差&eval_status=pass`。规范词表可通过 `GET /api/library/taxonomy?facet=family` 查询。
- 每个 Look 可一键「预览」跳转到预览工作台，或「加入组包」；也支持整包「全部加入组包」。

### 组包 · 生成可直接加载的 v2 包

![组包](docs/screenshots/build.png)

- 左侧从素材库挑选 1–18 个 Look，可按来源包筛选、按名称 / ID / 短码搜索。
- 右侧已选清单支持拖拽或上下按钮调整顺序，槽位顺序即相机内顺序；容量条实时显示 `n / 18`。
- 输出包名校验与相机规则一致（1–56 位，仅字母、数字、点、下划线、连字符）。
- 生成统一输出 ZVLOOK01 **v2** 包并自动存入素材库，展示版本、Look 数、大小、digest、MD5 与槽位清单。
- 结果支持下载 `.bin`，或直接「推送到相机」（带进度与同名覆盖确认）。

---

## 快速开始

环境要求：Python 3.10+、Node.js 20+（仅重新构建前端时需要）。

| 依赖清单 | 内容 | 用途 |
|---|---|---|
| `requirements.txt` | numpy、Pillow | 后端核心运行时（JPG/PNG 渲染、预览、素材库、组包、相机管理） |
| `requirements-arw.txt` | rawpy、tifffile、scipy（含核心依赖） | 可选：ARW 解码与内置 RAW 预处理 |
| `frontend/package.json` + `package-lock.json` | React 19、React Router 7、Vite 6、Tailwind CSS v4 | 前端构建（`npm ci` 可按锁文件复现版本） |

```powershell
# 在项目根目录执行
python -m pip install -r requirements.txt
# 需要 ARW 支持时再安装可选依赖：
# python -m pip install -r requirements-arw.txt

# 首次启动或修改前端后构建（产出 static/）
cd frontend
npm ci
npm run build
cd ..

# 启动本地服务
python backend/server.py --host 127.0.0.1 --port 8765
# 浏览器打开 http://127.0.0.1:8765/
```

也可以直接运行 `.\start.ps1`：缺少 `static/` 时会自动安装依赖并构建前端。

**局域网预览**：把监听地址改为 `--host 0.0.0.0`，同一 Wi-Fi 下的手机 / 平板访问 `http://<本机局域网IP>:8765/`；若系统防火墙拦截，需要放行对应 TCP 端口。前端已适配移动端（抽屉导航、卡片列表、自适应工具栏）。

**前端热更新开发**：先启动后端（8765），再在 `frontend/` 执行 `npm run dev`，访问 `http://127.0.0.1:5173/`（`/api` 已代理到后端）。

---

## 渲染与输入域

| 输入 | 处理方式 |
|---|---|
| ARW | `arw_worker.py` 用带 `rawpy` 的解释器调用项目内置解码器 `arw_decode.py`，读取 ARW 自身的黑电平 / 白平衡 / 缩放标签得到相机线性 `raw / 16383`，并按 LibRaw 方向标记旋转；直接进入模型，与训练 / 相机实现同域 |
| JPG / PNG | 按 `invert_st_to_base_linear` 反推相机 Standard 渲染前的线性域（原厂 gamma96 + ST 矩阵逆），属近似入口（高光已裁切） |

之后统一走：`matrix/1024` → `gamma96`（与 STOCK_GAMMA 按强度混合，再叠加 contrast / highlights / shadows / fade 的 tone10）→ 8 项 coef 色度 → 405 网格（5×9×9 非线性色度压扩）。单次多 Look 渲染在服务端串行执行，避免并发渲染峰值占用过高。

**高清导出（原分辨率）**：`POST /api/render/hd?look=<id>` 只接受单个 Look，由 `hd_render_worker.py` 按原分辨率分块渲染并返回 PNG 附件（响应头带 `X-Image-Width` / `X-Image-Height`）。ARW 走 `arw_decode.decode_camera_linear_hd()` 的全分辨率相机线性域解码 + 双线性去马赛克；JPG / PNG 保持原始像素尺寸（按 EXIF 方向校正）。24MP RAW 约需 20–30 秒；输出尺寸与预览卡片一致（例如内置 `iso100.arw` 为 `6012×4016`）。

**ARW 解码环境（可选）**：ARW 预览只依赖一个带 `rawpy` 的 Python 环境（解码逻辑内置在 `backend/arw_decode.py`，不依赖外部项目），依赖见 `requirements-arw.txt`：

```powershell
python -m pip install -r requirements-arw.txt
```

解释器优先读取环境变量 `LUT_STUDIO_PYTHON`，其次尝试项目同级的 Python 虚拟环境目录，最后回退当前解释器；本地帧池目录可用 `LUT_STUDIO_TRAINING_FRAMES` 或本地配置 `data/studio/training_frames_dir.txt` 指定。环境缺失时仅 ARW 相关功能不可用，JPG / PNG、素材库、组包与相机管理不受影响。

---

## 内置预览图

- `assets/*.arw` 为内置预览图，默认图为 `iso100.arw`，其余按文件名排序；预览页工具栏「内置图」可切换（带缩略图与分辨率），「恢复默认图」一键切回默认项。竖构图 RAW 会按正确方向显示。
- 预处理产物统一放在 `assets/previews/`：
  - `<id>_preview.png`：解码后的原图预览
  - `<id>_preview.json`：尺寸 / 域元数据
  - `<id>_raw_linear.npz`：线性域数组缓存，渲染 Look 时直接复用，不再重复解码 ARW
- 服务启动时会自动为缺失或已更新的 RAW 生成预处理；也可手动执行 `python backend/preprocess_builtin.py [--force]`。
- 环境变量 `LUT_STUDIO_BUILTIN_DIR` 可替换内置图目录。

---

## 目录结构

```
a7c_lut_studio/
├─ backend/                Python 本地服务
│  ├─ server.py            HTTP 服务 + 静态资源 + SPA 回退（默认 127.0.0.1:8765）
│  ├─ store.py             SQLite 包库（packs / looks）
│  ├─ bundle.py            ZVLOOK01 v1/v2 解析、校验、打包
│  ├─ look_schema.py       recipe schema 校验与二进制打包
│  ├─ grid_perm.py         405 网格置换表
│  ├─ render.py            Look 渲染管线（inverse-ST / camera-linear / 缓存复用）
│  ├─ arw_decode.py        内置 A7C ARW 相机线性域解码（SR2 标签、白平衡、块平均 / 全分辨率去马赛克）
│  ├─ arw_worker.py        ARW 解码子进程（调用内置解码器，需 rawpy）
│  ├─ hd_render_worker.py  高清导出子进程（原分辨率分块渲染单 Look PNG）
│  ├─ photo_dlna.py        照片接收：DLNA 图库浏览/日期合并、缩略图代理、单张与批量 ZIP 下载任务
│  ├─ studio/              滤镜工坊后端（草稿、导入校验、预览、拟合、Look 微调、入库）
│  │  ├─ taxonomy.py       规范词表与元信息归一（英文规范键 + 中文别名、标签/特征）
│  │  └─ look_eval.py      AI 评价渲染包、视觉模型 API 客户端与评分校验
│  └─ preprocess_builtin.py 内置 RAW 批量预处理脚本
├─ scripts/
│  ├─ migrate_look_metadata.py  旧库迁移：创建规范表并回填全部 Look 溯源/标签
│  └─ lut_batch.py         批量流水线：fit_summary → 评价 → 规范化入库
├─ frontend/               React + Vite + Tailwind CSS v4 源码
├─ static/                 前端构建产物（npm run build 输出，不入库）
├─ assets/                 内置预览 RAW（*.arw）与 previews/ 预处理缓存
├─ data/lut_library.db     本地包库（用户数据，不入库）
├─ data/studio/            本地工坊配置（训练参数、自定义帧、eval_config.json、evaluations/，不入库）
├─ docs/screenshots/       界面截图（本说明文档使用）
├─ samples/                单测用样例包 sample18.bin
├─ tests/                  离线单元测试
├─ tmp/                    运行时临时文件（不入库）
└─ start.ps1               Windows 一键启动脚本
```

---

## 配置与数据

- 服务参数：`--host`（默认 `127.0.0.1`）、`--port`（默认 `8765`）、`--db`（默认 `data/lut_library.db`）。
- 自定义 RAW 样张：微调页「导入自定义 RAW」上传的 `.ARW` 存于 `data/studio/custom_frames/`（环境变量 `LUT_STUDIO_CUSTOM_FRAMES` 可覆盖），会出现在预览样张下拉中供再次切换；不写入相机。
- AI 评价配置：`data/studio/eval_config.json`（环境变量 `LUT_EVAL_CONFIG` 可覆盖）配置 `base_url`、`model`、`api_key_env`（默认 `LUT_EVAL_API_KEY`）、`prompt_version`、`eval_set_version`、`frame_limit` 等；API Key 只从环境变量读取，不写入仓库。评价渲染包与评分结果存于 `data/studio/evaluations/<subject_sha256>/<run_id>/`，按内容哈希复用，配方变化自动视为过期。
- 数据库扩展：在原有 `packs` / `looks` 之外新增 `taxonomy_terms`（受控词表）、`look_provenance`（品牌/族/变体/来源/授权/输入链/拟合流水线）、`look_tags`、`evaluations`（模型、提示词/rubric 版本、成片质量/风格还原双轴分、8 维评分、flags、评价资产与过期校验）。旧库可执行 `python -B scripts/migrate_look_metadata.py` 幂等回填。
- 批量流水线：`python -B scripts/lut_batch.py --fit-root ../a7c_custom_lut/tmp/train_look` 扫描 `fit_summary.json`，渲染评价包、调用视觉模型并规范化入库；`--render-only` 只渲染不调用 API，`--no-eval` / `--no-import` / `--dry-run` 可按需裁剪步骤，汇总写 `tmp/lut_batch_summary.json`。
- 浏览器 localStorage：
  - 相机连接信息：`lutpc.cam.ip` / `lutpc.cam.port` / `lutpc.cam.token`
  - 照片接收 DLNA 地址：`lutstudio.photos.conn`（host / port）
  - 组包清单：`lutstudio.build.cart`
  - 侧边栏收起状态：`lutstudio.sidebar.collapsed`
- 相机写操作只在界面明确确认后发生；服务本身没有登录鉴权，监听 `0.0.0.0` 时请只在可信网络使用。

## 测试

```powershell
python -m unittest tests.test_studio tests.test_platform tests.test_m1 tests.test_look_tune tests.test_look_eval_metadata tests.test_photo_dlna -v
```

覆盖包解析 / 短码 / v1 升 v2、SQLite 入库与删除、组包、JPG 渲染与 inverse-ST 还原、多 Look 渲染、HTTP 路由（含 SPA 回退、导入、组包、预览、下载），以及规范词表别名归一、溯源/标签/评价表写入与过滤、评价渲染包与视觉模型请求构造、草稿评价与规范化入库流程；照片接收用本地假 DLNA MediaServer 验证图库扫描、日期回退、JPG/ARW 合并、缩略图代理、单张下载与 JPG/RAW/双格式 ZIP 批量任务。测试使用 `tmp/` 下的临时数据库并在结束时清理，不会读写 `data/lut_library.db`。

---

## 说明

本项目是一个独立拆分出来的本地工具项目，后端仅依赖 Python 标准库 + numpy / Pillow，包格式与渲染数学与上游训练管线保持一致；`data/`、`static/`、`reports/` 等本地运行数据不随仓库发布。
