"""桌面挂件带稳定器：只让"连续存在足够久"的挂件带参与布局避让。

背景：SAO Utils 点开分类时的点击特效、各种系统弹出提示，同样是 LAYERED+TOOLWINDOW
的顶层窗口，存在一两秒就消失。看门狗每 1.5s 枚举一次，若一来就避让，图标行 / 圆环
会随着用户的每一次点击跳动一下再跳回去。稳定器记录每条带的连续存在时长：

- 启动时已经在场的挂件立即生效（它们本来就在桌面上，不存在"跳一下"的过程）；
- 之后新出现的带，要连续存在满 ``settle_s`` 秒、且这段时间里几何一动不动，
  才参与避让；
- 已参与的带消失后，自首次检测到它缺席起仍保留 ``settle_s`` 秒（防检测抖动），
  之后才停止避让；
- 没熬过稳定期就消失的瞬时带立即丢弃，存在时长不会跨次累加。

2026-12-22 真机现象：鼠标悬停在任务栏右下角托盘区时，某个会弹出 / 收起的悬浮
卡片（216×374 这类竖长条，弹出后还会慢慢抽一下尺寸）被判成挂件带，图标行整体
左移两格，卡片收起后再排回去。这类"悬停就出现、还在变尺寸"的窗口不该算常驻
挂件，所以稳定期拉长，并要求几何在整段稳定期内保持不变（``BAND_STABLE_PX``）：
尺寸还在动的窗口每动一次就重新计时，永远熬不过稳定期。
"""

from __future__ import annotations

import time
from typing import Callable, Sequence

Rect = tuple[int, int, int, int]

# 新出现的挂件带要连续存在这么久才参与避让（SAO 点击特效约 1.5s，系统通知约 5s，
# 托盘悬停卡片能挂十几秒，所以留足余量：真正常驻的挂件启动时就在场，不用等）
BAND_SETTLE_S = 20.0
# 两次检测的矩形各分量相差不超过这么多像素视为同一个挂件（动画 / 取整抖动）
BAND_MATCH_PX = 24
# 稳定期内几何允许的抖动：超过它就认为这个窗口还在动（动画 / 悬停卡片伸缩），
# 稳定计时重新开始，免得图标被一个正在变形的窗口推来推去
BAND_STABLE_PX = 6


class _Track:
    __slots__ = ("rect", "present_since", "absent_since", "active")

    def __init__(self, rect: Rect, now: float, active: bool) -> None:
        self.rect = rect
        self.present_since = now
        self.absent_since: float | None = None
        self.active = active


def _close(a: Rect, b: Rect, tol: int) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b))


class BandSettler:
    """喂入每次检测到的全部挂件带，返回当前应参与避让的那一部分。"""

    def __init__(self, settle_s: float = BAND_SETTLE_S, match_px: int = BAND_MATCH_PX,
                 clock: Callable[[], float] | None = None,
                 stable_px: int = BAND_STABLE_PX) -> None:
        self.settle_s = max(0.0, float(settle_s))
        self.match_px = max(0, int(match_px))
        self.stable_px = max(0, int(stable_px))
        self._clock = clock if clock is not None else time.monotonic
        self._tracks: list[_Track] = []
        self._primed = False

    def update(self, raw: Sequence[Rect]) -> tuple[Rect, ...]:
        now = self._clock()
        matched: set[int] = set()
        for item in raw:
            band = (int(item[0]), int(item[1]), int(item[2]), int(item[3]))
            index = next((i for i, track in enumerate(self._tracks)
                          if i not in matched and _close(track.rect, band, self.match_px)), None)
            if index is None:
                # 首次检测（启动时已在场的挂件）立即生效；之后新出现的先熬过稳定期
                self._tracks.append(_Track(band, now, active=not self._primed))
                matched.add(len(self._tracks) - 1)
            else:
                matched.add(index)
                track = self._tracks[index]
                if (not track.active and track.absent_since is None
                        and not _close(track.rect, band, self.stable_px)):
                    # 还在稳定期内又动了尺寸 / 位置：这个窗口明显还在变形（悬停卡片
                    # 弹出后被撑大、动画收放），稳定计时从头开始
                    track.present_since = now
                track.rect = band
                track.absent_since = None
        for i, track in enumerate(self._tracks):
            if i not in matched and track.absent_since is None:
                track.absent_since = now

        kept: list[_Track] = []
        active: list[Rect] = []
        for track in self._tracks:
            gone_for = None if track.absent_since is None else now - track.absent_since
            if gone_for is not None and gone_for >= self.settle_s:
                continue  # 消失够久：忘掉
            if gone_for is not None and not track.active:
                continue  # 没熬过稳定期就消失：瞬时带，立即丢弃
            if gone_for is None and not track.active and now - track.present_since >= self.settle_s:
                track.active = True
            kept.append(track)
            if track.active:
                active.append(track.rect)
        self._tracks = kept
        if raw:
            # 只有一次"非空"的首次检测才算引爆：启动时枚举恰好失败 / 为空的话，
            # 真正的常驻挂件会在下一次检测里出现，那一次才是"启动时已在场"。
            self._primed = True
        return tuple(sorted(active))

    def current(self) -> tuple[Rect, ...]:
        """当前应参与避让的带（不喂新数据；检测失败时沿用）。"""
        return tuple(sorted(track.rect for track in self._tracks if track.active))

    def reset(self) -> None:
        self._tracks = []
        self._primed = False
