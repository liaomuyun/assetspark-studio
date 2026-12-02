# AssetSpark Studio + `spark-core`

面向游戏道具返修与植被资产质检的 **确定性工程工作台与共享内核**（单色无色偏 UI · GameSparker 级三栏资产库 · Blender 4.5 无头四视图审计 · MCP JSON-RPC 2.0）。

> Deterministic Game Prop PBR Repair & Foliage QA Workbench built on a shared kernel (`spark-core`), featuring a neutral dark-monochrome GameSparker-grade 3-pane Asset Library, Three.js 3D viewport, Voronoi EDT alpha-edge defringing, headless Blender 4.5 multi-view inspection, and an 8-tool MCP JSON-RPC 2.0 server.

---

## 核心界面预览 / Workbench Preview

| 三栏资产库与工单分仓（`game_prop_repair`） | 3D 视口分屏与资源详情（`TK-101`） |
|---|---|
| ![AssetSpark 3-Pane Asset Library](docs/screenshots/as_lib_grid.png) | ![AssetSpark 3D Split View](docs/screenshots/as_lib_split.png) |

| 植被独立分仓与 AI 语义检索（`VG-201`） | 「引用给 Agent」上下文托盘与 MCP 执行 |
|---|---|
| ![Foliage AI Semantic Search](docs/screenshots/as_lib_foliage_ai.png) | ![Agent Context Tray & MCP](docs/screenshots/as_lib_agent_tray.png) |

| 版本管理与 V1 → V2 SHA-256 回滚 | 植被透贴 Voronoi Mip0/2/4 去白边对照 |
|---|---|
| ![Version Management](docs/screenshots/as_lib_versions.png) | ![Voronoi Mipmap Halo Audit](docs/screenshots/voronoi_mips_sheet.png) |

---

## 仓库结构 / Repository Layout

```text
assetspark-studio/
├── spark-core/                 # 共享确定性内核（34 项单元测试）
│   ├── spark_core/
│   │   ├── manifest.py         # SHA-256 资产清单、PIL 中位切分 5 主色提取与哈希缓存复用
│   │   ├── library.py          # 目录树、6 维筛选、5 维排序、中英 AI 语义检索、Agent 引用打包
│   │   ├── annotator.py        # 2D/3D 冻结帧画框 → 二值遮罩 PNG + 烧录图 + 返修指令 JSON
│   │   ├── gate.py             # 8×8 SHA-256 锁区、法线/Alpha 校验、报告聚合
│   │   ├── layout_audit.py     # 合规/对比度/安全区检查内核
│   │   ├── docs_canvas.py      # 可编辑 Markdown 规范与 .canvas 蓝图读写
│   │   └── mcp_kernel.py       # 轻量 MCP JSON-RPC 2.0 内核（stdio + HTTP POST）
│   ├── web_kit/                # 共享单色前端组件（对比滑块 / 冻结帧批注器 / 蓝图画布）
│   └── tests/                  # 34 项确定性单元测试
└── assetspark-game-studio/     # 双分仓游戏/植被工程工作台（28 项集成与协议测试）
    ├── server.py               # 本地 HTTP 工作台服务（默认端口 8791）
    ├── backend/                # 像素级 TA 算法（Voronoi EDT 去白边 / 法线单位向量修复 / PBR 热力图）
    ├── mcp_server/             # 8 工具 MCP JSON-RPC 2.0 服务端（as_*）
    ├── scripts/                # Blender 4.5 无头四视图与网格质检脚本 + 自动化测试套件
    ├── data/                   # 独立分仓规范文档、蓝图、工单与 Blender 审计基线
    └── public/                 # 三栏资产库、Three.js 3D 视口、通道对照与版本管理前端
```

---

## 核心工程特性 / Key Capabilities

1. **严格业务分仓（零跨仓混用）**：
   - **`game_prop_repair`（游戏道具返修台 · `TK-101..103`）**：管理 `treasure_chest_pbr.glb` 等 21 项道具资产，支持 Three.js 3D 视口（PBR / 线框 / 法线 / 剪影）、六通道 PBR 热力图、法线单位向量自修（均值偏移 `0.0914 → 0.0019`）与 Blender 4.5 无头四视图实检（`103,330 tris`、`2 UV`、`0` 退化面）。
   - **`foliage_asset_qa`（植被资产质检台 · `VG-201..202`）**：管理 `island_tree_02.glb`、`courtyard_fern.glb` 及季相透贴共 16 项资产，内置 SciPy Voronoi EDT 透明边缘 RGB 扩色算法——`Mip0` 白边从 `0.4041 → 0.00008`，`Mip2 → 0`，`Mip4 0.4040 → 0.04635`，同时 **Alpha 通道 SHA-256 逐字节恒等**（`0 px` 改动）。
2. **GameSparker 级单色三栏资产库**：
   - 左栏目录层级树、智能视图（全部 / 收藏 / 最近 / 已批注）、工单筛选、收藏文件夹与快捷入口。
   - 中栏 `关键词 / AI 语义` 双模式检索、6 维筛选（类型 / 格式 / 日期 / 批注 / 尺寸 / 主色色相）、5 维排序、`网格 / 列表 / 分屏 / 单图` 视图切分、`Space` QuickLook 速览、右键菜单与批量操作。
   - 右栏 `资源详情`（信息 / 批注 / 闸口）含像素实算 5 主色板、可编辑标签与持久化描述，底部吸底 **`🔗 引用给 Agent`**。
3. **「引用给 Agent」上下文托盘 + 8 工具 MCP JSON-RPC 2.0**：
   - 一键打包多选资产的 `@asset:` 句柄、文件路径、尺寸、5 主色、SHA-256、标签与批注为 Markdown / JSON-RPC 请求，直连本地 MCP 端点执行校验。
   - 暴露 8 个工具：`as_manifest_search`、`as_validate_asset`、`as_repair_foliage_voronoi`、`as_repair_normal_map`、`as_blender_inspect_and_render`、`as_freeze_frame_annotate`、`as_docs_io`、`as_export_delivery_bundle`。

---

## 快速启动 / Quick Start

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 启动 AssetSpark Studio 工作台

```bash
python -B assetspark-game-studio/server.py 8791
```

打开浏览器访问 `http://127.0.0.1:8791/` 即可体验完整三栏资产库、3D 视口、Voronoi 去白边对照、冻结帧批注与内置 MCP 控制台。

> **可选 Blender 4.5 联检**：如果本机已安装 Blender 4.x，将其加入 `PATH` 或设置环境变量 `BLENDER_EXE=/path/to/blender` 即可启用实时无头四视图重渲与网格统计。

### 3. 运行 MCP stdio 服务

```bash
python -B assetspark-game-studio/mcp_server/assetspark_mcp.py
```

---

## 自动化测试 / Automated Verification

```bash
# 1. 运行共享确定性内核单元测试（34 项）
cd spark-core && python -B -m unittest discover -s tests -v && cd ..

# 2. 运行 AssetSpark Studio 全链路与 MCP 协议测试（28 项）
python -B assetspark-game-studio/scripts/test_assetspark.py
```

实测结果：**`spark-core` 34/34 PASS** + **`assetspark-game-studio` 28/28 PASS**（总计 **62/62 通过**）。

---

## License

MIT License © 2026 [Muyun Liao (廖牧云)](https://github.com/liaomuyun)
