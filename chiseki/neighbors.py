# -*- coding: utf-8 -*-
"""
隣接地番とヒゲ線の自動取得

入力（複数可。隣接地が別の地図・別の図面にあってもよい）
  ・登記所備付地図：地図XML（法務省 地図XML）、SIMA（画地付き）、PDF
  ・実測図（境界確定図など）：PDF、DXF

位置合わせ（各ファイルごと）
  ・地図XML／SIMA：当該筆と同じ地番（または分筆前の親地番）の筆を探し、その頂点と現地の筆界点を
    最近傍で対応させて回転＋平行移動を最小二乗で求める（任意座標の地図でも可）。見つからないときは、
    座標系が同じ公共座標なら平行移動だけで合わせる。
  ・PDF／DXF：図面の中の点名（K1 など現地の筆界点名）を探し、相似変換（縮尺・回転・平行移動）を求める。
    点名が2つ未満なら、図面の縮尺表記（1/500 など）と当該筆の地番文字の位置から初期位置を作り、
    線の端点と筆界点の対応で合わせ込む。

取得するもの
  ・隣接地番と、その文字位置（地図なら隣接筆の中、図面なら図面の地番文字の位置）
  ・ヒゲ線の向き：当該筆の筆界点から、隣接筆界が当該筆の外へ分かれていく方向
  ・当該筆と共有する筆界線
結果は Parcel（区分「隣接」、開放画地）と方向点として返し、ヒゲ線の長さは用紙上 mm で決まる。
"""
from __future__ import annotations

import math
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

Pt = Tuple[float, float]          # (X 北, Y 東)


# ---------------------------------------------------------------- 地番の表記
def norm_chiban(s: str) -> str:
    """'123番4' '123-4' '１２３－４' '123番地4' → '123-4'、'123番' → '123'"""
    t = (s or "").strip()
    t = t.translate(str.maketrans("０１２３４５６７８９－ー‐−の", "0123456789-----"))
    t = re.sub(r"\s", "", t)
    t = t.replace("番地", "-").replace("番", "-")
    t = re.sub(r"-+", "-", t).strip("-")
    return t


def display_chiban(s: str) -> str:
    """地図・図面から取った地番は、測量図の慣例どおりハイフン表記で持つ（'1904番5' → '1904-5'）"""
    n = norm_chiban(s)
    return n if re.fullmatch(r"\d+(-\d+)?", n) else s.strip()


CHIBAN_RE = re.compile(r"^[0-9０-９]{1,5}(?:番地?|[-－ー‐−の])?(?:[0-9０-９]{1,4})?番?$")


def looks_like_chiban(s: str) -> bool:
    t = s.strip()
    return bool(t) and "." not in t and bool(CHIBAN_RE.match(t))


# 地番の無い隣接地（道路・水路など）の書き方
ROAD_RE = re.compile(r"^((市|町|村|県|都|府|国|私|里|農|赤|青)?道(路)?|公衆用道路|(市|町|村|県|都|府|国)道.{1,10}線|"
                     r".{1,8}(道路|水路|用水|河川|里道|赤道|青道|畦畔|堤塘|鉄道)|"
                     r"水路|用水路|河川|里道|赤道|青道|畦畔|堤|堤塘|鉄道|ため池|溜池|池|墓地)$")


def _is_mask(d) -> bool:
    """PDF の描画パスが、輪郭線の無い白い塗り（CAD が文字の背景に敷くマスク）か"""
    if d.get("type") != "f":
        return False
    fill = d.get("fill")
    return fill is None or all(c > 0.95 for c in fill)


def looks_like_neighbor_label(s: str) -> bool:
    """隣接地番として扱う文字：地番、または道・水路など地番の無い土地の名前"""
    t = s.strip()
    return looks_like_chiban(t) or (0 < len(t) <= 12 and bool(ROAD_RE.match(t)))


# ---------------------------------------------------------------- 幾何
def seg_dist(p: Pt, a: Pt, b: Pt) -> float:
    ax, ay = b[0] - a[0], b[1] - a[1]
    L2 = ax * ax + ay * ay
    if L2 == 0:
        return math.dist(p, a)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * ax + (p[1] - a[1]) * ay) / L2))
    return math.dist(p, (a[0] + ax * t, a[1] + ay * t))


def ring_dist(p: Pt, ring: List[Pt]) -> float:
    return min(seg_dist(p, ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring)))


def in_poly(p: Pt, ring: List[Pt]) -> bool:
    x, y = p
    inside = False
    for i in range(len(ring)):
        (x1, y1), (x2, y2) = ring[i], ring[(i + 1) % len(ring)]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def centroid(ring: List[Pt]) -> Pt:
    a = cx = cy = 0.0
    for i in range(len(ring)):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % len(ring)]
        c = x0 * y1 - x1 * y0
        a += c
        cx += (x0 + x1) * c
        cy += (y0 + y1) * c
    if abs(a) < 1e-12:
        return (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
    return (cx / (3 * a), cy / (3 * a))


def unit(dx, dy):
    L = math.hypot(dx, dy)
    return (dx / L, dy / L) if L > 1e-12 else (0.0, 0.0)


def ang_between(d1: Pt, d2: Pt) -> float:
    c = max(-1.0, min(1.0, d1[0] * d2[0] + d1[1] * d2[1]))
    return math.degrees(math.acos(c))


@dataclass
class Similarity:
    """p' = s·R(θ)·p + t（相似変換）。scale=1 なら回転＋平行移動"""
    s: float = 1.0
    th: float = 0.0
    tx: float = 0.0
    ty: float = 0.0

    def __call__(self, p: Pt) -> Pt:
        c, sn = math.cos(self.th), math.sin(self.th)
        return (self.s * (c * p[0] - sn * p[1]) + self.tx, self.s * (sn * p[0] + c * p[1]) + self.ty)

    def inv(self, p: Pt) -> Pt:
        c, sn = math.cos(-self.th), math.sin(-self.th)
        x, y = (p[0] - self.tx) / self.s, (p[1] - self.ty) / self.s
        return (c * x - sn * y, sn * x + c * y)


def fit_similarity(src: List[Pt], dst: List[Pt], allow_scale=True, allow_rot=True) -> Similarity:
    n = len(src)
    if n == 0:
        return Similarity()
    sx = sum(p[0] for p in src) / n
    sy = sum(p[1] for p in src) / n
    dx = sum(p[0] for p in dst) / n
    dy = sum(p[1] for p in dst) / n
    if n == 1 or not allow_rot:
        return Similarity(1.0, 0.0, dx - sx, dy - sy)
    a = b = ss = 0.0
    for (px, py), (qx, qy) in zip(src, dst):
        px, py, qx, qy = px - sx, py - sy, qx - dx, qy - dy
        a += px * qx + py * qy
        b += px * qy - py * qx
        ss += px * px + py * py
    th = math.atan2(b, a)
    s = math.hypot(a, b) / ss if (allow_scale and ss > 0) else 1.0
    c, sn = math.cos(th), math.sin(th)
    return Similarity(s, th, dx - s * (c * sx - sn * sy), dy - s * (sn * sx + c * sy))


def icp(src_pts: List[Pt], dst_pts: List[Pt], init: Similarity, radii=(8.0, 4.0, 2.0, 1.0, 0.6),
        allow_scale=False, allow_rot=True, min_pairs=2):
    """src（地図・図面）→ dst（現地の筆界点）。戻り値 (変換, 対応数, 残差RMS)"""
    T = init
    pairs = []
    for r in radii:
        for _ in range(6):
            tp = [T(p) for p in src_pts]
            pairs = []
            for q in dst_pts:
                best = min(range(len(tp)), key=lambda i: math.dist(tp[i], q)) if tp else None
                if best is not None and math.dist(tp[best], q) <= r:
                    pairs.append((src_pts[best], q))
            if len(pairs) < min_pairs:
                break
            if allow_rot:
                T = fit_similarity([p for p, _ in pairs], [q for _, q in pairs], allow_scale, allow_rot)
            else:   # 平行移動だけを、いまの変換（回転・縮尺）の上で補正する
                ddx = sum(q[0] - T(p)[0] for p, q in pairs) / len(pairs)
                ddy = sum(q[1] - T(p)[1] for p, q in pairs) / len(pairs)
                T = Similarity(T.s, T.th, T.tx + ddx, T.ty + ddy)
    if not pairs:
        return T, 0, float("inf")
    rms = math.sqrt(sum(math.dist(T(p), q) ** 2 for p, q in pairs) / len(pairs))
    return T, len(pairs), rms


# ---------------------------------------------------------------- 読込：登記所備付地図
@dataclass
class MapParcel:
    chiban: str               # 正規化した地番（'123-4'）
    label: str                # 表示（'123番4'）
    ring: List[Pt]            # 元の座標
    oaza: str = ""


@dataclass
class Source:
    path: str
    kind: str                 # "map"（筆の形がある）／"drawing"（文字と線）
    crs: str = ""             # 地図の座標系
    parcels: List[MapParcel] = field(default_factory=list)
    texts: List[Tuple[str, float, float, float]] = field(default_factory=list)   # (文字, u, v, 高さ)
    segments: List[Tuple[Pt, Pt]] = field(default_factory=list)                  # 図面座標 (u, v)
    scale_hint: int = 0       # 図面の縮尺分母（読めた場合）
    scale_hints: List[int] = field(default_factory=list)
    edge_rays: list = field(default_factory=list)          # 辺の途中から出る線（隣接地どうしの境）   # 図面にある縮尺表記すべて（拡大図・位置図の縮尺も含む）
    unit_mm: float = 1.0      # 図面の1単位が何mmか（PDFは 25.4/72）
    T: Optional[Similarity] = None
    note: str = ""            # 位置合わせの結果
    ok: bool = False
    tmaps: List[MapParcel] = field(default_factory=list)   # 地図上の当該筆（分筆なら親筆）
    rays: list = field(default_factory=list)                # 図面から取ったヒゲ線の向き（Hige）
    low_accuracy: bool = False


def _local(tag):
    return tag.split("}")[-1]


def load_map_xml(path: str) -> Source:
    """法務省 地図XML。名前空間に依存せず、要素のローカル名で読む。"""
    root = ET.parse(path).getroot()
    src = Source(path, "map")
    for e in root.iter():
        if _local(e.tag) == "座標系" and e.text:
            src.crs = e.text.strip()
            break
    pts: Dict[str, Pt] = {}
    for g in root.iter():
        if _local(g.tag) == "GM_Point" and "id" in g.attrib:
            xs = [c for c in g.iter() if _local(c.tag) == "X"]
            ys = [c for c in g.iter() if _local(c.tag) == "Y"]
            if xs and ys:
                pts[g.attrib["id"]] = (float(xs[0].text), float(ys[0].text))
    curves: Dict[str, List[Pt]] = {}
    orient_ref: Dict[str, Tuple[str, str]] = {}
    for c in root.iter():
        t = _local(c.tag)
        if t == "GM_Curve" and "id" in c.attrib:
            seq = []
            for col in c.iter():
                lt = _local(col.tag)
                if lt == "GM_PointRef.point" and col.attrib.get("idref") in pts:
                    seq.append(pts[col.attrib["idref"]])
                elif lt == "GM_Position.direct":
                    xs = [z for z in col.iter() if _local(z.tag) == "X"]
                    ys = [z for z in col.iter() if _local(z.tag) == "Y"]
                    if xs and ys:
                        seq.append((float(xs[0].text), float(ys[0].text)))
            curves[c.attrib["id"]] = seq
        elif t == "GM_OrientableCurve" and "id" in c.attrib:
            sign = prim = None
            for z in c:
                if _local(z.tag) == "GM_OrientablePrimitive.orientation":
                    sign = (z.text or "+").strip()
                elif _local(z.tag) == "GM_OrientablePrimitive.primitive":
                    prim = z.attrib.get("idref")
            orient_ref[c.attrib["id"]] = (prim, sign)
    for oid, (prim, sign) in orient_ref.items():
        if prim in curves:
            curves[oid] = list(reversed(curves[prim])) if sign == "-" else curves[prim]
    surfaces: Dict[str, List[Pt]] = {}
    for s in root.iter():
        if _local(s.tag) == "GM_Surface" and "id" in s.attrib:
            ext = next((z for z in s.iter() if _local(z.tag) == "GM_SurfaceBoundary.exterior"), None)
            if ext is None:
                continue
            gens = [z.attrib.get("idref") for z in ext.iter() if _local(z.tag) == "GM_CompositeCurve.generator"]
            surfaces[s.attrib["id"]] = _chain([curves[g] for g in gens if g in curves])
    for f in root.iter():
        if _local(f.tag) != "筆":
            continue
        ch = shape = None
        oaza = ""
        for z in f:
            lt = _local(z.tag)
            if lt == "地番":
                ch = (z.text or "").strip()
            elif lt == "形状":
                shape = z.attrib.get("idref")
            elif lt == "大字名":
                oaza = (z.text or "").strip()
        if ch and shape in surfaces and len(surfaces[shape]) >= 3:
            src.parcels.append(MapParcel(norm_chiban(ch), display_chiban(ch), surfaces[shape], oaza))
    src.note = f"筆 {len(src.parcels)}（{src.crs or '座標系不明'}）"
    return src


def _chain(pieces: List[List[Pt]]) -> List[Pt]:
    """向きが揃っていない曲線も、端点をつないで1つの環にする"""
    pieces = [p for p in pieces if len(p) >= 2]
    if not pieces:
        return []
    ring = list(pieces[0])
    rest = pieces[1:]
    while rest:
        end = ring[-1]
        k = min(range(len(rest)), key=lambda i: min(math.dist(end, rest[i][0]), math.dist(end, rest[i][-1])))
        p = rest.pop(k)
        if math.dist(end, p[-1]) < math.dist(end, p[0]):
            p = list(reversed(p))
        ring.extend(p[1:])
    if len(ring) > 1 and math.dist(ring[0], ring[-1]) < 1e-6:
        ring.pop()
    return ring


def load_map_sima(path: str) -> Source:
    from .core import parse_sima   # 遅延 import（循環を避ける）
    pts, pcs = parse_sima(path)
    src = Source(path, "map")
    for label, names, closed in pcs:
        if closed and len(names) >= 3 and all(n in pts for n in names):
            ring = [(float(pts[n][0]), float(pts[n][1])) for n in names]
            src.parcels.append(MapParcel(norm_chiban(label), display_chiban(label), ring))
    src.note = f"画地 {len(src.parcels)}（SIMA）"
    return src


# ---------------------------------------------------------------- 読込：図面（PDF／DXF）
SCALE_RE = re.compile(r"(?:1|１)\s*[/／:：]\s*([0-9０-９]{2,5})")


def load_pdf(path: str) -> Source:
    import pymupdf
    doc = pymupdf.open(path)
    src = Source(path, "drawing", unit_mm=25.4 / 72)
    # 表のセル（求積表・座標表・凡例・記入欄）の中の文字は隣接地番ではないので除く
    try:
        from . import pdfimport
        cells_by_page = {k: [(l / pdfimport.PT, t / pdfimport.PT, r / pdfimport.PT, b / pdfimport.PT) for l, t, r, b in v]
                         for k, v in pdfimport.table_boxes(pdfimport.read_pages(path)).items()}
    except Exception:           # 表の解析に失敗しても文字はすべて使う
        cells_by_page = {}
    dash = str.maketrans({ch: "-" for ch in "\u00ad\u2010\u2011\u2012\u2013\u2014\u2212\uff0d\ufe63"})
    for page in doc:   # 複数ページは縦に並べて1つの図面として扱う（ページ間の位置合わせは点名で）
        off = -page.number * 100000.0
        cells = cells_by_page.get(page.number, [])
        for x0, y0, x1, y1, w, *_ in page.get_text("words"):
            w = w.translate(dash)       # フォントによって「-」がソフトハイフン等で出てくる
            cx_, cy_ = (x0 + x1) / 2, (y0 + y1) / 2
            in_cell = any(l <= cx_ <= r and t <= cy_ <= b for l, t, r, b in cells)
            if in_cell and looks_like_neighbor_label(w):
                continue
            src.texts.append((w, cx_, off - cy_, abs(y1 - y0)))
        for d in page.get_drawings():
            if _is_mask(d):            # 文字の下に敷いた白い塗り（文字の背景マスク）は線ではない
                continue
            for it in d.get("items", []):
                if it[0] == "l":
                    a, b = it[1], it[2]
                    src.segments.append(((a.x, off - a.y), (b.x, off - b.y)))
                elif it[0] == "qu":      # 四辺形（PyMuPDF は閉じた4辺をまとめて返す）
                    q_ = it[1]
                    c = [q_.ul, q_.ur, q_.lr, q_.ll]
                    for i in range(4):
                        a, b = c[i], c[(i + 1) % 4]
                        src.segments.append(((a.x, off - a.y), (b.x, off - b.y)))
                elif it[0] == "c":       # 曲線は端点を結ぶ線として扱う
                    a, b = it[1], it[-1]
                    src.segments.append(((a.x, off - a.y), (b.x, off - b.y)))
                elif it[0] == "re":
                    r = it[1]
                    c = [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]
                    for i in range(4):
                        src.segments.append(((c[i][0], off - c[i][1]), (c[(i + 1) % 4][0], off - c[(i + 1) % 4][1])))
        for m in SCALE_RE.finditer(page.get_text()):
            k = int(m.group(1).translate(str.maketrans("０１２３４５６７８９", "0123456789")))
            if k not in src.scale_hints:
                src.scale_hints.append(k)
            if not src.scale_hint:
                src.scale_hint = k
    _merge_split_words(src)
    n_img = sum(len(p.get_images()) for p in doc)
    if len(src.texts) <= 3 and not src.segments:
        src.note = ("画像のPDFのため、文字も線も読めません"
                    + ("（登記情報提供サービスの地図・公図のPDFは画像です）" if n_img else "")
                    + "。登記所備付地図は G空間情報センターで公開されている地図XMLを使ってください")
        src.texts = []
    elif not src.texts:
        src.note = "文字が読み取れません（画像のPDFの可能性）"
    else:
        src.note = f"文字 {len(src.texts)}・線 {len(src.segments)}" + (f"・縮尺1/{src.scale_hint}" if src.scale_hint else "")
    return src


def _merge_split_words(src: Source):
    """PDF で '123' '-' '4' のように分かれた地番をつなぐ（同じ行で隣り合うもの）"""
    ts = sorted(src.texts, key=lambda t: (-round(t[2], 0), t[1]))
    out, i = [], 0
    while i < len(ts):
        s, u, v, h = ts[i]
        j = i + 1
        while j < len(ts):
            s2, u2, v2, _ = ts[j]
            if abs(v2 - v) > h * 0.4 or not (0 <= u2 - u <= h * (len(s) + len(s2) + 1)):
                break
            sep = "-－ー‐−の番"
            # 区切り記号をはさむときだけつなぐ（'123' '-' '4'、'123-' '4'、'123番' '4'）。完結した地番どうしはつながない
            if not (s[-1] in sep or s2[0] in sep):
                break
            if not looks_like_chiban(s + s2) and not re.fullmatch(r"[0-9０-９]+[-－ー‐−の]", s + s2):
                break
            s, u = s + s2, (u + u2) / 2
            j += 1
        out.append((s, u, v, h))
        i = j
    src.texts = out


def load_dxf(path: str) -> Source:
    import ezdxf
    doc = ezdxf.readfile(path)
    src = Source(path, "drawing")
    msp = doc.modelspace()

    def add_text(s, p, h):
        s = (s or "").strip()
        if s:
            src.texts.append((s, p[0], p[1], h or 1.0))
    for e in msp:
        t = e.dxftype()
        try:
            if t == "TEXT":
                add_text(e.dxf.text, e.dxf.insert, e.dxf.height)
            elif t == "MTEXT":
                add_text(e.plain_text(), e.dxf.insert, e.dxf.char_height)
            elif t == "INSERT":
                for a in e.attribs:
                    add_text(a.dxf.text, a.dxf.insert, a.dxf.height)
            elif t == "LINE":
                src.segments.append(((e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)))
            elif t in ("LWPOLYLINE", "POLYLINE"):
                pts = [(p[0], p[1]) for p in (e.get_points("xy") if t == "LWPOLYLINE" else
                                             [v.dxf.location for v in e.vertices])]
                closed = e.closed if t == "LWPOLYLINE" else e.is_closed
                if closed and pts:
                    pts.append(pts[0])
                src.segments += list(zip(pts, pts[1:]))
        except Exception:
            continue
    allt = " ".join(t[0] for t in src.texts)
    m = SCALE_RE.search(allt)
    if m:
        src.scale_hint = int(m.group(1).translate(str.maketrans("０１２３４５６７８９", "0123456789")))
    src.note = f"文字 {len(src.texts)}・線 {len(src.segments)}"
    return src


def load_any(path: str, role: str) -> Source:
    """role: "map"（登記所備付地図）／"drawing"（実測図）"""
    try:
        return _load_any(path, role)
    except ImportError as e:
        lib = {"ezdxf": "ezdxf（DXFの読込）", "pymupdf": "PyMuPDF（PDFの読込）", "fitz": "PyMuPDF（PDFの読込）"}
        name = getattr(e, "name", "") or ""
        raise ValueError(f"{lib.get(name, name)} が入っていません。コマンドプロンプトで "
                         f"「pip install -r requirements.txt」を実行してください") from e


def _load_any(path: str, role: str) -> Source:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".xml":
        return load_map_xml(path)
    if ext in (".sim", ".sima"):
        return load_map_sima(path)
    if ext == ".pdf":
        s = load_pdf(path)
        s.kind = "drawing"
        return s
    if ext == ".dxf":
        return load_dxf(path)
    raise ValueError(f"対応していない形式です：{ext}")


# ---------------------------------------------------------------- 位置合わせ
@dataclass
class Target:
    rings: List[List[Pt]]                 # 当該筆（現地座標）
    ring_names: List[List[str]]
    chibans: List[str]                    # 正規化した地番
    points: Dict[str, Pt]                 # 当該筆の筆界点
    crs: str


def align(src: Source, tg: Target):
    pts = list(tg.points.values())
    if src.kind == "map":
        cand = [p for p in src.parcels if p.chiban in tg.chibans]
        if not cand:   # 分筆前の親地番（123-1 の分筆なら 123-1 は地図にある。新地番は無い）
            bases = {c.split("-")[0] for c in tg.chibans}
            cand = [p for p in src.parcels if p.chiban.split("-")[0] in bases]
        same_public = bool(src.crs) and src.crs == tg.crs and src.crs != "任意座標系"
        if cand:
            c_dst = centroid([q for r in tg.rings for q in r])
            mp = min(cand, key=lambda p: math.dist(centroid(p.ring), c_dst) if same_public else 0)
            src.tmaps = [p for p in cand if p.chiban == mp.chiban] or [mp]
            c_src = centroid(mp.ring)
            init = Similarity(1, 0, c_dst[0] - c_src[0], c_dst[1] - c_src[1])
            if same_public and math.dist(c_src, c_dst) < 30:
                init = Similarity()
            verts = [v for p in src.tmaps for v in p.ring]
            # 当該筆の頂点どうしで合わせる（周りの筆の頂点に引っ張られないように）
            T, n, rms = icp(verts, pts, init, radii=(15, 8, 4, 2.5, 1.5, 1.0),
                            allow_rot=not same_public, allow_scale=not same_public)
            if n >= 2 and rms < 1.5:
                src.T, src.ok = T, True
                src.note += f"／当該筆「{mp.label}」で位置合わせ：対応 {n} 点、残差 {rms:.2f}m"
                return
            if n >= 2 and rms < 6.0 and not same_public:
                src.T, src.ok, src.low_accuracy = T, True, True
                src.note += (f"／当該筆「{mp.label}」で位置合わせ：対応 {n} 点、残差 {rms:.2f}m"
                             "（精度の低い図面。隣接地番は地図のつながりから、ヒゲ線の向きは実測図を優先）")
                return
        if same_public:
            verts = [v for p in src.parcels for v in p.ring]
            T, n, rms = icp(verts, pts, Similarity(), allow_rot=False)
            if n >= 2 and rms < 1.5:
                src.T, src.ok = T, True
                src.note += f"／座標で位置合わせ：対応 {n} 点、残差 {rms:.2f}m"
                return
            src.T, src.ok = Similarity(), True
            src.note += "／当該筆に接する筆が無いか、座標がずれています（座標のまま使用）"
            return
        src.ok = False
        src.note += "／当該筆が無く、座標系も異なるため位置合わせできません"
        return

    # 図面：点名の対応で相似変換（u=右, v=上 → 現地 X=北, Y=東）
    # 同じ点名が表（座標・求積表）や拡大図にも出てくるので、出現位置をすべて候補にして、
    # 互いに矛盾しない組を選ぶ（2点で変換を仮定し、合う点名の数が最も多いものを採る）。
    names = {n.upper(): q for n, q in tg.points.items()}
    cand: Dict[str, List[Pt]] = {}
    for s_, u, v, h in src.texts:
        key = s_.strip().upper()
        if key in names:
            cand.setdefault(key, []).append((v, u))         # (北, 東) の並びに
    # 想定する縮尺（図面1単位あたりの m）。DXF は実座標（1単位＝1m）のことも用紙mmのこともある
    hints = list(dict.fromkeys(([src.scale_hint] if src.scale_hint else []) + list(src.scale_hints)))
    expect = [src.unit_mm * k / 1000.0 for k in hints]
    if src.path.lower().endswith(".dxf") and expect:
        expect.append(1.0)
    if len(cand) >= 2:
        T, inl = _ransac_names(cand, names, expect)
        if expect and (T is None or len(inl) < 3) and len(cand) >= 3:
            # 書かれた縮尺がどれも合わない（拡大図の縮尺だけ読めた等）：縮尺を決めずに探し、3点以上一致を条件にする
            T2, inl2 = _ransac_names(cand, names, [])
            if T2 is not None and len(inl2) >= 3 and len(inl2) > len(inl):
                T, inl = T2, inl2
        if T is not None and len(inl) >= 2:
            # 文字は点から少し離して書かれるので、線の端点（＝点の位置）に吸い付けて合わせ直す
            verts = [(v_[1], v_[0]) for v_ in _vertices(src)]
            Tv, n2, rms2 = icp(verts, pts, T, radii=(1.5, 0.8, 0.4, 0.2), allow_scale=True, min_pairs=3)
            rms_names = math.sqrt(sum(math.dist(T(p), names[k]) ** 2 for k, p in inl) / len(inl))
            # 点名の文字は点から離して書かれるので、文字どうしの残差が小さくても線の端点に合わせ直す
            if n2 >= 3 and rms2 < 0.3:
                T, rms, how = Tv, rms2, f"点名 {len(inl)} 個＋線の端点 {n2} 点"
            else:
                rms, how = rms_names, f"点名 {len(inl)} 個"
            src.T, src.ok = T, rms < 0.5
            skipped = sum(len(v) for v in cand.values()) - len(inl)
            sc = (f"縮尺1/{T.s * 1000 / src.unit_mm:.0f}" if src.path.lower().endswith(".pdf")
                  else f"1単位＝{T.s:.4g}m")
            src.note += (f"／{how}で位置合わせ：残差 {rms:.2f}m、{sc}"
                         + (f"（表や拡大図などの点名 {skipped} 個は除外）" if skipped else "")
                         + ("" if src.ok else "（大きいため使用しません）"))
            return
    # 縮尺表記＋当該筆の地番文字
    tgt_txt = [t for t in src.texts if norm_chiban(t[0]) in tg.chibans]
    if src.scale_hint and tgt_txt:
        k = src.unit_mm * src.scale_hint / 1000.0          # 図面1単位 → m
        s, u, v, h = tgt_txt[0]
        c = centroid([q for r in tg.rings for q in r])
        init = Similarity(k, 0.0, c[0] - k * v, c[1] - k * u)
        verts = _vertices(src)
        T, n, rms = icp([(v_[1], v_[0]) for v_ in verts], pts, init, radii=(15, 8, 4, 2, 1), allow_scale=True)
        if n >= 3 and rms < 1.0:
            src.T, src.ok = T, True
            src.note += f"／縮尺1/{src.scale_hint}と地番「{s}」で位置合わせ：対応 {n} 点、残差 {rms:.2f}m"
            return
    src.ok = False
    src.note += "／位置合わせできません（現地の点名が図面に2つ以上必要。地図PDFは縮尺表記と当該筆の地番が必要）"


def _ransac_names(cand: Dict[str, List[Pt]], names: Dict[str, Pt], expect_scale: List[float], tol=0.6):
    """点名の出現位置の候補から、もっとも多くの点名が一致する相似変換を探す。
    expect_scale（図面1単位あたりの m の候補）があれば、そのどれかの ±25% の縮尺だけを認める。"""
    keys = list(cand)
    best_T, best_inl = None, []
    pairs = [(a, b) for i, a in enumerate(keys) for b in keys[i + 1:]
             if math.dist(names[a], names[b]) > 2.0]                  # 近すぎる2点は向きが不安定
    pairs.sort(key=lambda ab: -math.dist(names[ab[0]], names[ab[1]]))
    for a, b in pairs[:60]:
        for pa in cand[a]:
            for pb in cand[b]:
                T = fit_similarity([pa, pb], [names[a], names[b]])
                if T.s <= 0 or (expect_scale and not any(0.75 * e <= T.s <= 1.25 * e for e in expect_scale)):
                    continue
                inl = []
                for k in keys:
                    p = min(cand[k], key=lambda c: math.dist(T(c), names[k]))
                    if math.dist(T(p), names[k]) <= tol + 0.002 * T.s * 1000:   # 文字の離れ具合を許す
                        inl.append((k, p))
                if len(inl) > len(best_inl):
                    best_T, best_inl = T, inl
    if best_T is not None and len(best_inl) >= 2:
        best_T = fit_similarity([p for _, p in best_inl], [names[k] for k, _ in best_inl])
    return best_T, best_inl


def _vertices(src: Source) -> List[Pt]:
    """線の端点（筆界点の位置の候補）。PDF では用紙上 2.5mm より短い線（□・×などの記号の線）の端点は除く。
    記号の角に吸い付くと、点の位置が記号の大きさ分ずれてヒゲ線の向きが狂うため"""
    seen, out = set(), []
    min_len = 2.5 / src.unit_mm if src.path.lower().endswith(".pdf") else 0.0
    for a, b in src.segments:
        if min_len and math.dist(a, b) < min_len:
            continue
        for p in (a, b):
            k = (round(p[0], 3), round(p[1], 3))
            if k not in seen:
                seen.add(k)
                out.append(p)
    return out


def _nearest_vertex(verts, p, r):
    best, bd = None, r
    for v in verts:
        d = math.dist(v, p)
        if d < bd:
            best, bd = v, d
    return best


# ---------------------------------------------------------------- 隣接地の抽出
@dataclass
class Hige:
    at: str          # 筆界点名
    d: Pt            # 単位方向（現地座標）


@dataclass
class Neighbor:
    label: str                        # 表示する地番
    chains: List[List[str]]           # 点名の列（ヒゲ方向点は "~" で始まる仮の名前）
    label_xy: Optional[Pt]
    source: str
    dirs: Dict[str, Pt] = field(default_factory=dict)   # 仮の方向点の座標
    aza: str = ""                     # 地番の上に書かれた字名（別の字の隣接地：「字大清水」）
    dividers: List[tuple] = field(default_factory=list)   # 隣接地どうしの境の線：(辺上の起点, 向き, 長さm)


def _outward(tg: Target, p: Pt, d: Pt, step=0.4) -> bool:
    q = (p[0] + d[0] * step, p[1] + d[1] * step)
    return not any(in_poly(q, r) for r in tg.rings)


def _along_target(tg: Target, name: str, d: Pt, tol_deg=12.0) -> bool:
    """d が当該筆の、その点から出る筆界線の向きと重なるか"""
    p = tg.points[name]
    for names in tg.ring_names:
        if name not in names:
            continue
        i = names.index(name)
        for j in (i - 1, (i + 1) % len(names)):
            q = tg.points[names[j]]
            if ang_between(d, unit(q[0] - p[0], q[1] - p[1])) < tol_deg:
                return True
    return False


def extract(src: Source, tg: Target, tol: float = 0.5) -> List[Neighbor]:
    if not src.ok or src.T is None:
        return []
    if src.kind == "map":
        return _extract_map(src, tg, tol)
    return _extract_drawing(src, tg, tol)


def _extract_map(src: Source, tg: Target, tol: float) -> List[Neighbor]:
    """地図上で当該筆に接している筆（筆界線または角を共有）を、地図そのもののつながりで探し、
    接している区間を現地の筆界点に移す。地図のゆがみ（公図）があっても隣接の判定はぶれない。"""
    if not src.tmaps:
        return []
    T = src.T
    # 地図上で「同じ点」とみなす距離。当該筆の形を現地から逆算したときは許容誤差まで広げる
    eps = tol if getattr(src, "tmaps_synthetic", False) else 0.05
    outer = outer_ring(tg)
    if not outer:
        return []
    out = []
    tchib = {p.chiban for p in src.tmaps}
    for tm in src.tmaps:
        tr = tm.ring
        perim = [0.0]
        for i in range(len(tr)):
            perim.append(perim[-1] + math.dist(tr[i], tr[(i + 1) % len(tr)]))
        L = perim[-1]

        def param(p):
            """当該筆（地図）の環の上での位置（周長に沿った距離）"""
            best = (1e18, 0.0)
            for i in range(len(tr)):
                a_, b_ = tr[i], tr[(i + 1) % len(tr)]
                ex, ey = b_[0] - a_[0], b_[1] - a_[1]
                l2 = ex * ex + ey * ey or 1e-12
                t = max(0.0, min(1.0, ((p[0] - a_[0]) * ex + (p[1] - a_[1]) * ey) / l2))
                d = math.dist(p, (a_[0] + ex * t, a_[1] + ey * t))
                if d < best[0]:
                    best = (d, perim[i] + t * math.sqrt(l2))
            return best

        def at_param(s_):
            s_ %= L
            for i in range(len(tr)):
                if perim[i] <= s_ <= perim[i + 1]:
                    a_, b_ = tr[i], tr[(i + 1) % len(tr)]
                    t = (s_ - perim[i]) / ((perim[i + 1] - perim[i]) or 1e-12)
                    return (a_[0] + (b_[0] - a_[0]) * t, a_[1] + (b_[1] - a_[1]) * t)
            return tr[0]

        for mp in src.parcels:
            if mp.chiban in tchib or mp is tm:
                continue
            ring = mp.ring
            # 接している点：当該筆の頂点で隣の筆の境界上にあるもの、隣の筆の頂点で当該筆の境界上にあるもの
            cps = [param(v)[1] for v in tr if ring_dist(v, ring) <= eps]
            cps += [pr[1] for pr in (param(v) for v in ring) if pr[0] <= eps]
            if not cps:
                continue
            cps = sorted(set(round(c, 3) for c in cps))
            # 環に沿って連続する区間（間の線が隣の筆の境界上にある）にまとめる
            runs = []
            for c in cps:
                if runs and ring_dist(at_param((runs[-1][1] + c) / 2), ring) <= eps:
                    runs[-1][1] = c
                else:
                    runs.append([c, c])
            if len(runs) > 1 and ring_dist(at_param((runs[-1][1] + runs[0][0] + L) / 2), ring) <= eps:
                runs[0][0] = runs[-1][0] - L                  # 環の始点をまたぐ区間
                runs.pop()
            # 当該筆を囲む大きな筆（親筆の残り）などは、全周で接する
            if any(r[1] - r[0] > 0.95 * L for r in runs):
                continue
            chains, dirs = [], {}
            survey_pts = []
            for s0, s1 in runs:
                m0, m1 = at_param(s0), at_param(s1)
                n0 = _nearest_name(tg, outer, T(m0))
                n1 = _nearest_name(tg, outer, T(m1))
                if s1 - s0 < 1e-6 or n0 == n1:            # 角だけで接する
                    chain = [n0]
                    ends = [(n0, m0, 0)]
                else:
                    chain = _outer_path(tg, outer, n0, n1, [T(at_param(s0 + (s1 - s0) * k / 8)) for k in range(9)])
                    ends = [(n0, m0, 0), (n1, m1, 1)]
                for name, mpt, pos in ends:
                    for k_, d in enumerate(_map_branch_dirs(ring, tr, mpt, eps, T, tg, name)[:(2 if len(ends) == 1 else 1)]):
                        hn = f"~{len(dirs) + 1}"
                        p = tg.points[name]
                        dirs[hn] = (p[0] + d[0] * 10, p[1] + d[1] * 10)
                        if pos == 0 and k_ == 0:          # 角だけで接するときは、2本目を反対側につなぐ
                            chain.insert(0, hn)
                        else:
                            chain.append(hn)
                chains.append(chain)
                survey_pts += [tg.points[n] for n in chain if not n.startswith("~")]
            if not chains:
                continue
            ring_t = [T(p) for p in ring]
            out.append(Neighbor(mp.label, chains, _label_inside(ring_t, survey_pts, tg),
                                os.path.basename(src.path), dirs))
    return out


def outer_ring(tg: Target) -> List[str]:
    """当該筆（分筆なら全体）の外周の点名の並び"""
    if len(tg.ring_names) == 1:
        return list(tg.ring_names[0])
    # 筆ごとに点の並びの向きが違うと外周がつながらないので、すべて左回りにそろえる
    rings_ = []
    for names in tg.ring_names:
        pts = [tg.points[n] for n in names]
        a2 = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))
        rings_.append(list(names) if a2 >= 0 else list(reversed(names)))
    cnt: Dict[frozenset, int] = {}
    dirs: Dict[str, List[str]] = {}
    for names in rings_:
        for i in range(len(names)):
            cnt[frozenset((names[i], names[(i + 1) % len(names)]))] = \
                cnt.get(frozenset((names[i], names[(i + 1) % len(names)])), 0) + 1
    for names in rings_:
        for i in range(len(names)):
            a, b = names[i], names[(i + 1) % len(names)]
            if cnt[frozenset((a, b))] == 1:
                dirs.setdefault(a, []).append(b)
    if not dirs:
        return []
    start = next(iter(dirs))
    ring, cur = [start], start
    for _ in range(len(dirs) + 1):
        nxt = dirs.get(cur, [None])[0]
        if nxt is None or nxt == start:
            break
        ring.append(nxt)
        cur = nxt
    return ring


def _nearest_name(tg: Target, outer: List[str], p: Pt) -> str:
    return min(outer, key=lambda n: math.dist(tg.points[n], p))


def _outer_path(tg: Target, outer: List[str], a: str, b: str, guide: List[Pt]) -> List[str]:
    """外周を a から b までたどる。向きは、地図の接している区間（guide）に近い方"""
    i, j = outer.index(a), outer.index(b)
    n = len(outer)
    fwd = [outer[(i + k) % n] for k in range((j - i) % n + 1)]
    bwd = [outer[(i - k) % n] for k in range((i - j) % n + 1)]

    def score(path):
        pts = [tg.points[x] for x in path]
        segs = list(zip(pts, pts[1:])) or [(pts[0], pts[0])]
        return sum(min(seg_dist(g, s0, s1) for s0, s1 in segs) for g in guide)
    return fwd if score(fwd) <= score(bwd) else bwd


def _map_branch_dirs(ring, tr, mpt, eps, T: Similarity, tg: Target, name: str) -> List[Pt]:
    """地図上の接点 mpt から、隣の筆の境界が当該筆の外へ分かれていく向き（現地座標の向き）"""
    out = []
    c, sn = math.cos(T.th), math.sin(T.th)
    for i in range(len(ring)):
        a_, b_ = ring[i], ring[(i + 1) % len(ring)]
        if seg_dist(mpt, a_, b_) > eps:
            continue
        for e in (a_, b_):
            if math.dist(e, mpt) <= eps:
                continue
            mid = ((e[0] + mpt[0]) / 2, (e[1] + mpt[1]) / 2)
            if ring_dist(mid, tr) <= eps:              # 当該筆の境界に沿っている部分は除く
                continue
            dx, dy = e[0] - mpt[0], e[1] - mpt[1]
            d = unit(c * dx - sn * dy, sn * dx + c * dy)
            if not _outward(tg, tg.points[name], d, step=0.3):
                continue
            if all(ang_between(d, x) > 8 for x in out):
                out.append(d)
    return out


def _label_inside(ring_t: List[Pt], contact: List[Pt], tg: Target) -> Optional[Pt]:
    """隣接筆（現地座標に移した形）の中で、接している所に近い点"""
    if not contact:
        return None
    cx = sum(p[0] for p in contact) / len(contact)
    cy = sum(p[1] for p in contact) / len(contact)
    tc = centroid([q for r in tg.rings for q in r])
    d = unit(cx - tc[0], cy - tc[1])
    for k in (3, 5, 8, 12, 16, 20, 25):
        q = (cx + d[0] * k, cy + d[1] * k)
        if in_poly(q, ring_t) and not any(in_poly(q, r) for r in tg.rings):
            return q
    c = centroid(ring_t)
    return c if in_poly(c, ring_t) else None


def _mid(a, b):
    return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


def _extract_drawing(src: Source, tg: Target, tol: float) -> List[Neighbor]:
    T = src.T

    def tx(p):            # 図面 (u,v) → 現地 (X,Y)
        return T((p[1], p[0]))
    names_upper = {n.upper() for n in tg.points}
    segs = [(tx(a), tx(b)) for a, b in src.segments]
    tol = max(tol, 0.25)
    # 地番の文字：当該筆の外にあり、点名・数値でないもの
    texts = []
    for s, u, v, h in src.texts:
        if s.strip().upper() in names_upper or not looks_like_neighbor_label(s):
            continue
        if norm_chiban(s) in tg.chibans:          # 当該筆自身の地番（図形内・位置図の注記）
            continue
        aza = _aza_above(src.texts, s, u, v, h)
        q = tx((u, v))
        if any(in_poly(q, r) for r in tg.rings):
            continue
        if min(ring_dist(q, r) for r in tg.rings) > 40:
            continue
        texts.append((display_chiban(s), q, aza))
    # ヒゲ線：筆界点から外へ出ていく図面の線
    rays: List[Hige] = []
    # 用紙上 3.5mm より短い線は筆界点の記号（□・×）の一部なのでヒゲ線としない（PDF は図面単位＝pt なので換算できる）
    min_ray = 3.5 / src.unit_mm * T.s if src.path.lower().endswith(".pdf") and T.s > 0 else 0.0
    for n, p in tg.points.items():
        for a, b in segs:
            if seg_dist(p, a, b) > tol:
                continue
            for e, o in ((a, b), (b, a)):
                if math.dist(e, p) < max(tol, min_ray):
                    continue
                # 向きは図面の線そのものから取る（点の位置の小さなずれで向きが狂わないように）
                d = unit(e[0] - o[0], e[1] - o[1]) if math.dist(o, p) < tol else unit(e[0] - p[0], e[1] - p[1])
                if math.dist(e, p) < 0.3 or _along_target(tg, n, d) or not _outward(tg, p, d):
                    continue
                if all(not (r.at == n and ang_between(r.d, d) < 8) for r in rays):
                    rays.append(Hige(n, d))
    src.rays = rays
    # 隣接地どうしの境の線：当該筆の外周の辺の途中（筆界点でない所）から外へ出る線
    edge_rays = []
    outer_e = outer_ring(tg)
    near_pt = max(tol * 2, 0.6)
    for i in range(len(outer_e)):
        a, b = outer_e[i], outer_e[(i + 1) % len(outer_e)]
        pa, pb = tg.points[a], tg.points[b]
        ev = unit(pb[0] - pa[0], pb[1] - pa[1])
        for s1, s2 in segs:
            for e, o in ((s1, s2), (s2, s1)):
                if seg_dist(e, pa, pb) > tol or min(math.dist(e, pa), math.dist(e, pb)) < near_pt:
                    continue
                if math.dist(e, o) < max(tol, min_ray):
                    continue
                d = unit(o[0] - e[0], o[1] - e[1])
                if ang_between(d, ev) < 15 or ang_between(d, (-ev[0], -ev[1])) < 15 or not _outward(tg, e, d):
                    continue
                if _ends_at_label(src, o):
                    continue          # 地番の引出線（線の先が地番・字名の文字に当たっている）
                t = ((e[0] - pa[0]) * ev[0] + (e[1] - pa[1]) * ev[1])
                anchor = (pa[0] + ev[0] * t, pa[1] + ev[1] * t)
                if any(math.dist(anchor, r[2]) < 0.4 and ang_between(d, r[3]) < 8 for r in edge_rays):
                    continue          # 線を輪郭で描く CAD の2本目
                edge_rays.append((a, b, anchor, d, math.dist(e, o)))
    src.edge_rays = edge_rays
    if not texts:
        return []
    # 文字ごとに、最も近い当該筆の筆界線を共有線とし、ヒゲ線は近い文字に割り当てる
    edges = []
    outer_ = outer_ring(tg)
    if len(outer_) >= 3:        # 隣接地は外側にあるので、分筆の境の線は候補にしない
        edges = [(outer_[i], outer_[(i + 1) % len(outer_)]) for i in range(len(outer_))]
    else:
        for names in tg.ring_names:
            for i in range(len(names)):
                edges.append((names[i], names[(i + 1) % len(names)]))
    owner = {}
    for i, r in enumerate(rays):
        p = tg.points[r.at]
        probe = (p[0] + r.d[0] * 3, p[1] + r.d[1] * 3)
        owner[i] = min(range(len(texts)), key=lambda j: math.dist(texts[j][1], probe))
    out = []
    for j, (label, q, aza) in enumerate(texts):
        a, b = min(edges, key=lambda e: seg_dist(q, tg.points[e[0]], tg.points[e[1]]))
        dirs, chains = {}, []
        mine = [rays[i] for i, o in owner.items() if o == j]
        # 文字が辺の端より外にある＝角だけで接する筆：その角のヒゲ線だけを持つ
        pa, pb = tg.points[a], tg.points[b]
        ex, ey = pb[0] - pa[0], pb[1] - pa[1]
        t = ((q[0] - pa[0]) * ex + (q[1] - pa[1]) * ey) / ((ex * ex + ey * ey) or 1.0)
        if t <= 0.0 or t >= 1.0:
            corner = a if t <= 0.0 else b
            at_corner = [r for r in rays if r.at == corner]
            if at_corner:
                chain = [corner]
                for k_, r in enumerate(at_corner[:2]):
                    hn = f"~{len(dirs) + 1}"
                    dirs[hn] = (tg.points[corner][0] + r.d[0] * 10, tg.points[corner][1] + r.d[1] * 10)
                    if k_ == 0:
                        chain.insert(0, hn)
                    else:
                        chain.append(hn)
                out.append(Neighbor(label, [chain], q, os.path.basename(src.path), dirs, aza))
                continue
        path = _walk_to_hige(tg, a, b, {r.at for r in rays})
        if path:
            # 接する区間＝最寄りの辺から外周を両方向にたどり、ヒゲ線のある点（隣地の境の目印）まで
            chain = list(path)
            for end, pos in ((path[0], 0), (path[-1], None)):
                cand = [r for r in rays if r.at == end]
                if not cand:
                    continue
                pe = tg.points[end]
                r = min(cand, key=lambda r: math.dist((pe[0] + r.d[0] * 3, pe[1] + r.d[1] * 3), q))
                hn = f"~{len(dirs) + 1}"
                dirs[hn] = (pe[0] + r.d[0] * 10, pe[1] + r.d[1] * 10)
                if pos == 0:
                    chain.insert(0, hn)
                else:
                    chain.append(hn)
            out.append(Neighbor(label, [chain], q, os.path.basename(src.path), dirs, aza))
            continue
        head = [r for r in mine if r.at == a][:1]
        tail = [r for r in mine if r.at == b][:1]
        chain = [a, b]
        for r in head:
            hn = f"~{len(dirs) + 1}"
            dirs[hn] = (tg.points[a][0] + r.d[0] * 10, tg.points[a][1] + r.d[1] * 10)
            chain.insert(0, hn)
        for r in tail:
            hn = f"~{len(dirs) + 1}"
            dirs[hn] = (tg.points[b][0] + r.d[0] * 10, tg.points[b][1] + r.d[1] * 10)
            chain.append(hn)
        chains.append(chain)
        for r in mine:
            if r in head or r in tail:
                continue
            hn = f"~{len(dirs) + 1}"
            dirs[hn] = (tg.points[r.at][0] + r.d[0] * 10, tg.points[r.at][1] + r.d[1] * 10)
            chains.append([hn, r.at])
        out.append(Neighbor(label, chains, q, os.path.basename(src.path), dirs, aza))
    out = _split_shared(out, tg)
    # 境の線は、その辺に接する隣接地のうち、地番が線の先に近いほうに付ける（どちらに付けても描かれ方は同じ）
    for a, b, anchor, d, L in edge_rays:
        owners = [nb for nb in out if any(
            (c[k] == a and c[k + 1] == b) or (c[k] == b and c[k + 1] == a)
            for c in nb.chains for k in range(len(c) - 1))]
        if owners:
            probe = (anchor[0] + d[0] * 3, anchor[1] + d[1] * 3)
            nb = min(owners, key=lambda n: math.dist(n.label_xy, probe) if n.label_xy else 1e9)
            nb.dividers.append((anchor, d, L))
    return out


AZA_RE = re.compile(r"^(大字|字).{1,10}$")


def _ends_at_label(src: Source, p: Pt) -> bool:
    """現地座標の点 p が、地番・字名の文字の枠に（文字の高さの 0.8 倍以内まで）近いか"""
    for s_, u, v, h in src.texts:
        t = s_.strip()
        if not (looks_like_neighbor_label(t) or AZA_RE.match(t)):
            continue
        c = src.T((v, u))
        hs = h * src.T.s
        half_w = sum(1.0 if ord(ch) > 255 else 0.55 for ch in t) * hs / 2
        if math.dist(c, p) - half_w < 0.8 * hs:
            return True
    return False


def _aza_above(texts, s, u, v, h) -> str:
    """地番の文字のすぐ上に書かれた字名（「字大清水」）。図面の座標は v が上向き"""
    best = None
    for s2, u2, v2, h2 in texts:
        if not AZA_RE.match(s2.strip()):
            continue
        dv, du = v2 - v, abs(u2 - u)
        if 0.3 * h < dv < 2.5 * h and du < 4 * h + 0.5 * len(s2) * h2:
            if best is None or dv < best[0]:
                best = (dv, s2.strip())
    return best[1] if best else ""


def _split_shared(out: List[Neighbor], tg: Target) -> List[Neighbor]:
    """ヒゲ線で区切られていない同じ区間に複数の地番があるとき、文字の位置で区間を分ける"""
    groups: Dict[tuple, List[Neighbor]] = {}
    for nb in out:
        if len(nb.chains) == 1:
            real = tuple(n for n in nb.chains[0] if not n.startswith("~"))
            if len(real) >= 2:
                groups.setdefault(real, []).append(nb)
    for real, nbs in groups.items():
        if len(nbs) < 2:
            continue
        path = list(real)

        def edge_of(q):
            return min(range(len(path) - 1), key=lambda i: seg_dist(q, tg.points[path[i]], tg.points[path[i + 1]]))
        order = sorted(nbs, key=lambda nb: edge_of(nb.label_xy))
        idx = [edge_of(nb.label_xy) for nb in order]
        if len(set(idx)) < len(idx):
            continue          # 同じ辺に2つの地番：分けようがない
        cuts = [0] + [(idx[k] + idx[k + 1] + 1) // 2 for k in range(len(idx) - 1)] + [len(path) - 1]
        for k, nb in enumerate(order):
            ch = nb.chains[0]
            sub = path[cuts[k]:cuts[k + 1] + 1]
            new = list(sub)
            if k == 0 and ch[0].startswith("~"):
                new.insert(0, ch[0])
            if k == len(order) - 1 and ch[-1].startswith("~"):
                new.append(ch[-1])
            nb.chains = [new]
            nb.dirs = {h: v for h, v in nb.dirs.items() if h in new}
    return out


def _walk_to_hige(tg: Target, a: str, b: str, ray_pts) -> Optional[List[str]]:
    """辺 a-b が当該筆の外周にあれば、外周を a から後ろへ、b から前へ、ヒゲ線のある点に着くまでたどった点の並び。
    外周でない辺（分筆の境）や、ヒゲ線が1本も無いときは None"""
    outer = outer_ring(tg)
    n = len(outer)
    if n < 3 or not ray_pts or a not in outer or b not in outer:
        return None
    i, j = outer.index(a), outer.index(b)
    if (i + 1) % n == j:
        ring = outer
    elif (j + 1) % n == i:
        ring = list(reversed(outer))
    else:
        return None
    i = ring.index(a)
    back = [a]
    k = i
    while ring[k] not in ray_pts:
        k = (k - 1) % n
        if ring[k] == b:            # 一周してしまう（ヒゲ線が片側にしか無い）
            return None
        back.insert(0, ring[k])
    fwd = [b]
    k = (i + 1) % n
    while ring[k] not in ray_pts:
        k = (k + 1) % n
        if ring[k] in back:
            return None
        fwd.append(ring[k])
    return back + fwd


def merge(neighbors: List[Neighbor], tg: Optional[Target] = None, rays=None,
          map_sources=frozenset()) -> List[Neighbor]:
    """同じ地番が複数のファイルから出たときは1つにする。
    ・どの筆界点に接するか（筆界線・角）は登記所備付地図を優先（地図のつながりで判定しているため）
    ・地番の文字の位置は実測図を優先（実測図は位置が正確）
    ・ヒゲ線の向きは、その筆界点に実測図の線があれば実測図の向きに置き換える"""
    best: Dict[str, Neighbor] = {}
    from_map: Dict[str, bool] = {}
    for nb in neighbors:
        k = norm_chiban(nb.label)
        is_map = nb.source in map_sources
        if k not in best:
            best[k], from_map[k] = nb, is_map
            continue
        cur = best[k]
        if is_map and not from_map[k]:
            if cur.label_xy:
                nb.label_xy = cur.label_xy
            nb.aza = nb.aza or cur.aza
            nb.dividers = nb.dividers or cur.dividers
            best[k], from_map[k] = nb, True
        elif from_map[k] == is_map and sum(len(c) for c in nb.chains) > sum(len(c) for c in cur.chains):
            best[k] = nb
        elif not is_map and from_map[k] and nb.label_xy:
            cur.label_xy = nb.label_xy
    if tg is not None and rays:
        for nb in best.values():
            for hn, at in hige_at(nb).items():
                p = tg.points[at]
                d0 = unit(nb.dirs[hn][0] - p[0], nb.dirs[hn][1] - p[1])
                cands = [r for r in rays if r.at == at and ang_between(r.d, d0) < 35]
                if cands:
                    r = min(cands, key=lambda r: ang_between(r.d, d0))
                    nb.dirs[hn] = (p[0] + r.d[0] * 10, p[1] + r.d[1] * 10)
    return list(best.values())


def hige_at(nb: Neighbor) -> Dict[str, str]:
    """ヒゲ方向点 → それが出ている筆界点"""
    out = {}
    for c in nb.chains:
        for i, n in enumerate(c):
            if n.startswith("~"):
                nbr = [c[j] for j in (i - 1, i + 1) if 0 <= j < len(c) and not c[j].startswith("~")]
                if nbr:
                    out[n] = nbr[0]
    return out


# ---------------------------------------------------------------- プロジェクトとの受け渡し
def target_from_project(pj) -> Target:
    pm = pj.point_map()
    rings, ring_names, chibans, pts = [], [], [], {}
    for pc in pj.parcels:
        if pc.role != "当該":
            continue
        names = [n for n in pc.points if n]
        ring_names.append(names)
        rings.append([(float(pm[n].x), float(pm[n].y)) for n in names])
        chibans.append(norm_chiban(pc.chiban))
        for n in names:
            pts[n] = (float(pm[n].x), float(pm[n].y))
    return Target(rings, ring_names, chibans, pts, pj.header.zahyokei)


def apply_to_project(pj, neighbors: List[Neighbor]) -> str:
    """以前に自動で作った隣接筆・方向点を消して、新しい結果を入れる"""
    from .core import BoundaryPoint, Parcel
    pj.parcels = [p for p in pj.parcels if not p.source.startswith("auto")]
    edits = getattr(pj, "neighbor_edits", {}) or {}
    n_del = sum(1 for nb in neighbors if edits.get(nb.label, {}).get("deleted"))
    neighbors = [nb for nb in neighbors if not edits.get(nb.label, {}).get("deleted")]
    pj.points = [p for p in pj.points if not p.source.startswith("auto")]
    used = {p.name for p in pj.points}
    pm = pj.point_map()
    shared_dirs: Dict[Tuple[str, int], str] = {}     # (筆界点, 向き5°刻み) → 方向点名
    k = 0
    for nb in neighbors:
        rename = {}
        ats = hige_at(nb)
        for hn, (x, y) in nb.dirs.items():
            at = ats.get(hn)
            key = None
            if at and at in pm:
                ang = math.degrees(math.atan2(y - float(pm[at].y), x - float(pm[at].x)))
                key = (at, int(round(ang / 5.0)) % 72)
                if key in shared_dirs:
                    rename[hn] = shared_dirs[key]
                    continue
            k += 1
            while f"~H{k}" in used:
                k += 1
            name = f"~H{k}"
            used.add(name)
            rename[hn] = name
            if key:
                shared_dirs[key] = name
            pj.points.append(BoundaryPoint(name, f"{x:.3f}", f"{y:.3f}", note="ヒゲ方向", kind="", source="auto"))
        seq = []
        for c in nb.chains:
            if seq:
                seq.append("")
            seq += [rename.get(n, n) for n in c]
        hint = f"{nb.label_xy[0]:.3f},{nb.label_xy[1]:.3f}" if nb.label_xy else ""
        pc = Parcel(nb.label, seq, role="隣接", closed=False, label_hint=hint,
                    source=f"auto:{nb.source}", auto_label=nb.label,
                    label_text=f"{nb.aza}　{nb.label}" if nb.aza else "")
        ed = edits.get(nb.label)
        if ed:          # 前に手で直した内容を当て直す
            pc.chiban = ed.get("chiban", pc.chiban)
            pc.fugou = ed.get("fugou", pc.fugou)
            pc.label_text = ed.get("label_text", pc.label_text)
        pj.parcels.append(pc)
    n_dir = sum(1 for p in pj.points if p.source == "auto")
    # 隣接地どうしの境の線（自動で取った分だけ入れ替え、手で足した分は残す）
    sc = getattr(pj.header, "scale", 0) or 250
    divs = [dv for dv in getattr(pj, "dividers", []) if not dv.get("auto")]
    for nb in neighbors:
        for anchor, d, L in nb.dividers:
            if any(math.hypot(dv["x"] - anchor[0], dv["y"] - anchor[1]) < 0.5 for dv in divs):
                continue          # 同じ所に手で直した線がある
            divs.append(dict(owner=nb.label, x=round(anchor[0], 3), y=round(anchor[1], 3),
                             az=round(math.degrees(math.atan2(d[1], d[0])) % 360, 2),
                             len_mm=round(min(max(L * 1000 / sc, 3.0), 20.0), 1), gap_mm=1.0, auto=True))
    pj.dividers = divs
    n_div = sum(1 for dv in divs if dv.get("auto"))
    msg = f"隣接地 {len(neighbors)} 筆、ヒゲ線 {n_dir} 本を入れました"
    if n_div:
        msg += f"（隣接地どうしの境の線 {n_div} 本：辺から離して描く）"
    n_ed = sum(1 for nb in neighbors if nb.label in edits)
    if n_ed or n_del:
        msg += f"（手での修正 {n_ed} 筆・削除 {n_del} 筆を反映）"
    return msg


def collect(pj, paths_roles: List[Tuple[str, str]], tol: float = 0.5):
    """ファイルを読み、位置合わせして隣接地を取り出す。戻り値 (sources, neighbors)"""
    tg = target_from_project(pj)
    sources, found = [], []
    for path, role in paths_roles:
        try:
            src = load_any(path, role)
        except Exception as e:      # 壊れたファイル・未対応の形式
            src = Source(path, role, note=f"読めません：{e}")
            sources.append(src)
            continue
        if src.kind == "drawing" and not src.texts and not src.segments:
            src.ok = False          # 画像のPDF：理由は note に書いてある
        else:
            sc = getattr(pj.header, "scale", 0) or 0
            if src.kind == "drawing" and sc and sc not in src.scale_hints:
                # プロジェクトの縮尺も候補に（縮尺欄の「1」「250」は別々の文字で、図面から読めないことが多い）
                src.scale_hints.append(int(sc))
            align(src, tg)
        sources.append(src)
    # 単独で合わせられなかった地図：位置合わせできた別の地図と同じ任意座標系なら、その変換を借りて確かめる
    pts = list(tg.points.values())
    for src in sources:
        if src.ok or src.kind != "map" or not src.parcels:
            continue
        for ref in sources:
            if ref is src or not ref.ok or ref.kind != "map" or ref.crs != src.crs or ref.T is None:
                continue
            verts = [v for p in src.parcels for v in p.ring]
            T, n, rms = icp(verts, pts, ref.T, radii=(1.0, 0.6), allow_rot=False)
            if n >= 2 and rms < 0.6:
                src.T, src.ok = T, True
                src.note = src.note.split("／")[0] + (f"／同じ座標系の「{os.path.basename(ref.path)}」の位置合わせを使用："
                                                      f"対応 {n} 点、残差 {rms:.2f}m")
                break
    # 当該筆が載っていない地図：同じ座標系の地図にある当該筆の形を使う。無ければ現地の形を地図へ逆算する
    outer = outer_ring(tg)
    for src in sources:
        if src.kind != "map" or not src.ok or src.tmaps:
            continue
        ref = next((r for r in sources if r is not src and r.kind == "map" and r.tmaps and r.crs == src.crs), None)
        if ref is not None:
            src.tmaps = ref.tmaps
        elif outer and src.T is not None:
            ring = [src.T.inv(tg.points[n]) for n in outer]
            src.tmaps = [MapParcel(tg.chibans[0] if tg.chibans else "", "", ring)]
            src.tmaps_synthetic = True
    for src in sources:
        found += extract(src, tg, tol)
    rays = [r for s_ in sources if s_.kind == "drawing" for r in s_.rays]
    maps = frozenset(os.path.basename(s_.path) for s_ in sources if s_.kind == "map")
    return sources, merge(found, tg, rays, maps)
