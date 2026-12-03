# -*- coding: utf-8 -*-
"""
注記（点名・辺長・地番・基準点名）の配置と重なり解消

すべて用紙座標（mm、左下原点、上が正）で扱う。文字の枠は仕様どおり
幅＝Σ（全角は文字高さ、半角はその1/2）、高さ＝文字高さ、字間0 で計算する。

解消の順序（土地家屋調査士の作図の手順に合わせる）
  1. 位置と回転を変える（点名は点の周り、辺長は辺の反対側や辺に沿ってずらす）
  2. 引出線を付けて離す
  3. その文字だけ小さくする（下限 h_min）
それでも残る重なりは「残った重なり」として報告する。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

Pt = Tuple[float, float]
PAD = 0.3          # 文字枠の余白（mm）
MARK_R = 0.9       # 筆界点マーカの占有半径（mm）


def _is_half(ch: str) -> bool:
    o = ord(ch)
    return o < 0x80 or 0xFF61 <= o <= 0xFF9F


def text_width(s: str, h: float) -> float:
    return sum(h / 2 if _is_half(c) else h for c in s)


@dataclass
class Label:
    key: str                 # 例 "pt:K1" "dist:K1|K2" "chiban:①123番1" "nb:124番" "ctrl:T-101"
    kind: str                # pt / dist / chiban / nb / ctrl / kokyu
    text: str
    anchor: Pt               # 注記の対象（点・辺の中点・筆の重心）
    pos: Pt                  # 基点の位置
    h: float                 # 文字高さ（mm）
    rot: float = 0.0
    base: str = "中中"
    leader: bool = False
    edge: Optional[Tuple[Pt, Pt]] = None    # 辺長の対象辺
    out: Pt = (0.0, 0.0)     # 既定の外向き単位ベクトル
    pinned: bool = False     # 手で動かした注記（自動では動かさない）
    region: Optional[List[Pt]] = None   # 地番：引出線なしで置けるのはこの筆の中だけ
    lstyle: str = "直線"     # 引出線の形：直線／下線＋矢印（文字の下線から折れて対象へ。先に矢印）
    xml: dict = field(default_factory=dict)  # XML 出力用（タグ・参照先）

    def corners(self, pad: float = PAD) -> List[Pt]:
        w = text_width(self.text, self.h)
        ax = {"左": 0.0, "中": w / 2, "右": w}[self.base[0]]
        ay = {"下": 0.0, "中": self.h / 2, "上": self.h}[self.base[1]]
        a = math.radians(self.rot)
        ca, sa = math.cos(a), math.sin(a)
        out = []
        for lx, ly in ((-pad, -pad), (w + pad, -pad), (w + pad, self.h + pad), (-pad, self.h + pad)):
            x, y = lx - ax, ly - ay
            out.append((self.pos[0] + x * ca - y * sa, self.pos[1] + x * sa + y * ca))
        return out

    def center(self) -> Pt:
        c = self.corners(0)
        return ((c[0][0] + c[2][0]) / 2, (c[0][1] + c[2][1]) / 2)


# ---------------------------------------------------------------- 幾何（分離軸）
def _axes(poly):
    n = len(poly)
    out = []
    for i in range(n if n > 2 else 1):
        a, b = poly[i], poly[(i + 1) % n]
        ex, ey = b[0] - a[0], b[1] - a[1]
        L = math.hypot(ex, ey)
        if L > 1e-12:
            out.append((-ey / L, ex / L))
    return out


def point_in_poly(pt: Pt, poly: List[Pt]) -> bool:
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def convex_overlap(p: List[Pt], q: List[Pt]) -> bool:
    for ax, ay in _axes(p) + _axes(q):
        pp = [x * ax + y * ay for x, y in p]
        qq = [x * ax + y * ay for x, y in q]
        if max(pp) <= min(qq) or max(qq) <= min(pp):
            return False
    return True


def _square(c: Pt, r: float) -> List[Pt]:
    return [(c[0] - r, c[1] - r), (c[0] + r, c[1] - r), (c[0] + r, c[1] + r), (c[0] - r, c[1] + r)]


@dataclass
class Obstacles:
    segments: List[Tuple[Pt, Pt]] = field(default_factory=list)
    marks: List[Tuple[Pt, float]] = field(default_factory=list)     # 中心と半径
    boxes: List[List[Pt]] = field(default_factory=list)             # 方位図形など
    view: Optional[Tuple[float, float, float, float]] = None


def conflicts(lab: Label, others: List[Label], obs: Obstacles) -> List[str]:
    """lab と重なるものの名前の一覧（対象が図の範囲外にある注記は描かれないので対象外）"""
    box = lab.corners()
    out = []
    if obs.view:
        x0, y0, x1, y1 = obs.view
        if not (x0 <= lab.anchor[0] <= x1 and y0 <= lab.anchor[1] <= y1):
            return []
        if any(not (x0 <= x <= x1 and y0 <= y <= y1) for x, y in box):
            out.append("図の範囲外")
    for o in others:
        if o is not lab and _visible(o, obs) and convex_overlap(box, o.corners()):
            out.append(o.key)
    for a, b in obs.segments:
        if convex_overlap(box, [a, b]):
            out.append("線")
    for c, r in obs.marks:
        if convex_overlap(box, _square(c, r)):
            out.append("点")
    for b in obs.boxes:
        if convex_overlap(box, b):
            out.append("方位")
    if lab.leader:
        path = leader_path(lab)
        for seg in (zip(path, path[1:]) if path else []):
            seg = tuple(seg)
            for o in others:
                if o is not lab and _visible(o, obs) and convex_overlap(o.corners(0), list(seg)):
                    out.append(o.key)
            if lab.kind != "chiban":      # 地番の引出線は自分の筆から出るために筆界線を横切ってよい
                for a, b in obs.segments:
                    if _cross(seg, (a, b)):
                        out.append("線")
    return out


def _cross(s1, s2) -> bool:
    """線分どうしが端点以外で交わるか"""
    (p1, p2), (p3, p4) = s1, s2

    def cr(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    d1, d2, d3, d4 = cr(p3, p4, p1), cr(p3, p4, p2), cr(p1, p2, p3), cr(p1, p2, p4)
    return (d1 > 0) != (d2 > 0) and (d3 > 0) != (d4 > 0) and abs(d1 * d2) > 1e-12 and abs(d3 * d4) > 1e-12


def _visible(lab: Label, obs: Obstacles) -> bool:
    if not obs.view:
        return True
    x0, y0, x1, y1 = obs.view
    return x0 <= lab.anchor[0] <= x1 and y0 <= lab.anchor[1] <= y1


def leader_path(lab: Label) -> Optional[List[Pt]]:
    """引出線の頂点の列（文字の側 → 対象の側）。直線なら2点、下線＋矢印なら
    下線の遠い端 → 下線の近い端（折れ点） → 対象（辺長は筆界線上、点名は記号のすぐ外）の3点"""
    if not lab.leader:
        return None
    if lab.lstyle != "下線＋矢印":
        seg = leader_segment(lab)
        return list(seg) if seg else None
    c = lab.corners(0)                     # 左下・右下・右上・左上（文字の向きで）
    a = math.radians(lab.rot)
    ux, uy = math.cos(a), math.sin(a)     # 文字の流れる向き
    bx, by = math.sin(a), -math.cos(a)    # 文字の下向き
    gap, ext = 0.5, 0.3
    ul = (c[0][0] + bx * gap - ux * ext, c[0][1] + by * gap - uy * ext)
    ur = (c[1][0] + bx * gap + ux * ext, c[1][1] + by * gap + uy * ext)
    ax, ay = lab.anchor
    near, far = (ul, ur) if math.dist(ul, (ax, ay)) <= math.dist(ur, (ax, ay)) else (ur, ul)
    if lab.kind == "dist" and lab.edge:
        (xa, ya), (xb, yb) = lab.edge
        ex, ey = xb - xa, yb - ya
        L2 = ex * ex + ey * ey or 1.0
        t = min(0.8, max(0.2, ((near[0] - xa) * ex + (near[1] - ya) * ey) / L2))
        tip = (xa + ex * t, ya + ey * t)                     # 筆界線の上（中ほど）を指す
    elif lab.kind in ("pt", "ctrl", "kokyu"):
        dx, dy = near[0] - ax, near[1] - ay
        L = math.hypot(dx, dy) or 1.0
        tip = (ax + dx / L * (MARK_R + 0.3), ay + dy / L * (MARK_R + 0.3))   # 記号のすぐ外
    else:
        tip = (ax, ay)                                      # 地番：筆の中
    if math.dist(near, tip) < 1.0:
        return None
    return [far, near, tip]


def leader_segment(lab: Label) -> Optional[Tuple[Pt, Pt]]:
    """引出線：対象（点ならマーカの外）から文字枠の手前まで"""
    if not lab.leader:
        return None
    cx, cy = lab.center()
    ax, ay = lab.anchor
    dx, dy = cx - ax, cy - ay
    L = math.hypot(dx, dy)
    if L < 1e-6:
        return None
    ux, uy = dx / L, dy / L
    start = (ax + ux * (MARK_R + 0.2), ay + uy * (MARK_R + 0.2)) if lab.kind == "pt" else (ax, ay)
    # 文字枠（回転矩形）への入口までの距離
    w = text_width(lab.text, lab.h) / 2 + 0.4
    hh = lab.h / 2 + 0.4
    a = math.radians(lab.rot)
    lx = ux * math.cos(a) + uy * math.sin(a)
    ly = -ux * math.sin(a) + uy * math.cos(a)
    t_exit = min(w / abs(lx) if abs(lx) > 1e-9 else 1e9, hh / abs(ly) if abs(ly) > 1e-9 else 1e9)
    end_d = L - t_exit
    if end_d <= MARK_R + 0.5:
        return None
    return start, (ax + ux * end_d, ay + uy * end_d)


# ---------------------------------------------------------------- 候補位置
def _dirs(n=16, start=0.0):
    return [(math.cos(start + 2 * math.pi * i / n), math.sin(start + 2 * math.pi * i / n)) for i in range(n)]


def _order_dirs(default: Pt, n=16):
    """既定方向に近い順の方向"""
    a0 = math.atan2(default[1], default[0])
    ds = []
    for i in range(n):
        k = (i + 1) // 2 * (1 if i % 2 else -1)
        a = a0 + 2 * math.pi * k / n
        ds.append((math.cos(a), math.sin(a)))
    return ds


def dir_base(d: Pt) -> str:
    """方向 d に文字を置くときの基点（点の側にくる文字枠の位置）"""
    hx = "左" if d[0] > 0.38 else ("右" if d[0] < -0.38 else "中")
    vy = "下" if d[1] > 0.38 else ("上" if d[1] < -0.38 else "中")
    return hx + vy


def candidates(lab: Label, h_min: float):
    """(pos, h, rot, base, leader) を優先順に返す"""
    ax, ay = lab.anchor
    h0 = lab.h
    floor = max(h_min, 2.5) if lab.kind in ("chiban", "nb") else h_min
    sizes = [h0] + [s for s in (round(h0 * 0.85, 2), floor) if s < h0]
    if lab.kind == "dist" and lab.edge:
        (xa, ya), (xb, yb) = lab.edge
        L = math.hypot(xb - xa, yb - ya) or 1.0
        tx, ty = (xb - xa) / L, (yb - ya) / L
        nx, ny = lab.out
        stage1, stage2, stage3 = [], [], []
        for side in (1, -1):
            for off in (1.8, 2.8):
                for t in (0, 0.25, -0.25, 0.4, -0.4):
                    p = (ax + tx * t * L + nx * side * off, ay + ty * t * L + ny * side * off)
                    stage1.append((p, h0, lab.rot, "中中", False))
        for side in (1, -1):
            for off in (5.0, 7.0, 9.0):
                for t in (0, 0.3, -0.3):
                    p = (ax + tx * t * L + nx * side * off, ay + ty * t * L + ny * side * off)
                    stage2.append((p, h0, lab.rot, "中中", True))
        for h in sizes[1:]:
            for side in (1, -1):
                for off in (1.6, 2.4):
                    for t in (0, 0.25, -0.25, 0.4, -0.4):
                        p = (ax + tx * t * L + nx * side * off, ay + ty * t * L + ny * side * off)
                        stage3.append((p, h, lab.rot, "中中", False))
        return stage1 + stage2 + stage3
    # 点・地番・基準点：対象の周り
    if lab.kind in ("chiban",):
        radii1 = [0.0, 3.0, 5.0, 7.0]
    elif lab.kind in ("nb",):
        radii1 = [0.0, 3.0, 5.0]
    else:
        radii1 = [3.2, 4.2, 5.5]
    d0 = lab.out if lab.out != (0.0, 0.0) else (1.0, 0.0)
    dirs = _order_dirs(d0)
    stage1 = []
    base_pos = lab.pos if lab.kind in ("chiban", "nb") else lab.anchor
    if lab.kind in ("pt", "ctrl", "kokyu"):
        # 方向に合わせた基点：右なら文字の左端を、上なら下端を点の側に置く（地図の注記の定石）
        radii1 = [1.6, 2.4, 3.4]
    for r in radii1:
        for d in (dirs if r > 0 else [(0.0, 0.0)]):
            b = dir_base(d) if lab.kind in ("pt", "ctrl", "kokyu") else "中中"
            stage1.append(((base_pos[0] + d[0] * r, base_pos[1] + d[1] * r), h0, 0.0, b, False))
    stage2 = []
    if lab.kind in ("pt", "ctrl", "kokyu"):
        for r in (7.0, 9.0, 11.0):
            for d in dirs:
                stage2.append(((ax + d[0] * r, ay + d[1] * r), h0, 0.0, "中中", True))
    elif lab.kind == "chiban":   # 細い筆の地番は、縮めずに引出線で外へ出す
        for r in (9.0, 12.0, 15.0, 18.0):
            for d in dirs:
                stage2.append(((ax + d[0] * r, ay + d[1] * r), h0, 0.0, "中中", True))
    stage3 = []
    for h in sizes[1:]:
        for r in radii1:
            for d in (dirs if r > 0 else [(0.0, 0.0)]):
                b = dir_base(d) if lab.kind in ("pt", "ctrl", "kokyu") else "中中"
                stage3.append(((base_pos[0] + d[0] * r, base_pos[1] + d[1] * r), h, 0.0, b, False))
    return stage1 + stage2 + stage3


PRIORITY = {"pt": 0, "dist": 1, "ctrl": 2, "kokyu": 2, "chiban": 3, "nb": 4}


def leader_candidates(lab: Label):
    """引出線を付けて置く候補：辺長は辺に直角の外側（反対側も）、そのほかは対象の周り"""
    ax, ay = lab.anchor
    out = []
    if lab.kind == "dist" and lab.edge:
        (xa, ya), (xb, yb) = lab.edge
        L = math.hypot(xb - xa, yb - ya) or 1.0
        tx, ty = (xb - xa) / L, (yb - ya) / L
        nx, ny = lab.out
        for off in (5.0, 6.5, 8.0, 10.0, 12.0):
            for side in (1, -1):
                for t in (0.0, 1.5, -1.5, 3.0, -3.0):      # 辺に沿ったずらし（mm）
                    out.append(((ax + tx * t + nx * side * off, ay + ty * t + ny * side * off), lab.rot))
        return out
    d0 = lab.out if lab.out != (0.0, 0.0) else (1.0, 0.0)
    r0 = 9.0 if lab.kind in ("chiban", "nb") else 6.0
    for r in (r0, r0 + 2, r0 + 4, r0 + 7):
        for d in _order_dirs(d0):
            out.append(((ax + d[0] * r, ay + d[1] * r), 0.0 if lab.kind != "dist" else lab.rot))
    return out


def place_one(lab: Label, labels: List[Label], obs: Obstacles, h_min: float = 1.6, leader: bool = True):
    """1つの注記を、ほかの注記や線に重ならない所へ置き直す。leader=True なら引出線付きで外へ出す"""
    if leader:
        best = None
        for pos, rot in leader_candidates(lab):
            lab.pos, lab.rot, lab.base, lab.leader = pos, rot, "中中", True
            if leader_path(lab) is None:
                continue
            score = len(conflicts(lab, labels, obs))
            if best is None or score < best[0]:
                best = (score, pos, rot)
            if score == 0:
                break
        if best:
            lab.pos, lab.rot, lab.base, lab.leader = best[1], best[2], "中中", True
        return lab
    lab.leader = False
    best = None
    for pos, h, rot, base, ld in candidates(lab, h_min):
        if ld or h != lab.h:
            continue
        lab.pos, lab.rot, lab.base = pos, rot, base
        if lab.region and not all(point_in_poly(p, lab.region) for p in lab.corners(0)):
            continue
        score = len(conflicts(lab, labels, obs))
        if best is None or score < best[0]:
            best = (score, pos, rot, base)
        if score == 0:
            break
    if best:
        lab.pos, lab.rot, lab.base = best[1], best[2], best[3]
    return lab


def resolve(labels: List[Label], obs: Obstacles, h_min: float = 1.6,
            only_conflicting: bool = True, allow_pinned: bool = False) -> Dict[str, Label]:
    """重なっている注記を動かす。動かした注記の辞書を返す（labels は書き換わる）。
    allow_pinned=False のとき、手で動かした注記（pinned）は動かさない。"""
    moved: Dict[str, Label] = {}
    for _ in range(2):          # 2巡して、後から置いた注記との重なりも解く
        for lab in sorted(labels, key=lambda l: PRIORITY.get(l.kind, 9)):
            if lab.pinned and not allow_pinned:
                continue
            cur = conflicts(lab, labels, obs)
            if only_conflicting and not cur:
                continue
            best = None
            saved = (lab.pos, lab.h, lab.rot, lab.base, lab.leader)
            for pos, h, rot, base, leader in candidates(lab, h_min):
                lab.pos, lab.h, lab.rot, lab.base, lab.leader = pos, h, rot, base, leader
                if lab.region and not leader and not all(point_in_poly(p, lab.region) for p in lab.corners(0)):
                    continue    # 筆の外に出る地番は引出線付きの候補だけ
                c = conflicts(lab, labels, obs)
                score = len(c)
                if best is None or score < best[0]:
                    best = (score, (pos, h, rot, base, leader))
                if score == 0:
                    break
            if best and best[0] < len(cur):
                lab.pos, lab.h, lab.rot, lab.base, lab.leader = best[1]
                moved[lab.key] = lab
            else:
                lab.pos, lab.h, lab.rot, lab.base, lab.leader = saved
    return moved


def overlap_report(labels: List[Label], obs: Obstacles, limit: int = 12) -> List[str]:
    names = {"pt": "点名", "dist": "辺長", "chiban": "地番", "nb": "隣接地番", "ctrl": "基準点名", "kokyu": "恒久的地物名"}
    seen, out = set(), []
    for lab in labels:
        for c in conflicts(lab, labels, obs):
            if c == "図の範囲外":
                k = (lab.key, c)
                desc = f"{names.get(lab.kind, '')}「{lab.text}」が図の範囲外にはみ出しています"
            elif c in ("線", "点", "方位"):
                k = (lab.key, c)
                what = {"線": "筆界線", "点": "筆界点", "方位": "方位"}[c]
                desc = f"{names.get(lab.kind, '')}「{lab.text}」が{what}に重なっています"
            else:
                k = tuple(sorted((lab.key, c)))
                other = next((o for o in labels if o.key == c), None)
                desc = (f"{names.get(lab.kind, '')}「{lab.text}」と"
                        f"{names.get(other.kind, '') if other else ''}「{other.text if other else c}」が重なっています")
            if k in seen:
                continue
            seen.add(k)
            out.append(desc)
    return out[:limit] + ([f"ほか {len(out) - limit} 件"] if len(out) > limit else [])
