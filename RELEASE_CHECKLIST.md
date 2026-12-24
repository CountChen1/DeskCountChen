# 发布清单（推 GitHub / 打公开包前逐条过）

> 这份清单是给"发布这个动作"用的，不随程序分发。

## 1. 版本号

- [ ] `app/__init__.py::__version__` 已顺延（绝不复用已发布过的版本号，绝不覆盖旧 Release 的包）。
- [ ] `DeskCountChen.exe --version` 的构建指纹是最新提交，不是上一版。

## 2. 必做：不要打包"退出诊断"

`app/exit_diag.py` 是**本地排查工具**，它会收集本机路径、Windows 事件日志
（Application Error 1000）、`crash.log` 尾部，并写 `last_exit.json` /
`last_exit.txt`。这些不该出现在公开发布包里。

做法（二选一，推荐第一种）：

- [ ] `tools/build_dist.py --public` 打包 —— 会把 `build_info.PUBLIC_RELEASE = True`
      写进构建指纹，`exit_diag.enabled()` 自动返回 False，整套采集逻辑不启动；
- [ ] 或者把 `app/exit_diag.py` 顶部 `ENABLED = True` 改成 `False` 后再打包。

打完必须确认：

- [ ] 新装环境里跑起来后，数据目录 `.logs\` **不出现** `exit_state.json` / `last_exit.json`。
- [ ] `DeskCountChen.exe --exit-report` 输出"没有非正常退出记录"或直接不出文件。

> 看门狗（`app/watchdog.py`，`--watchdog`）是**正式功能**，正常打包，不需要排除。

## 3. 隐私审计（打 zip 之前）

- [ ] 成品目录里没有 `data/`、`.config.json`、`.desktop_icons.json`、`.logs/`、`.icons/`
      之类属于本机的运行数据。
- [ ] 没有本机绝对路径（`E:\desktopbox`、`C:\Users\Z\...`、桌面分类文件夹名）。
- [ ] 没有个人快捷方式、截图、测试残留、临时脚本。

## 4. 打包与冒烟

- [ ] `tools/build_dist.py`（或 `--public`）跑通，结尾出现"冒烟通过"与"打包完成"。
- [ ] `dist\DeskCountChen\使用说明.txt` 存在且为 UTF-8 with BOM + CRLF。
- [ ] 压成 `DeskCountChen-<版本>-win64.zip`，文件名带版本号。

## 5. Release

- [ ] tag 与版本号一致（`v<版本>`）。
- [ ] Release 附件带上面那个 zip（用户要求：源码 + 可安装成品都要有）。
- [ ] Release 说明写清楚这一版改了什么、已知问题。
- [ ] 旧的 Release 与旧包**保持原样**，不删不改。
