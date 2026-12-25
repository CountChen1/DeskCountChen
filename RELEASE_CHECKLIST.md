# 发布清单（推 GitHub / 打公开包前逐条过）

> 这份清单是给"发布这个动作"用的，不随程序分发。

## 1. 版本号

- [ ] `app/__init__.py::__version__` 已顺延（绝不复用已发布过的版本号，绝不覆盖旧 Release 的包）。
- [ ] `DeskCountChen.exe --version` 的构建指纹是最新提交，不是上一版。

## 2. 退出诊断 / 看门狗：已在 3.5.11 整体移除（无需再排除）

历史原因：程序早期反复"自己不见了"，加过 `app/exit_diag.py`（收集本机路径、
Windows 事件日志、写 `last_exit.json`）和 `app/watchdog.py`（`--watchdog`
独立进程自动重启主进程）。这类东西不该随公开包发出去，所以以前的清单要求
发版时用 `--public` 关掉。

3.5.11 起两套代码**已从仓库删除**（用户确认问题不再复现，要求卸载），
`main.py` 里不再有 `--watchdog` / `--exit-report` 参数，也不再写
`exit_state.json` / `last_exit.json` / `crash_loop.log`。因此：

- [ ] 不需要 `--public` 也能直接发；`--public` 参数仍然保留（只是把
      `build_info.PUBLIC_RELEASE = True` 写进构建指纹，不再影响任何功能）。
- [ ] 打完可顺手确认：新装环境 `.logs\` 里只有 `app.log` / `crash.log`，
      没有 `exit_state.json` / `last_exit.json` / `watchdog.log`。

> 以后如果再出现"程序自己退出"，需要重新搬回诊断能力：从 `v3.5.10` 那个 tag
> 或本地备份里取回 `app/exit_diag.py`、`app/watchdog.py` 与 `main.py` 对应分支。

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
