"""把文件 / 文件夹「删除到回收站」——``SHFileOperationW`` 的 ctypes 包装。

为什么不直接 ``shutil.rmtree``：删除分类目录是**用户可见的破坏性动作**，
必须能反悔。走回收站（``FOF_ALLOWUNDO``）后，误删能从资源管理器还原整目录。

不弹系统确认框：调用方（controller）自己负责提示与确认，两个框叠在一起
会让用户以为程序抽风。
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from pathlib import Path

logger = logging.getLogger(__name__)

FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
FOF_NOCONFIRMMKDIR = 0x0200


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", ctypes.c_uint16),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def recycle(path: str | Path) -> tuple[bool, str]:
    """把路径移入回收站。

    Returns:
        ``(是否成功, 失败原因)``。成功时原因为空串。
        路径本来就不存在也算成功（幂等：调用方可能已经把它删掉了）。
    """
    target = Path(str(path))
    if not target.exists():
        return True, ""
    if not str(target).strip():
        return False, "路径为空"
    # pFrom 必须以双 NUL 结尾，否则 Windows 会把相邻内存当第二个路径
    from_buf = str(target) + "\0\0"
    op = _SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = from_buf
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.SHFileOperationW.argtypes = [ctypes.POINTER(_SHFILEOPSTRUCTW)]
        shell32.SHFileOperationW.restype = ctypes.c_int
        rc = int(shell32.SHFileOperationW(ctypes.byref(op)))
    except OSError as exc:  # 极少见：shell32 都加载不了
        logger.warning("调用 SHFileOperationW 失败: %s", exc)
        return False, "系统接口不可用"
    if rc != 0:
        logger.warning("移入回收站失败 rc=%s path=%s", rc, target)
        return False, f"系统返回错误码 {rc}"
    if op.fAnyOperationsAborted:
        return False, "操作被系统中止"
    logger.info("已移入回收站: %s", target)
    return True, ""
