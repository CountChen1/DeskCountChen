"""Desk CountChen 进程入口（``Desk CountChen`` by CountChen）。

流程：logging → 解析 --version / --open / --selfcheck → 单实例（互斥量 / 唤醒已有实例）
→ QApplication → 数据根注入 → AppController → QLocalServer → app.exec()。

命令行参数：
- ``--open <分类目录名>``：由启动器 .lnk（SAO 的 HUD 图标）传入，打开该分类的面板；
- ``--console``：带控制台窗口**真实运行**（日志同时进 stderr，便于实机排查）；
- ``--selfcheck``：仅做基础设施自检，打印"基础设施就绪"后退出（不碰互斥量）；
- ``--version``：打印产品名 + 版本 + 构建指纹后退出（零副作用，用于验真伪）。
- ``--watchdog --watchdog-parent <pid>``：以看门狗身份运行（由主实例自动派出），
  盯住主进程，非正常退出时把它拉回来；3 分钟内连崩 3 次则停手并写 crash_loop.log；
- ``--exit-report``：打印上一份"非正常退出"的证据（app.log/crash.log 尾部、
  Windows 错误事件、转储路径）；没有 stdout 时写成同名 .txt。

v1.2 关键变化（桌面图标改为 Windows 真实 .lnk 快捷方式）：
- 快捷方式的目标就是 ``pythonw.exe main.py --open <分类目录名>``，
  所以点图标 = 起第二个进程；
- 第二进程若发现互斥量已被持有，**通过 QLocalSocket 把"分类目录名 + 当前鼠标
  落点"发给第一实例，然后静默退出**（绝不再弹"已在运行"对话框）；
- 第一实例启动 QLocalServer 收消息 → 直接打开该分类的面板。

v1.4 关键变化（入口改为 SAO Utils 2 的 HUD 图标 + 数据根可配置）：
- 日志初始化仍在 ``paths.set_data_root()`` **之前**，日志永远写 ``APP_DIR``
  （数据根在 E 盘且未挂载时，也必须有日志可查）；
- QApplication 之后、构造 controller 之前读取 ``app.data_root`` 并注入 paths，
  再 ``ensure_base_dirs()``——顺序敏感：controller 构造里就会用到 DATA_ROOT。
"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QMessageBox

from app import brand, exit_diag, job_guard, paths, single_instance, watchdog
from app.config import DRAG_THRESHOLD_PX, AppConfig
from app.i18n import install_qt_translator
from app.win32 import window_ops

LOG_MAX_BYTES = 512 * 1024
LOG_BACKUP_COUNT = 2
# 稳定运行多久算"不是崩溃循环"（毫秒）：到点清空看门狗的重启计数
HEALTHY_UPTIME_MS = 60_000
# 版本号唯一来源 = app/__init__.py::__version__（经 brand 投影），不再另写字面量
APP_VERSION = brand.VERSION


def _init_logging(console: bool) -> None:
    level = logging.DEBUG if os.environ.get("DESKCOUNTCHEN_DEBUG") == "1" else logging.INFO
    fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    handlers: list[logging.Handler] = [
        RotatingFileHandler(
            paths.LOG_FILE,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
    ]
    if console:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=level, format=fmt, handlers=handlers)
    logging.getLogger("PySide6").setLevel(logging.WARNING)


def parse_open_argument(argv: list[str]) -> str | None:
    """从命令行解析 ``--open <分类目录名>``（也支持 ``--open=<名字>``）。

    桌面快捷方式传的是 ``--open "常用"``，Windows 已去掉引号，这里拿到的
    就是裸的分类目录名（可能含空格）。
    """
    for index, item in enumerate(argv):
        if item == "--open":
            if index + 1 < len(argv):
                return argv[index + 1]
            return ""
        if item.startswith("--open="):
            return item.split("=", 1)[1]
    return None


def _install_crash_handlers() -> None:
    """pythonw 没有控制台：未捕获异常与硬崩溃都必须留下可查证据。"""
    import faulthandler

    try:
        crash_file = open(paths.LOGS_DIR / "crash.log", "a", encoding="utf-8")
        faulthandler.enable(file=crash_file, all_threads=True)
        _OPEN_FILES.append(crash_file)  # 保活：被 GC 回收会关闭文件描述符
    except OSError as exc:
        logging.getLogger("main").warning("faulthandler 初始化失败: %s", exc)

    def _hook(exc_type, exc, tb) -> None:
        logging.getLogger("uncaught").critical(
            "未捕获异常（进程即将退出）", exc_info=(exc_type, exc, tb)
        )

    sys.excepthook = _hook


_OPEN_FILES: list = []


def _analyze_exit(previous_run: dict) -> None:
    """采集"上次非正常退出"的证据并写 last_exit.json（异常一律吞掉）。"""
    logger = logging.getLogger("exit_diag")
    try:
        path = exit_diag.analyze_previous(previous_run)
        logger.warning("检测到上次非正常退出：%s（证据: %s）", exit_diag.summary(), path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("退出证据采集失败: %s", exc)


def _mark_clean(reason: str) -> None:
    """把退出状态标成正常（只在"本进程确实正常收尾"时调用）。"""
    if not exit_diag.enabled():
        return
    try:
        exit_diag.mark_clean_exit(reason)
    except Exception as exc:  # noqa: BLE001 - 诊断失败绝不影响主流程
        logging.getLogger("exit_diag").warning("标记正常退出失败: %s", exc)


def _print_exit_report() -> int:
    """``--exit-report``：打印上一份非正常退出的证据。

    windowed exe 从资源管理器启动时没有可用 stdout，print 会抛 OSError；
    这种情况下把报告写成同名 .txt，让排查的人直接打开看。
    """
    text = exit_diag.report_text()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001 - 某些宿主没有 reconfigure
        pass
    try:
        print(text)
        sys.stdout.flush()
        return 0
    except OSError:
        try:
            fallback = exit_diag.report_path().with_suffix(".txt")
            fallback.parent.mkdir(parents=True, exist_ok=True)
            fallback.write_text(text, encoding="utf-8")
        except OSError:
            return 1
        return 0


def _apply_data_root() -> None:
    """读取 ``app.data_root`` 并注入 paths（失败一律回落默认 APP_DIR）。

    刻意放在日志初始化之后：日志必须写在 APP_DIR，不能被数据根带偏。
    任何异常都不外泄——配置损坏时照常启动（分类数据根退回默认目录）。
    """
    logger = logging.getLogger("main")
    try:
        cfg = AppConfig.load(paths.CONFIG_PATH)
        data_root = cfg.app.data_root
    except Exception as exc:  # noqa: BLE001 - pythonw 下异常外泄 = 静默崩溃
        logger.warning("读取数据根配置失败，使用默认数据根: %s", exc)
        return
    if data_root:
        paths.set_data_root(data_root)
    else:
        logger.info("未配置 data_root，使用默认数据根: %s", paths.DATA_ROOT)
    paths.ensure_base_dirs()


def main(argv: list[str]) -> int:
    # ``--version`` 必须在任何副作用之前：不建目录、不写日志、不碰互斥量，
    # 这样它在只读环境 / 数据盘未挂载时也能正常回答"你是谁"。
    if "--version" in argv:
        print(brand.version_line())
        return 0

    console = "--console" in argv
    # v1.2：``--console`` 改为"带控制台窗口真实运行"（QA 需要边跑边看日志），
    # 基础设施自检独立成 ``--selfcheck``（打印后立即退出，且在拿互斥量之前，
    # 这样已有实例在跑时也能自检）。
    selfcheck = "--selfcheck" in argv
    paths.ensure_base_dirs()

    # 看门狗是最早分流的一条：它不需要 Qt、不需要单实例互斥量，只要一个 pid 去盯。
    if watchdog.is_watchdog_invocation(argv):
        return watchdog.run_watchdog(argv)

    if "--exit-report" in argv:
        return _print_exit_report()

    _init_logging(console)
    _install_crash_handlers()
    logger = logging.getLogger("main")

    if selfcheck:
        print("基础设施就绪")
        return 0

    # 先把"我是被谁拉起来的、有没有被别的程序的作业对象绑死"写进日志：
    # 以后再出现"关掉某个软件我也跟着没了"，日志能直接给出答案（见 job_guard）。
    ctx = job_guard.describe()
    logger.info(
        "启动环境：父进程=%s(pid=%s)；在作业对象里=%s；kill-on-close=%s；可脱离=%s",
        ctx["parent_name"] or "未知", ctx["parent_pid"] or "未知",
        ctx["in_job"], ctx["kill_on_job_close"], ctx["breakaway_allowed"],
    )
    if ctx["kill_on_job_close"] and not console and not job_guard.escape_disabled():
        # 被别的程序的作业绑住 = 那个程序一退出，我们必被强杀、连日志都留不下。
        # 这里换成独立进程重开一份（等本进程放开单实例互斥量后再起），然后自己退出。
        if job_guard.relaunch_detached(sys.executable if getattr(sys, "frozen", False) else sys.argv[0]):
            logger.warning(
                "检测到本进程被 %s 的作业对象绑定（kill-on-close），已改为独立进程重新启动",
                ctx["parent_name"] or "未知程序",
            )
            return 0

    window_ops.set_app_user_model_id(brand.APP_USER_MODEL_ID)

    app = QApplication(argv)
    app.setApplicationName(brand.PRODUCT_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setQuitOnLastWindowClosed(False)  # 托盘常驻；窗口只隐藏不关闭
    # 面板条目拖拽阈值固定 4px：全局设置让 QListView 原生拖拽与需求一致
    QApplication.setStartDragDistance(DRAG_THRESHOLD_PX)
    # Qt 自带对话框（取色框等）切换为中文；失败只记日志，不影响启动
    install_qt_translator(app)

    # 数据根必须在构造 controller 之前注入（controller 构造里就会用 DATA_ROOT）
    _apply_data_root()
    logger.info("%s 启动：版本 %s；数据根 = %s；程序目录 = %s",
                brand.PRODUCT_NAME, APP_VERSION, paths.DATA_ROOT, paths.APP_DIR)

    open_dir = parse_open_argument(argv)
    # 第二实例的鼠标位置就是用户双击桌面图标的落点；必须在任何阻塞前取
    cursor = QCursor.pos()

    if not window_ops.acquire_single_instance_mutex():
        if open_dir is None:
            logger.info("已有 %s 实例在运行，本次不再启动", brand.PRODUCT_NAME)
            return 0
        logger.info("已有 %s 实例在运行，尝试唤醒（dir=%s）", brand.PRODUCT_NAME, open_dir)
        if single_instance.send_open_request(open_dir, cursor.x(), cursor.y()):
            return 0  # 静默退出：面板由已运行实例弹出
        # 唤醒失败（旧版本实例 / 端点不可用）→ 才降级为提示框
        QMessageBox.warning(
            None, brand.PRODUCT_NAME,
            f"{brand.PRODUCT_NAME} 已在运行，但无法唤醒已有实例。",
        )
        return 0

    if console:
        # 带控制台运行：日志同时输出到 stderr，便于在真实桌面上排查
        logger.info("%s %s 以控制台模式启动", brand.PRODUCT_NAME, APP_VERSION)

    # 走到这里说明本进程就是"真正在跑的那个实例"，退出状态文件归它管。
    # 上一份若没收尾（clean=False）= 上次非正常退出：先记账，开工 3 秒后再收证据
    # （不能挡住启动，用户双击图标是为了立刻看到面板）。
    # 第二实例（双击图标唤醒）在上面的互斥量分支就返回了，绝不会覆盖这份状态。
    previous_run = None
    if exit_diag.enabled():
        try:
            previous_run = exit_diag.mark_start(APP_VERSION, brand.version_line())
        except Exception as exc:  # noqa: BLE001 - 诊断失败绝不影响启动
            logger.warning("退出诊断打点失败: %s", exc)

    from app.controller import AppController

    controller = AppController(app)
    server = single_instance.SingleInstanceServer()
    if not server.start():
        logger.warning("单实例唤醒服务启动失败：双击桌面图标将无法唤起本实例")
    server.open_requested.connect(controller.open_panel_for_dir)

    controller.start()
    if open_dir:
        # 本进程就是由 .lnk 拉起的第一个实例：直接打开对应分类
        controller.open_panel_for_dir(open_dir, cursor.x(), cursor.y())

    # 派一个独立看门狗盯住本进程：崩了/被强杀就拉回来，正常退出就不管。
    # 必须放在拿到单实例互斥量之后 —— 只有"真正在跑的那个实例"才需要一个看门狗。
    if not console:
        if watchdog.spawn_for_current_process():
            logger.info("已派出看门狗进程（独立于本进程树）")
            # 稳定跑满 60 秒就把"最近重启次数"清零：避免几次互不相干的偶发崩溃
            # 攒成一次误判的"崩溃循环"，导致以后不再自动拉起。
            QTimer.singleShot(HEALTHY_UPTIME_MS, watchdog.mark_healthy)
        else:
            logger.warning("看门狗派出失败：本次异常退出后不会自动重启")

    if exit_diag.enabled():
        app.aboutToQuit.connect(lambda: _mark_clean("app.quit"))
        if previous_run is not None:
            # 延后 3 秒再采集证据（wevtutil / 转储扫描都慢，不能挡启动）
            QTimer.singleShot(3000, lambda prev=previous_run: _analyze_exit(prev))

    ret = app.exec()
    # 明确留一条"正常退出"的记录：日志里只有"启动完成"却没有任何退出行 = 被外部强杀
    logger.info("%s 正常退出：返回码 %s", brand.PRODUCT_NAME, ret)
    server.stop()
    controller.shutdown()
    return ret


if __name__ == "__main__":
    try:
        _exit_code = main(sys.argv)
    except Exception:  # noqa: BLE001 - pythonw 下必须留下堆栈，否则"静默崩溃"
        logging.getLogger("main").exception("主流程异常退出")
        raise
    sys.exit(_exit_code)
