# Desk CountChen 桌面分类悬浮图标层 —— 架构设计与任务分解

> **文档类型**：增量系统架构设计（SOP 第 2 步，仅描述本次新增图标层，不重写 v2.0）
> **架构师**：高见远（Bob）
> **上游输入**：`docs/prd-desktop-icons.md`（PM 许清楚，最终收敛版 D1–D6）
> **基线**：v2.0.0（Python + PySide6 / Windows）；**版本号不在本次改动范围**（仍是 `2.0.0`，PRD 的 v2.1.0 仅为建议）
> **实现约束**：不改 `main.py` 主流程与 `app/controller.py` 既有方法语义；不改 `PanelWindow`/`PanelGrid` 内容与交互；不动分类数据与 `.order.json`；不动 `.launchers` 旧入口；不改源码态数据根行为。

## 增量修订（2026-12-19 晚，优先于下文全部旧决策）

- `IconSlot` 新增 `size_px`（0=跟随全局，32–128）与 `rotation`（0–360°）；`PlacedIcon` 同步透传两个字段。
- `compute_free/row/column` 按每槽位尺寸重算紧包围盒；横条/竖条超屏仍整组自适应收缩。`compute_ring` 默认中心：配置无效/中心被隐藏时取第一个可见分类。
- `compute()` 对 `free/ring` 直接返回基准落位：**圆环不再应用单图标偏移**（偏移是旧版“图标消失”根因）。
- `IconWindow`/`RingWindow` 统一实现边框感应缩放（8px，箭头光标）、Ctrl+拖动旋转、操作提示信号；锁定布局时三者全部禁用。
- `RingWindow.ring_drop(cat, target, global_pos)` 由 overlay 的 `_on_ring_drop` 处理：调用 `config.swap_categories` 换位；被拖者是中心时把目标设为新中心，原中心落到扇形槽位。
- 新增 `app/desktop_icons/menu_dismiss.py`：40ms 轮询 `GetAsyncKeyState` + `QCursor.pos()`，点菜单矩形外即 `menu.close()`；子菜单经 `QApplication.topLevelWidgets()` 一并纳入保护。
- 操作提示用独立 `QLabel`（Frameless + Tool + StaysOnTop + NoActivate），缩放开始时显示、松开时隐藏。

---

## 增量修订（2026-12-19，优先于下文旧 D6）

- 布局模式仅展示 `row | column | ring`；`free` 只作为旧配置兼容值保留。
- 新增 `layout_locked`：未锁定时三种布局都允许单图标拖动；锁定时清除偏移并按纯布局重排。
- `IconSlot` 新增 `offset_x/offset_y/has_offset`，布局计算先求基准落位，再按未锁定状态应用偏移并 clamp 到虚拟桌面。
- 圆环 `PlacedIcon` 携带扇形几何（角度、跨度、内外半径、窗口内圆心）；整个圆环由单一 `RingWindow` 统一绘制，避免多个重叠桌面子窗口互相遮挡。各扇形独立命中/拖动，中心分类使用圆形路径，透明间隙通过联合 mask 点击穿透。
- 新增 `background_style/background_color/background_opacity`；透明样式强制透明度 0，玻璃样式使用半透明渐变填充。

---

## 0. 代码现状核实结论（设计前置）

动手设计前已逐文件核实，以下为影响架构的硬事实：

| 事实 | 证据 | 对设计的影响 |
|---|---|---|
| 启动链 `QApplication → AppController → start() → app.exec()`，`QLocalServer.open_requested → open_panel_for_dir` | `main.py:144-194` | 图标层在 `controller.start()` 内装配，无需改 `main.py` |
| `start()` = `_ensure_categories/_setup_tray/_sync_shortcuts/_schedule_save` | `controller.py:109-116` | 新增 `_setup_desktop_icons()` 插入点；分类变化统一收尾在 `_after_categories_changed()`（`controller.py:269-273`） |
| 面板关闭有 **40ms 轮询兜底**（`OutsideClickWatcher` + `GetAsyncKeyState` + 落点在面板矩形外） | `panel_watch.py:214-259`、`PanelWindow.showEvent` | **点击图标必在面板矩形外 → 会触发面板 click-outside 关闭**，图标联动存在竞态，必须设计快照机制且**不能改 PanelWindow** |
| 面板是 `FramelessWindowHint \| Tool \| WindowStaysOnTopHint` 普通顶层窗口 | `panel_window.py:160-165` | 面板天然在所有桌面之上 → 满足 D5"面板置顶于图标层之上"，图标层无需特殊 z 序配合 |
| `open_panel(cat_id, anchor)` 内部先 `close_panel()` 再 new 一个 `PanelWindow`，`activateWindow()` 抢焦点 | `controller.py:277-328` | 图标点击复用该入口即可开/切面板；"再点收起"需 controller 判定，不能改面板 |
| `win32/consts.py` **v1.2 已删除全部桌面/置底 API**（`SetWindowPos`/`SetParent`/`Progman`/`IsWindowVisible`/`ShowWindowAsync`/`GWL_EXSTYLE` 均无声明） | `consts.py` 文件头 + 全文 | 桌面层方案需要重新补齐 ctypes 声明（64 位句柄安全、`argtypes/restype` 必须显式） |
| `win32/window_ops.py` 约定"除 shell_open 外不抛异常、失败返回安全值" | `window_ops.py:1-12` | 新增桌面层 API 必须遵循同一约定，失败只记日志不崩溃 |
| 配置原子写 `atomic_write_json`（tmp→fsync→os.replace），损坏回退默认且不覆盖原文件 | `config.py:76-91, 372-392` | 新配置直接复用，不重写持久化轮子 |
| `APP_DIR` 永远不随数据根漂移；frozen 态 `APP_DIR = <部署根>\data`；`DATA_ROOT` 可被 `app.data_root` 改写 | `paths.py:93-118` | **frozen 态 `APP_DIR == DATA_ROOT`**；源码态 `APP_DIR = %USERPROFILE%\DeskCountChen`。新增配置放 `APP_DIR` 不受数据根漂移影响（详见 §3.2 决策） |
| `IconCache.category_pixmap(cat, px)` / `default_icon(px)` 可直接取分类图标 | `icon_provider.py:317,342` | 外层图标复用同一图标源，视觉一致、零重复实现 |
| 托盘菜单由 `menus.build_tray_menu` 构建、动作经 `_dispatch_tray` 分发 | `menus.py`、`controller.py:225-243` | 图标层右键菜单**独立构建**（新模块），不塞进托盘菜单，避免污染 v2.0 交互 |

---

## Part A：系统设计

### 1. 方案选型与关键理由

#### 1.1 核心难点：Win+D / 速览桌面可见性

**历史失败根因**（PRD §1.1）：v1.0 每分类一个"自绘置底悬浮窗"，本质是**普通顶层窗口**（`WindowStaysOnBottomHint`）。Win+D 的语义是"显示桌面 = 最小化所有顶层窗口"，因此悬浮窗被系统一起最小化；靠看门狗轮询救回 → 肉眼抖动（先消失、再被拉回）。这条路已被验证失败，本次不得重走。

**必须正面解决**：让图标层**不属于"顶层窗口"集合**，从而 Win+D 根本不会去最小化它——这是从"事后补救"转为"结构性免疫"的关键。

#### 1.2 候选方案对比与取舍

| 方案 | 机制 | Win+D 可见 | 抖动 | 不抢焦点/不进任务栏 | 矩形外穿透 | 结论 |
|---|---|---|---|---|---|---|
| A. 普通顶层窗 + `WindowStaysOnBottom` + 看门狗 | v1.0 老路 | ❌ 被一起最小化后救回 | ❌ 肉眼抖动 | 部分（需 NOACTIVATE） | ✅ | ❌ 已验证失败，否定 |
| B. **桌面子窗口嵌入**（Progman / WorkerW / SHELLDLL_DefView） | `SetParent` 到桌面宿主，成为桌面层子窗口 | ✅ **结构性免疫**：Win+D 只操作顶层窗口，子窗口不在其列 | ✅ **零轮询、零抖动** | ✅ 天然（非顶层 + `WS_EX_NOACTIVATE`) | ✅ 每图标独立小窗 | ✅ **推荐** |
| C. 往桌面写 `.lnk` 快捷方式 | v1.2 老路 | ✅ 系统原生 | ✅ | ✅ | ✅ | ❌ 被产品决策排除：写桌面文件、占原生图标位、无法圆环/固定空位/不补位 |
| D. DWM / DirectComposition 桌面合成层 | 私有合成 API | ✅ 理论可行 | ✅ | — | — | ❌ 需未公开 API、跨版本极不稳定、实现成本失控，否定 |
| E. Shell 事件订阅 + 轮询补偿（Win+D 后重新 show） | 事后补救 | ⚠️ 勉强达 ≤1s | ❌ 有闪烁 | ✅ | ✅ | ❌ 同 A 的抖动根因，仅否定 |

**选型结论：采用方案 B —— 桌面子窗口嵌入（Desktop Child Window Embedding）。**

#### 1.3 方案 B 如何逐条满足决策

1. **Win+D / 速览桌面可见（R02）**：`SetParent(icon_hwnd, desktop_host_hwnd)` 后，图标窗口的父窗口非 NULL，**不是顶层窗口**。Windows 执行"显示桌面"时枚举并最小化的是顶层窗口集合；桌面子窗口不在其中 → **不会被最小化，也无需救回**。Aero Peek（任务栏悬停速览）时系统让顶层窗口透明以露出桌面，桌面子窗口属于桌面层，随桌面一起保持可见。全程无定时器、无轮询 → **零抖动**。
2. **普通窗口遮挡（R03）**：普通应用窗口是独立顶层窗口，其 z 序永远在整个桌面层（含 Progman/WorkerW 及其全部子窗口）之上 → 前台/最大化时自然覆盖图标层。图标层 `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` → 不抢焦点、不进任务栏、不进 Alt+Tab。
3. **重叠时图标层在上（D4）**：`SetParent` 到 `SHELLDLL_DefView` 的父窗口（含 DefView 的 WorkerW，找不到则 Progman），再 `SetWindowPos(hwnd, HWND_TOP, ...)` 置于 DefView 之前 → 图标层绘制在原生桌面图标（SysListView32）之上。
4. **矩形外完全穿透（D4）**：**每分类一个独立小窗口**，窗口矩形 = 图标+文字的紧包围盒，矩形外根本没有窗口 → 点击/双击/右键/框选全部直接落到桌面原生图标，穿透最彻底（优于"一个大透明窗 + `setMask`"方案：后者即使 mask 外穿透，整窗仍可能截获部分 Shell 消息，且多屏负坐标下 mask 换算复杂）。
5. **面板置顶 + 图标层保持可见（D5）**：面板是 `WindowStaysOnTopHint` 的**顶层 Tool 窗口**，天然在桌面层之上 → 面板在图标层之上；图标层是桌面子窗口，面板显示/隐藏不影响其可见性 → **不淡出、不隐藏**，无需任何额外代码。

#### 1.4 Qt 原生窗口如何接入桌面层

- 自由/横条/竖条的每个图标窗口是 `QWidget`；圆环则使用一个 `RingWindow` 承载全部扇形。两者 flags = `FramelessWindowHint | Tool`，属性 `WA_TranslucentBackground`，并在 `show()` 之后用 `int(winId())` 取 HWND。
- 依次：`SetWindowLongPtr(GWL_EXSTYLE, 原值 | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, 清 WS_EX_APPWINDOW)` → `SetParent(hwnd, host)` → `SetWindowPos(hwnd, HWND_TOP, ..., SWP_NOACTIVATE | SWP_SHOWWINDOW)`。
- **几何更新走 Win32 `SetWindowPos(hwnd, ..., SWP_NOZORDER | SWP_NOACTIVATE)`，不走 Qt `move()`**：对已 `SetParent` 到外部 HWND 的窗口，Qt 的 `move()` 坐标语义可能变化；显式用 `ScreenToClient(host, pt)` 把"全局物理像素"换算成父客户区坐标，最可控。
- **坐标基准统一**：持久化与布局计算全部用 **Qt 逻辑坐标**；渲染清晰度由各屏 `devicePixelRatio` 决定。Win32 边界入口处：逻辑坐标 × 对应屏 DPR → 物理像素 → `ScreenToClient` → 父客户区。DPR 换算封装在 `win32/desktop_host.py`，纯函数部分可单测。

#### 1.5 失败回退（不崩溃、降级可观测）

按"逐级降级"设计，任何一级失败都只记日志、不影响程序其余功能：

| 级别 | 触发条件 | 行为 | 用户体感 |
|---|---|---|---|
| L0 正常 | 找到含 `SHELLDLL_DefView` 的 WorkerW | SetParent 到其父，`SetWindowPos` 到 DefView 之上 | 完整功能（本方案验收基准） |
| L1 降级 | 找不到 DefView，但 `Progman` 存在 | SetParent 到 Progman，`SetWindowPos(HWND_TOP)` | 图标层可见，层级可能与原生图标略不同，**Win+D 免疫仍成立** |
| L2 兜底 | Progman 也不存在（第三方桌面 / 远程会话 / 极端 Shell 状态） | 不嵌入；图标窗口作为普通 `Tool | WindowStaysOnBottom` 窗口显示，并启用低频（≥1s）可见性探针尽力恢复 | **Win+D 可能隐藏图标层**（明确记录的降级体验，不作为验收基准）；托盘入口与面板完全不受影响 |
| L3 关闭 | `DesktopIconOverlay.start()` 抛异常 | 吞掉异常、记 error 日志、**不创建任何图标窗口**，程序照常启动 | 图标层不出现，其余功能 100% 可用 |

#### 1.6 可验证的探针 / 测试方法

- **`win32/desktop_host.py` 提供探针 API**（供 QA 脚本调用，不参与业务）：
  - `probe_host_chain() -> dict`：返回 `progman/defview/workerw/host` 的 HWND 与类名，证明宿主解析路径。
  - `probe_window(hwnd) -> dict`：返回 `GetAncestor(hwnd, GA_PARENT)`、`IsWindowVisible(hwnd)`、`GetWindowRect`、exstyle，断言 **`GetAncestor(hwnd, GA_PARENT) == host`**。
    - **⚠️ 真机验证修正（不可退回 `GetParent`）**：Qt 顶层 Tool 窗 `SetParent` 到 WorkerW 后并**没有 `WS_CHILD` 样式**，`GetParent()` 返回的是 owner（此处为 NULL）→ **`GetParent()==0` 属正常现象，不是失败**。判父必须用 `GetAncestor(hwnd, GA_PARENT)`，它沿 parent 链返回实际宿主 WorkerW。
- **真实桌面 Win+D 探针**（`tests/qa_probe_windd_icons.py`，QA 在真机跑）：
  1. 启动程序 → 断言每个图标 `GetAncestor(hwnd, GA_PARENT) == host`（即 `probe_window.ancestor == host`）、`visible == True`；**不要断言 `GetParent()==host`（它恒为 0）**。
  2. `keybd_event(VK_LWIN+D)`（或调用 Shell"显示桌面"）→ 每 100ms 采样一次 `IsWindowVisible` + 截图，断言 **≤1s 内图标可见且位置/像素一致、无闪烁帧**。
  3. 悬停任务栏"显示桌面"按钮（Aero Peek）→ 截图断言图标随桌面显现。
  4. 最大化一个普通窗口 → `WindowFromPoint(图标中心)` 断言顶层是普通窗口而非图标窗口（证明被遮挡）。
  5. 打开面板 → 断言图标窗口仍 visible；点另一分类图标 → 断言面板切换、图标层仍 visible。
  6. 重启程序 → 断言 `GetAncestor(hwnd, GA_PARENT)` 判父正确、无残留窗口、磁盘无新文件。

---

### 2. 模块 / 文件列表（相对 `desktopbox/`）

**新增（9 个）**：

| 文件 | 职责 |
|---|---|
| `app/desktop_icons/__init__.py` | 包声明 + 模式常量导出 |
| `app/desktop_icons/config.py` | 图标层配置数据类 + `load/save`（复用 `atomic_write_json`）+ 稳定槽位增删改 |
| `app/desktop_icons/layout.py` | **纯函数**布局算法：自由/横/竖/圆环/中心/空位/多屏 clamp（不依赖 Qt/Win32） |
| `app/desktop_icons/icon_window.py` | 单个图标窗口（`QWidget`）：绘制图标+文字、鼠标按下/拖动/右键信号、矩形紧包围盒 |
| `app/desktop_icons/overlay.py` | `DesktopIconOverlay` 管理器：窗口集合、布局应用、桌面层嵌入、分类同步、生命周期、联动信号 |
| `app/desktop_icons/context_menu.py` | 图标右键菜单构建（布局切换 / 圆环中心 / 隐藏 / 恢复），动作以回调分发 |
| `app/win32/desktop_host.py` | Win32 桌面层边界：宿主解析、SetParent/SetWindowPos/exstyle、坐标换算、探针（遵循"不抛异常"约定） |
| `tests/test_desktop_icons_layout.py` | 纯函数布局单测（含空位、clamp、多屏、中心去重） |
| `tests/qa_probe_windd_icons.py` | 真实桌面 Win+D 探针（离屏 + 实机两种模式） |

**修改（3 个，只加必要的行，不改既有语义）**：

| 文件 | 改动 |
|---|---|
| `app/win32/consts.py` | 补齐桌面层 ctypes 声明与常量（`FindWindowW`/`EnumWindows`/`FindWindowExW`/`SendMessageTimeoutW`/`SetParent`/`SetWindowPos`/`GetWindowLongPtrW`/`SetWindowLongPtrW`/`GetParent`/`IsWindowVisible`/`GetWindowRect`/`ScreenToClient`/`ClientToScreen`/`GetSystemMetrics` 等 + `WS_EX_*`/`HWND_TOP`/`SWP_*`/`GWL_EXSTYLE`/`SMTO_*`/`0x052C`），全部显式 `argtypes/restype` |
| `app/paths.py` | 新增 `DESKTOP_ICONS_CONFIG_PATH = APP_DIR / ".desktop_icons.json"` 与目录常量（不改任何既有路径语义） |
| `app/controller.py` | 新增 `self.desktop_icons` 装配、`start()` 加一行 `_setup_desktop_icons()`、`_after_categories_changed()` 加一行同步、`shutdown()` 加一行销毁、新增 2 个图标联动槽；**既有方法体不改动** |

**明确不改**：`main.py`、`app/config.py`（`AppConfig` 不塞新字段）、`app/windows/panel_window.py`、`app/windows/panel_grid.py`、`app/windows/panel_watch.py`、`app/desktop_shortcuts.py`、`app/order_store.py`、`app/slot_ops.py`、`.launchers/*`、`app/__init__.py`（版本号）。

---

### 3. 数据结构与配置 schema

#### 3.1 配置 schema（`APP_DIR/.desktop_icons.json`）

```json
{
  "version": 1,
  "mode": "free",
  "ring_center": { "enabled": false, "cat_id": null },
  "anchor_screen": "",
  "icon_px": 64,
  "slots": [
    { "index": 0, "cat_id": "cat_a1b2c3d4", "hidden": false, "x": 120, "y": 96,  "has_pos": true },
    { "index": 1, "cat_id": null,         "hidden": false, "x": 240, "y": 96,  "has_pos": true },
    { "index": 2, "cat_id": "cat_e5f6a7b8", "hidden": true, "x": 360, "y": 96,  "has_pos": true },
    { "index": 3, "cat_id": "cat_9c8d7e6f", "hidden": false, "x": 0,   "y": 0,   "has_pos": true }
  ]
}
```

**字段语义**：

- `mode`：`free | row | column | ring`。仅 `free` 允许拖动摆放；其余为自动陈列、不可拖拽换序（D6）。
- `slots`：**稳定槽位列表，顺序即槽位 ID（`index`），永不压缩**。
  - `cat_id`：占用该槽位的分类；`null` = 空位（分类被删除后置空，槽位保留）。
  - `hidden`：用户右键"隐藏当前图标" → `true` 但 **保留 `cat_id`**，以便"恢复"时回到原槽位/原位置（区别于删除）。
  - `x/y`：自由布局下的**全局逻辑坐标**；整组布局下忽略但保留（切回自由时原样恢复，满足 P1 空位固化）。
  - `has_pos`：**是否已有有效的自由坐标**（`has_free_coord()` 判定依据）。因为 `(0,0)` 是**合法桌面坐标**（屏幕左上角的真实落点），不能再用"x/y 是否为 `(0,0)`"当"未设置"哨兵——合法拖到 `(0,0)` 的图标会被误判为未摆放、进而被自动重排覆盖。故显式用本布尔位区分"**未设置**（`has_pos=false`）"与"**合法 `(0,0)`**（`has_pos=true` 且 x=y=0，见 schema 第 4 项）"。
    - 兼容：`version` 仍为 1；**旧配置文件无 `has_pos` 字段时按 `x != 0 or y != 0` 推断**（工程师 `IconSlot.from_dict` 实现），即旧的非零坐标视为已设置、旧的 `(0,0)` 视为未设置——与旧行为一致，不破坏既有配置。新写入的字段一律显式带 `has_pos`。
- `ring_center`：圆环中心。`enabled=true` 且 `cat_id` 非空时，该分类**从圆环槽位中逻辑排除**（显示时跳过，槽位不动），在中心单独绘制（满足 A5"中心分类不重复出现"）。仅开开关未指定分类 → 中心显示空位。
- `anchor_screen`：整组布局基准屏标识（Qt `screen.name()`；空串 = 主屏）。整组布局只按单一屏可用区陈列，不跨屏（A4）。

#### 3.2 配置放置决策（重要）

- **结论：新增独立文件 `APP_DIR/.desktop_icons.json`，不塞进 `.config.json`。**
- 理由：
  1. **兼容性**：`AppConfig` 的 `Settings/CategoryConfig` 结构与迁移逻辑（`config.py:324-370`）零改动，旧配置、旧字段、损坏回退行为完全不变。
  2. **语义正确**：布局/位置/可见性是"程序 UI 偏好"，随程序走（程序私有目录），不随分类数据根漂移。源码态数据根可被 `app.data_root` 指向 E 盘，若把布局写进数据根，换数据根就丢布局——与"重启恢复"诉求冲突。
  3. **frozen 态自然一致**：frozen 态 `APP_DIR = <部署根>\data`（`paths.py:68-73`），与 `DATA_ROOT` 默认同址，因此**也满足 PRD A7"配置存于数据根"的实质**；源码态则留在 `%USERPROFILE%\DeskCountChen`，符合"源码态数据行为不变"。
  4. **容错**：`load()` 复用 `AppConfig.load` 同款策略——文件缺失/损坏/字段缺失 → 返回默认配置（自由布局 + 全部可见 + 为空分类分配槽位），**不覆盖原文件**。
- **已确认（原 A-1，PM/主理人 已收敛并同步 PRD）**：配置路径定为 `APP_DIR/.desktop_icons.json`，PRD 元信息、§5.5、§6、§9.2 A7 四处措辞已同步为同一口径（frozen 态 `APP_DIR` = 部署根 `data`，不跟随可切换的 `DATA_ROOT` 漂移；源码态在 `%USERPROFILE%\DeskCountChen`）。本设计与 PRD 一致，按此定稿实现。

#### 3.3 配置数据类（方法签名见 §4）

```python
@dataclass
class RingCenterConfig:
    enabled: bool = False
    cat_id: str | None = None

@dataclass
class IconSlot:
    index: int                 # 稳定槽位 ID
    cat_id: str | None         # None = 空位（删除）/ hidden 时保留
    hidden: bool = False
    x: int = 0                 # 自由布局全局逻辑坐标
    y: int = 0
    # (0,0) 是合法坐标，不做哨兵；显式标记是否已有自由坐标。
    # 旧配置无此字段时按 x/y 是否非 (0,0) 推断，保持兼容。
    has_pos: bool = False

    def has_free_coord(self) -> bool:
        """是否已有有效自由坐标（(0,0) 只要 has_pos=True 就是有效落点）。"""
        return bool(self.has_pos)

@dataclass
class DesktopIconsConfig:
    version: int = 1
    mode: str = MODE_FREE
    ring_center: RingCenterConfig = field(default_factory=RingCenterConfig)
    anchor_screen: str = ""
    icon_px: int = 64
    slots: list[IconSlot] = field(default_factory=list)
```

---

### 4. 类 / 接口设计（方法签名级）

```mermaid
classDiagram
    class DesktopIconsConfig {
        +int version
        +str mode
        +RingCenterConfig ring_center
        +str anchor_screen
        +int icon_px
        +list~IconSlot~ slots
        +to_dict() dict
        +from_dict(d) DesktopIconsConfig$
        +load(path) DesktopIconsConfig$
        +save(path) None
        +ensure_slot(cat_id) IconSlot
        +slot_for(cat_id) IconSlot|None
        +set_hidden(cat_id, hidden) None
        +set_ring_center(cat_id|None) None
        +sync_categories(categories) None
    }
    class IconSlot {
        +int index
        +str|None cat_id
        +bool hidden
        +int x
        +int y
        +bool has_pos
        +to_dict() dict
        +from_dict(d) IconSlot$
        +has_free_coord() bool
    }
    class RingCenterConfig {
        +bool enabled
        +str|None cat_id
        +to_dict() dict
        +from_dict(d) RingCenterConfig$
    }
    class PlacedIcon {
        +str cat_id
        +int slot_index
        +int x
        +int y
        +int w
        +int h
        +bool is_center
    }
    class LayoutEngine {
        +compute(config, categories, screens) list~PlacedIcon~$
        +compute_free(slots, categories, w, h, virtual_rect) list~PlacedIcon~$
        +compute_row(slots, categories, w, h, avail, gap) list~PlacedIcon~$
        +compute_column(slots, categories, w, h, avail, gap) list~PlacedIcon~$
        +compute_ring(slots, categories, w, h, avail, radius, center) list~PlacedIcon~$
        +clamp_point(x, y, w, h, rect) tuple$
        +resolve_anchor_screen(config, screens) QScreen|None$
    }
    class IconWindow {
        +pressed = Signal(str)$
        +clicked = Signal(str)$
        +context_menu_requested = Signal(str, QPoint)$
        +drag_finished = Signal(str, int, int)$
        +__init__(cat, icon_cache, px, parent)
        +set_icon(pixmap) None
        +set_placement(gx, gy, w, h) None
        +set_draggable(enabled) None
        +mousePressEvent(ev) None
        +mouseMoveEvent(ev) None
        +mouseReleaseEvent(ev) None
        +contextMenuEvent(ev) None
    }
    class DesktopIconOverlay {
        +icon_pressed = Signal(str)$
        +icon_clicked = Signal(str)$
        +mode_changed = Signal(str)$
        +__init__(controller, config, icon_cache, parent)
        +start() bool
        +stop() None
        +apply_layout() None
        +sync_categories(categories) None
        +hide_icon(cat_id) None
        +restore_icon(cat_id) None
        +set_mode(mode) None
        +set_ring_center(cat_id|None) None
        +icon_center(cat_id) QPoint
        +on_geometry_change() None
        +_on_icon_pressed(cat_id) None
        +_on_icon_clicked(cat_id) None
        +_on_drag_finished(cat_id, x, y) None
        +_on_context_menu(cat_id, pos) None
        +windows dict~str, IconWindow~
    }
    class ContextMenuBuilder {
        +build(parent, cat_id, config, categories, dispatch) QMenu$
        +ACTION_SET_MODE = "set_mode"$
        +ACTION_RING_CENTER = "ring_center"$
        +ACTION_HIDE = "hide_icon"$
        +ACTION_RESTORE = "restore_icon"$
    }
    class DesktopHost {
        +find_host() tuple|None$
        +enter_layer(hwnd, host) bool$
        +place_child(hwnd, host, gx, gy, w, h, dpr) bool$
        +leave_layer(hwnd) None$
        +probe_host_chain() dict$
        +probe_window(hwnd) dict$
        +logical_to_client(gx, gy, dpr) tuple$
    }
    class AppController {
        +start() None
        +shutdown() None
        +open_panel(cat_id, anchor) None
        +close_panel() None
        +_after_categories_changed() None
        +_setup_desktop_icons() None
        +on_icon_pressed(cat_id) None
        +on_icon_clicked(cat_id) None
        -_icon_press_snapshot tuple|None
    }
    class PanelWindow {
        +closed = Signal(str)$
        +show()
    }

    DesktopIconsConfig "1" *-- "many" IconSlot : contains
    DesktopIconsConfig "1" *-- "1" RingCenterConfig : contains
    DesktopIconOverlay "1" *-- "many" IconWindow : owns
    DesktopIconOverlay "1" --> "1" DesktopIconsConfig : reads/writes
    DesktopIconOverlay "1" --> "1" LayoutEngine : calls
    DesktopIconOverlay "1" --> "1" DesktopHost : calls
    DesktopIconOverlay "1" --> "1" ContextMenuBuilder : calls
    ContextMenuBuilder ..> DesktopIconsConfig : mutates via dispatch
    LayoutEngine ..> PlacedIcon : produces
    AppController "1" *-- "1" DesktopIconOverlay : assembles
    AppController "1" --> "1" PanelWindow : opens/closes (unchanged)
    DesktopIconOverlay ..> AppController : icon_pressed/clicked signals
    note for DesktopHost "probe_window 判父用 GetAncestor(hwnd, GA_PARENT=1)；图标窗为顶层 Tool 窗无 WS_CHILD，GetParent() 恒为 0 属正常"
```

**关键接口契约（给工程师）**：

- `LayoutEngine.compute(...)` 为**纯函数**：输入配置 + 分类 + 屏幕列表，输出 `list[PlacedIcon]`，不读文件、不碰 Qt 窗口、不调 Win32 → 可直接单测。
- `DesktopHost.find_host()` 返回 `(host_hwnd, defview_hwnd)` 或 `None`；`enter_layer/place_child/leave_layer` 失败返回 `False/None`，**绝不抛异常**（沿用 `window_ops` 约定）。
- `DesktopHost.probe_window(hwnd)` 判父一律用 `GetAncestor(hwnd, GA_PARENT)`，**不用 `GetParent()`**：图标窗是顶层 Tool 窗（无 `WS_CHILD`），`GetParent()` 取的是 owner（NULL→0），恒为 0 属正常；`GetAncestor(..., GA_PARENT)` 才沿 parent 链返回宿主 WorkerW。探针字典建议同时给出 `ancestor_parent` 与 `get_parent` 两个值，便于对照取证。
- `DesktopIconOverlay.icon_center(cat_id)` 返回该图标的**全局逻辑坐标中心**，供 controller 作为面板锚点（复用 `open_panel` 的 1×1 锚点矩形，面板贴着图标弹出）。
- `AppController.on_icon_pressed/on_icon_clicked` 为新增槽；`_icon_press_snapshot` 保存 `(cat_id, 按下瞬间的 active_cat_id)`，解决 §1.2 的联动竞态（详见 §5.2）。

---

### 5. 关键调用流程 / 时序

#### 5.1 启动装配

```mermaid
sequenceDiagram
    participant M as main.py
    participant C as AppController
    participant O as DesktopIconOverlay
    participant H as DesktopHost
    participant W as IconWindow
    participant T as 托盘

    M->>C: AppController(app)
    M->>C: start()
    C->>C: _ensure_categories() / _setup_tray() / _sync_shortcuts()
    C->>O: _setup_desktop_icons() → DesktopIconOverlay(...).start()
    O->>H: find_host()
    alt 找到 DefView/WorkerW
        H-->>O: (host, defview)
    else 仅 Progman
        H-->>O: (progman, None) 降级 L1
    else 全失败
        H-->>O: None 降级 L2/L3
    end
    O->>O: config.load(APP_DIR/.desktop_icons.json)
    O->>O: config.sync_categories(cfg.categories) 为新分类分配稳定槽位
    O->>LayoutEngine: compute(config, categories, screens)
    LayoutEngine-->>O: list[PlacedIcon]
    loop 每个可见非 hidden 槽位
        O->>W: new IconWindow(cat, icon_cache, px)
        O->>H: enter_layer(winId, host)
        O->>H: place_child(winId, host, x, y, w, h, dpr)
        W->>C: pressed/clicked/context_menu_requested/drag_finished 连接
    end
    O-->>C: start() -> bool
    C->>T: _schedule_save()
    Note over O,W: 图标层就绪；全程无看门狗轮询
```

#### 5.2 单击图标 → 开面板 / 再点收起（含竞态解法）

```mermaid
sequenceDiagram
    participant U as 用户
    participant W as IconWindow
    participant O as DesktopIconOverlay
    participant C as AppController
    participant P as PanelWindow
    participant Watch as OutsideClickWatcher

    U->>W: 左键按下图标 A
    W->>O: pressed(cat_A)
    O->>C: on_icon_pressed(cat_A)
    C->>C: _icon_press_snapshot = (cat_A, active_cat_id) 记录按下瞬间快照
    Note over Watch: 40ms 轮询：落点在面板矩形外 → click-outside 即将触发
    U->>W: 左键抬起（未超拖动阈值 → 判定为点击）
    W->>O: clicked(cat_A)
    O->>C: on_icon_clicked(cat_A)
    alt 快照.active_cat_id == cat_A（同分类再点 → 收起）
        C->>P: close_panel()
    else 快照为其它分类或 None（打开/切换）
        C->>P: open_panel(cat_A, anchor=overlay.icon_center(cat_A))
        P->>Watch: show() 启动 300ms 宽限 + 40ms 轮询
    end
    C->>C: _icon_press_snapshot = None
    Note over Watch,P: watcher 可能的 click-outside 关闭与本次开/切由快照判据化解：同分类=关，其它=开
```

**竞态为何必须这样解**：`OutsideClickWatcher.poll_once()`（`panel_watch.py:249`）的判据是"按下 + 落点在面板矩形外"，图标必在面板矩形外 → 面板会在点击图标后 40ms 内被 watcher 关闭，并把 `active_cat_id` 置 `None`（`_on_panel_closed`）。若 `on_icon_clicked` 直接读实时 `active_cat_id` 判 toggle，则"同分类再点收起"会被误判成"打开"（因为已被 watcher 清空）。**用按下瞬间快照判 toggle 即可化解，且完全不改 PanelWindow/panel_watch**。

> 边界：watcher 关闭旧面板走 80ms 淡出 → `closed` 信号 → `_on_panel_closed`；若此时 controller 已 `open_panel(新分类)`，`active_cat_id` 已是新值，`_on_panel_closed` 的 `if self.active_cat_id == cat_id` 不成立 → 不会误清新面板（安全）。

#### 5.3 右键菜单 → 布局 / 圆环中心 / 隐藏 / 恢复

```mermaid
sequenceDiagram
    participant U as 用户
    participant W as IconWindow
    participant O as DesktopIconOverlay
    participant Menu as ContextMenuBuilder
    participant Cfg as DesktopIconsConfig

    U->>W: 右键图标 A
    W->>O: context_menu_requested(cat_A, global_pos)
    O->>Menu: build(parent, cat_A, config, categories, dispatch)
    Menu-->>U: QMenu.exec(pos)
    alt 切换布局
        U->>Menu: set_mode(row|column|ring|free)
        Menu->>O: dispatch → set_mode()
        O->>Cfg: config.mode = mode; save()
        O->>O: apply_layout() 全量重排（空位保留）
    else 圆环中心
        U->>Menu: ring_center(cat_X|None)
        Menu->>O: dispatch → set_ring_center()
        O->>Cfg: ring_center.cat_id = cat_X（该分类圆环中逻辑排除）
        O->>O: apply_layout()（中心绘制 cat_X，圆环不再重复）
    else 隐藏当前图标
        U->>Menu: hide_icon(cat_A)
        Menu->>O: dispatch → hide_icon()
        O->>Cfg: slot.hidden = True（保留 cat_id/x/y 空位）
        O->>W: destroy 窗口 A；其余图标位置完全不变
    else 恢复隐藏图标
        U->>Menu: restore_icon(cat_X)（子菜单列出 hidden 项）
        Menu->>O: dispatch → restore_icon()
        O->>Cfg: slot.hidden = False
        O->>W: 在原槽位/原位置重建窗口 X（不补位、不动其他图标）
    end
```

#### 5.4 Win+D / 速览桌面（结构性免疫，无时序补偿）

```mermaid
sequenceDiagram
    participant U as 用户
    participant Shell as Windows Shell
    participant Host as Progman/WorkerW
    participant W as IconWindow(桌面子窗口)
    participant App as 普通顶层窗口

    Note over W,Host: 启动已 SetParent(W, Host)，W 非顶层
    U->>Shell: Win+D
    Shell->>App: 最小化所有顶层窗口
    Shell-->>W: 不枚举（非顶层）→ 不最小化
    Note over W: 保持可见、z 序不变、无抖动、无探针介入
    U->>Shell: 悬停"显示桌面"(Aero Peek)
    Shell->>App: 顶层窗口透明化
    Shell-->>W: 桌面层保持原样 → 随桌面显现
```

#### 5.5 退出清理

```mermaid
sequenceDiagram
    participant U as 用户
    participant M as main.py
    participant C as AppController
    participant O as DesktopIconOverlay
    participant H as DesktopHost
    participant Disk as 磁盘

    U->>C: 托盘退出 → app.quit()
    M->>C: shutdown()
    C->>O: stop()
    O->>H: leave_layer(hwnd) 逐个（SetParent NULL / 销毁）
    O->>Disk: config.save()（atomic_write_json）
    O->>O: 销毁全部 IconWindow；清空窗口表
    C->>C: 关面板 / 停 watch / tray.hide / cfg.save / 释放互斥量
    Note over Disk: 桌面无新增/残留文件；.launchers 旧入口原样保留
```

---

### 6. 布局算法（纯函数）

**统一约定**：`icon_px = config.icon_px`（默认 64）；图标窗口矩形 `w = icon_px + 边距`、`h = icon_px + 文字行高 + 边距`（具体常量由工程师定义，全文件统一）。"占用槽位"= `cat_id != None and hidden == False and 分类仍存在`；"空位/隐藏位"= 不绘制图标但**保留槽位序号**。

1. **自由布局（`free`）**：对 `has_free_coord()==True` 的占用槽位用其 `slot.x/y`（全局逻辑坐标），`clamp_point` 到**虚拟桌面矩形**（`QGuiApplication.screens()` 几何并集，支持负坐标）；**未设置坐标（`has_pos=false`）的槽位先自动分配一个初始位置**（新建分类 / 旧配置未摆放的情况），避免所有无坐标槽位堆叠在 `(0,0)`。拖动落点即写回 `slot.x/y` 并置 `slot.has_pos=True`，去抖落盘。**唯一允许拖动摆放的布局**。
2. **横向长条（`row`）**：取 `anchor_screen` 可用区（`screen.availableGeometry()`，逻辑坐标）。**全槽位（含空位）按 `slot.index` 升序等宽占位**，间距 `gap`；整体宽度 = `n_slots × iw + (n_slots − 1) × actual_gap`（`iw/actual_gap` 由下方"整组自适应收缩"求得，**含空位**，空位留白不压缩），整体在可用区内水平居中、垂直靠近底部。整体锚点**只 clamp 一次**（整组已保证装得下，不逐图标 clamp）。每个图标的 `PlacedIcon.w/h = iw/ih`，`IconWindow` **按该实际 rect 绘制**（收缩后图标与文字同步缩小）。
3. **竖向长条（`column`）**：同上，改为垂直排列、整体居中/靠右，按 `slot.index` 排列，空位留白；主方向为高（`ih`）、交叉方向为宽（`iw`），同样整组锚点只 clamp 一次、按实际 rect 绘制。
   - **整组自适应收缩（`fit_strip_size`，row/column 共用）**：先按原始图标尺寸与间距试算整组占用；**仅在超屏时**依次收缩，保证"整组仍是单条/单列、不换行、不重叠、完整纳入可用区"：
     1. **第一步**：只压间距 `actual_gap`（图标尺寸不动），下限 0；
     2. **第二步**：若压完间距仍超主方向（`n × iw + (n−1) × gap > avail_main`），则**宽高等比缩小**图标（`scale = avail_main / (n × main)`，`cross` 同步乘 `scale`），`actual_gap` 归 0；
     3. **第三步**：交叉方向也超限（如任务栏导致可用高度很小）时，再按交叉方向比例继续等比缩小 `main/cross`；
     4. **第四步**：修正取整误差（主方向仍超则 `main` 逐 1 递减），确保严格装得下。
     - **正常数量不变**：若能装下，`fit_strip_size` 原样返回原始尺寸与间距，**不改变既有视觉**（无收缩、无抖动）。
     - **约束**：`n` 含空位（空位也占一份尺寸/角度，绝不压缩）；收缩结果满足 `n × main + (n−1) × gap ≤ avail_main` 且 `cross ≤ avail_cross`；全程保持槽位顺序与单条/单列形态。
4. **圆环（`ring`）**：圆心 = 基准屏可用区中心；参与圆环的槽位 = 占用槽位 **减去** 圆环中心指定的 `cat_id`；按这些槽位的 `slot.index` 在原序列中的位置均分角度 `θ = 2π·k / n`（`n` = 参与圆环的槽位数，含空位留角）；半径 `R = min(avail.width(), avail.height()) / 2 - margin - w/2`；坐标 `cx + R·cosθ, cy + R·sinθ`，再 `clamp_point`。**空位占角度但不绘制**。
5. **圆环中心**：`ring_center.enabled && cat_id` → 该分类在圆心绘制 `is_center=True`，并从圆环角度分配中排除（因而不重复）。仅开开关未指定 → 圆心显示一个空位（不绘制图标）。
6. **多屏 clamp**：自由布局跨屏拖动 → clamp 到虚拟桌面矩形；整组布局只用单一 `anchor_screen` 可用区 → clamp 到该屏。屏幕移除/任务栏移动/分辨率变化触发 `on_geometry_change()` → 重新 `compute()` 并重排；自由布局图标不自动移动，仅越界者 clamp；空位全程保留。
7. **空位不压缩（R09）**：任何布局下，槽位 `index` 集合与配置中的 `slots` 一一对应；隐藏/删除只改该槽位的 `cat_id`/`hidden`，**绝不改变其他槽位的 `index` 与 `x/y`**；新增分类用 `ensure_slot()` 取第一个 `cat_id is None` 的空位复用，否则追加新槽位（追加不移动已有槽位）。

---

### 7. Win32 边界与风险 / 回退

#### 7.1 新增 ctypes 声明清单（`app/win32/consts.py`）

- **函数**：`FindWindowW`、`EnumWindows`、`FindWindowExW`、`SendMessageTimeoutW`、`SetParent`、`SetWindowPos`、`GetWindowLongPtrW`、`SetWindowLongPtrW`、`GetParent`、`IsWindowVisible`、`GetWindowRect`、`GetClassNameW`、`ScreenToClient`、`ClientToScreen`、`GetSystemMetrics`、`GetWindowThreadProcessId`（已存在可复用）。
  - **`GetAncestor` 已存在、无需新增**：`consts.py:186` 已有 `_GetAncestor`（`argtypes=[HWND, c_uint]`，`restype=HWND`），直接复用。Win32 的 `GetAncestor` 无 A/W 版本（不接收字符串），故不存在 `GetAncestorW`，**不要按 `GetAncestorW` 去找符号**。
- **常量**：`WS_EX_NOACTIVATE=0x08000000`、`WS_EX_TOOLWINDOW=0x00000080`、`WS_EX_APPWINDOW=0x00040000`、`GWL_EXSTYLE=-20`、`HWND_TOP=0`、`SWP_NOACTIVATE=0x0010`、`SWP_SHOWWINDOW=0x0040`、`SWP_NOZORDER=0x0004`、`SWP_NOSIZE=0x0001`、`SMTO_NORMAL=0x0000`、`SPI_*`（如需）、`WM_*`、`0x052C`（触发 WorkerW 创建的私有消息）。
  - **判父常量 `GA_PARENT=1`（需新增）**：Win32 标准为 `GA_PARENT=1`、`GA_ROOT=2`、`GA_ROOTOWNER=3`。现有 `consts.py:151` 的 `GA_ROOT=2` 是正确的根窗口常量，**不要把它当成 `GA_PARENT`**（真机同步中提到的"GA_PARENT=2"实为 `GA_ROOT=2`）——判"直接父=宿主 WorkerW"必须用 `GA_PARENT=1`。
- **硬性约束**（沿用 `consts.py` 文件头）：所有 HWND/HANDLE 函数显式 `argtypes/restype`（64 位安全）；HRESULT 用 `c_long` 承载不用 `ctypes.HRESULT`。

#### 7.2 宿主解析伪码（工程师照此实现，`window_ops` 风格不抛异常）

```
progman = FindWindowW("Progman", None)
if progman: SendMessageTimeoutW(progman, 0x052C, 0, 0, SMTO_NORMAL, 1000, None)  # 幂等
defview = None; worker_host = None
EnumWindows(回调):
    w = 当前顶层窗口
    d = FindWindowExW(w, 0, "SHELLDLL_DefView", None)
    if d: defview = d; worker_host = w   # 含 DefView 的 WorkerW/Progman
host = worker_host or progman
return (host, defview) if host else None
```

> 说明：把图标窗口 `SetParent` 到 `worker_host`（DefView 的父），再 `SetWindowPos(HWND_TOP)` → 位于 DefView 之上。实际层级在 Win10/11 多版本有差异，**必须用 §1.6 探针在真机确认**，并把 `host` 解析结果写进日志。

#### 7.3 风险登记册

| # | 风险 | 影响 | 缓解 / 回退 |
|---|---|---|---|
| K1 | Win10/11/不同 build 的 WorkerW 层级差异 | `host` 解析失败或层级不对 | 多路径解析 + L1/L2 降级 + 真机探针逐版本验证；日志打印完整 host chain |
| K2 | `SetParent` 后 Qt `move()` 坐标语义异常 | 图标位置错乱 | 几何更新一律走 Win32 `SetWindowPos` + `ScreenToClient`，Qt 只管内容/事件 |
| K3 | 透明窗口的圆角/空隙仍吃掉鼠标事件 | 矩形内透明区不能穿透 | 窗口矩形紧贴"图标+文字"，空隙由窗口间距形成 → 矩形外无窗口；圆角装饰在矩形内（可接受） |
| K4 | 图标层是桌面子窗口 → 点击图标的 `QMenu` 弹出位置/焦点异常 | 右键菜单不显示或立即消失 | 菜单用 `QMenu.exec(pos)`（自身顶层弹出窗口），并 `WA_ShowWithoutActivating` 处理图标窗口；真机探针验证 |
| K5 | 面板 40ms watcher 与图标点击竞态 | 收起/切换判定错乱 | §5.2 快照机制；QA 用探针连续点击验证 |
| K6 | 远程桌面 / RDP / 第三方桌面 | 桌面层结构不同 | L2/L3 降级，记录日志，功能不崩；明确不作为验收基准 |
| K7 | 多屏负坐标 / DPI 混合缩放 | 坐标持久化错乱 | 全程 Qt 逻辑坐标；Win32 边界按各屏 DPR 换算；`clamp_point` 支持虚拟桌面负坐标 |
| K8 | 程序异常退出遗留子窗口 | 桌面残留图标 | 子窗口由 Qt 父对象托管，进程退出 OS 自动回收；不写桌面文件 → 无磁盘残留 |

---

## Part B：任务分解

### 8. Required Packages

沿用现有依赖，**不新增第三方包**：

```
- PySide6（现有）：Qt Widgets / QtCore / QtGui / QtNetwork
- Python 标准库 ctypes（现有）：桌面层 Win32 边界，consts.py 已建立模式
- pytest（现有，tests/ 已在用）：纯函数布局单测
```

> 无 pip 新依赖；构建/打包脚本（`tools/build_dist.py`）无需改动，新增模块会随 `app` 包被打进 onedir 产物。

### 9. 任务列表（按依赖排序，≤5 个）

| Task ID | 任务名 | 源文件 | 依赖 | 优先级 | 可并行 |
|---|---|---|---|---|---|
| **T01** | 基础层：路径 + Win32 声明 + 配置数据层 | `app/paths.py`(改)、`app/win32/consts.py`(改)、`app/win32/desktop_host.py`(新)、`app/desktop_icons/__init__.py`(新)、`app/desktop_icons/config.py`(新) | — | P0 | 与 T02 可并行（T02 纯函数不依赖 Win32） |
| **T02** | 纯布局算法 + 单测 | `app/desktop_icons/layout.py`(新)、`tests/test_desktop_icons_layout.py`(新) | T01（仅配置数据类；可先以接口桩并行开发） | P0 | 与 T01 并行 |
| **T03** | 图标窗口 + 桌面层嵌入 + 探针 | `app/desktop_icons/icon_window.py`(新)、`app/desktop_icons/overlay.py`(新)、`tests/qa_probe_windd_icons.py`(新) | T01, T02 | P0 | 依赖 T01/T02 完成 |
| **T04** | 右键菜单 + 交互联动 + 分类同步 | `app/desktop_icons/context_menu.py`(新)、`app/desktop_icons/overlay.py`(补交互)、`app/controller.py`(改) | T03 | P0 | 依赖 T03 |
| **T05** | 生命周期收尾 + 多屏/DPI 适配 + 集成验收 | `app/controller.py`(补 `shutdown`/`_after_categories_changed`)、`app/desktop_icons/overlay.py`(补 `on_geometry_change`)、`tests/qa_probe_windd_icons.py`(补实机断言) | T04 | P0 | 依赖 T04 |

**各任务验收点**：

- **T01**：`paths.DESKTOP_ICONS_CONFIG_PATH` 指向 `APP_DIR/.desktop_icons.json`；`consts.py` 全部新增声明有显式 `argtypes/restype`（导入无异常）；`DesktopIconsConfig.load()` 对缺失/损坏文件返回默认且不覆盖原文件；`ensure_slot()` 复用空位、不压缩。
- **T02**：`LayoutEngine.compute()` 对自由/横/竖/圆环/中心/隐藏/删除空位/多屏负坐标/越界 clamp 逐项单测通过；断言"隐藏某槽位后其余槽位坐标与 index 不变"。
- **T03**：真机 `GetAncestor(hwnd, GA_PARENT) == host`、`visible == True`（`GetParent()==0` 属正常，不得据此判失败）；Win+D 后 ≤1s 可见且无闪烁；矩形外点击穿透到桌面；普通窗口最大化时遮挡图标层。
- **T04**：单击开/切面板、同分类再点收起（快照机制）；右键菜单四项可用、切换布局/中心/隐藏/恢复即时生效；分类增删改后图标层同步；面板打开期间图标层保持可见。
- **T05**：退出无残留、配置已持久化；多屏/任务栏移动/分辨率变化后图标不丢失、越界 clamp、空位保留；既有 `tests/` 全绿（尤其面板/槽位/配置相关）。

### 10. 任务依赖图

```mermaid
graph LR
    T01[T01 基础层<br/>路径+Win32声明+配置] --> T03[T03 图标窗口+桌面嵌入+探针]
    T01 -.可并行.-> T02[T02 纯布局算法+单测]
    T02 --> T03
    T03 --> T04[T04 右键菜单+交互联动+分类同步]
    T04 --> T05[T05 生命周期+多屏适配+集成验收]
```

### 11. 测试策略

1. **纯函数布局测试**（`tests/test_desktop_icons_layout.py`，无 Qt/桌面）：
   - 四种 `mode` 各自输出坐标符合预期；`ring_center` 指定分类时圆环不重复、中心有该分类；
   - **空位不压缩**：构造含 `cat_id=None` 与 `hidden=True` 的槽位，断言其他槽位 `index/x/y` 完全不变；
   - `clamp_point` 覆盖主屏、多屏负坐标、越界；`anchor_screen` 变化时整组重算锚点但槽位顺序不变。
2. **配置容错测试**（并入 T01 单测）：文件缺失 / JSON 损坏 / 字段缺失 / 旧版本文件 → 返回默认配置、不覆盖原文件；`sync_categories` 对新增/删除/重命名分类的槽位行为。
3. **离屏控件测试**（`tests/qt_support.py` 现有 `offscreen` 模式）：用假 `IconCache` + `QApplication(offscreen)` 构造 `IconWindow`，断言信号在按下/点击/拖动阈值/右键时正确发射，`set_placement` 不改变窗口内容。
4. **真实桌面 Win+D 探针**（`tests/qa_probe_windd_icons.py`，QA 真机执行）：按 §1.6 六步逐项断言，**这是 Win+D 诉求的唯一权威验收**；离屏模式只做逻辑自检，不替代真机。
5. **回归**：跑全量 `tests/`（面板关闭、槽位持久化、配置、单实例、快捷方式），确认零改动区域无回归；重点确认 `.launchers` 与面板内容逐项一致。

### 12. Shared Knowledge（跨任务约定，工程师必读）

- **不抛异常约定**：`win32/desktop_host.py` 除 `place_child` 返回 bool 外，所有 API 失败记日志并返回安全默认值（`None/False`），与 `window_ops.py` 一致。
- **坐标单一口径**：持久化与布局一律 **Qt 逻辑坐标**；Win32 边界才做 DPR 换算；`devicePixelRatio` 只影响图标渲染清晰度，不影响几何。
- **配置唯一写入口**：图标层配置只经 `DesktopIconsConfig.save()`（`atomic_write_json`）落盘；拖动落点、右键设置均去抖（建议 200–400ms）后调用，避免频繁写盘。
- **空位语义独立**：面板内 `.order.json` 仍是"密集插入不补位"，桌面图标层槽位是"保留空位"，两者**互不读写、互不迁移**。
- **面板零改动**：`PanelWindow`/`PanelGrid`/`panel_watch` 一行不改；联动只通过 controller 新方法 + 图标层信号完成。
- **版本号**：`app/__init__.py` 保持 `2.0.0`，本次不改；不要写 v2.1.0 字面量。
- **日志**：桌面层 host 解析结果、探针断言、降级级别必须写 `app.log`，便于真机排查（沿用现有 `logging` 约定）。
- **图标来源**：外层图标复用 `IconCache.category_pixmap(cat, px)`，无自定义图时 `default_icon(px)`，与面板视觉一致。

### 13. Anything UNCLEAR（待明确事项 —— 已全部闭环）

PM 许清楚与主理人已逐条确认全部事项，产品侧无遗留待确认项，设计按以下定稿实现：

| # | 事项 | 定稿结论 | 状态 |
|---|---|---|---|
| A-1 | 配置路径（PRD 原 A7 字面"数据根" vs 本设计 `APP_DIR`） | 统一为 `APP_DIR/.desktop_icons.json`；PRD 元信息、§5.5、§6、§9.2 A7 四处已同步，与本设计 §3.2 完全一致 | ✅ 已确认关闭 |
| A-2 | 图标窗口矩形具体尺寸（图标边距 / 文字行高） | 工程师定常量，全模式统一；"紧贴图标+文字、矩形外穿透"落实 D4（PM 认可） | ✅ 已闭环 |
| A-3 | 整组靠边/居中、圆环半径/间距数值 | 整组居中、间距 12px、半径按可用区（单屏可用工作区为基准），真机调优（PM 认可） | ✅ 已闭环 |
| A-4 | `anchor_screen` 默认选择策略 | 默认主屏（空串）；后续可扩展"按图标最多所在屏"（PM 认可，纯技术默认） | ✅ 已闭环 |
| A-5 | Win10/11 各 build 的 WorkerW 层级差异 | 逐级降级 + 真机探针 + host chain 日志（PM 认可，纯技术默认） | ✅ 已闭环 |
| A-6 | 远程桌面/RDP 场景 | L2/L3 降级，不列为验收基准（与 PRD §7 验收范围一致，PM 认可） | ✅ 已闭环 |

> 全部 6 项已闭环，设计侧零待明确项、零阻塞；工程师可按定稿立即开工，T01/T02 可并行。

---

## 附：本次增量 Mermaid 源文件

- 类图：`docs/desktop-icons-class-diagram.mermaid`
- 时序图：`docs/desktop-icons-sequence-diagram.mermaid`

（旧的 `docs/class-diagram.mermaid` / `docs/sequence-diagram.mermaid` 属 v2.0 既有系统图，本次不覆盖。）
