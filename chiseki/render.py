# -*- coding: utf-8 -*-
"""
図面XML → 描画プリミティブ（用紙座標 mm、原点は用紙左下、上が正）

準拠：「電子申請における土地所在図等の作成方式 詳細資料」１．４．４（３）図面XMLファイルの描画仕様
      （別11-149〜別11-167）、および（２）カ 図面共通スキーマ（図形）の各図形の説明

描画順：飾り部分 → 地図図形ビュー → 座標系ビュー → 求積表ビュー → 基本三角点等ビュー → 恒久的地物ビュー
（各ビューは用紙内の出現順）
"""
from __future__ import annotations

import base64
import math
import xml.etree.ElementTree as ET
from decimal import Decimal

NS = "http://www.moj.go.jp/MINJI/tizuzumen"
PAPER_W, PAPER_H = 364, 257
ROMAN = ["Ⅰ", "Ⅱ", "Ⅲ", "Ⅳ", "Ⅴ", "Ⅵ", "Ⅶ", "Ⅷ", "Ⅸ", "Ⅹ",
         "ⅩⅠ", "ⅩⅡ", "ⅩⅢ", "ⅩⅣ", "ⅩⅤ", "ⅩⅥ", "ⅩⅦ", "ⅩⅧ", "ⅩⅨ"]
DASH = {"実線": None, "点線": (0.3, 0.6), "一点鎖線": (3.0, 0.7, 0.3, 0.7),
        "二点鎖線": (3.0, 0.7, 0.3, 0.7, 0.3, 0.7)}   # 線種ごとの破線パターン（mm）。仕様に寸法の定めなし
TH = 2.6     # 表の文字高さ（行高4mm）


def q(t):
    return f"{{{NS}}}{t}"


def txt(e, tag, default=""):
    if e is None:
        return default
    c = e.find(q(tag))
    return c.text if c is not None and c.text is not None else default


def ref(e, tag):
    c = e.find(q(tag)) if e is not None else None
    return c.attrib.get("idref") if c is not None else None


def tabs(s):
    """タブは全角スペースとして扱う"""
    return (s or "").replace("\t", "\u3000")


def ymd(e, suffix=""):
    """（キ）作成の年月日／ウ① 測量年月日：○○XX年XX月XX日（年月日は2桁右詰め）"""
    if e is None:
        return ""
    return f"{tabs(txt(e, '元号'))}{int(txt(e, '年')):>2}年{int(txt(e, '月')):>2}月{int(txt(e, '日')):>2}日{suffix}"


def num(s):
    """整数部4桁以上は千の位にカンマ、小数部の0は省略しない（XMLの桁をそのまま使う）"""
    d = Decimal(s)
    places = max(0, -d.as_tuple().exponent)
    return f"{d:,.{places}f}"


def is_half(ch):
    o = ord(ch)
    return o < 0x80 or 0xFF61 <= o <= 0xFF9F


def text_width_mm(s, h):
    """文字幅＝文字高さ、半角は1/2、文字間隔0（仕様（ケ）文字図形）"""
    return sum(h / 2 if is_half(c) else h for c in s)


def wrap_field(text, width):
    """記入欄：1行の文字数（全角換算）を超えたら改行、改行文字でも改行"""
    lines = []
    for raw in tabs(text).replace("\r\n", "\n").split("\n"):
        cur, n = "", 0.0
        for ch in raw:
            w = 0.5 if is_half(ch) else 1.0
            if n + w > width:
                lines.append(cur)
                cur, n = "", 0.0
            cur += ch
            n += w
        lines.append(cur)
    return lines if text else []


class Page:
    def __init__(self):
        self.items = []

    def line(self, pts, w=0.18, dash=None):
        self.items.append(("line", list(pts), w, dash))

    def rect(self, x0, y0, x1, y1, w=0.18):
        self.line([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)], w)

    def circle(self, x, y, r, fill=False, w=0.15):
        self.items.append(("circle", x, y, r, fill, w))

    def poly(self, pts, fill=False, w=0.15):
        self.items.append(("poly", list(pts), fill, w))

    def text(self, x, y, s, h=TH, rot=0.0, base="中中", font="ゴシック"):
        s = tabs(s)
        if s:
            self.items.append(("text", x, y, s, h, rot, base, font))


# ---------------------------------------------------------------- 文字の配置（基点・回転・固定幅）
def layout_chars(x, y, s, h, rot, base):
    """各文字の中心座標を返す。文字列の枠（幅=Σ文字幅、高さ=h）の基点を (x,y) に置き、基点中心に rot 回転。"""
    w = text_width_mm(s, h)
    ax = {"左": 0.0, "中": w / 2, "右": w}[base[0]]
    ay = {"下": 0.0, "中": h / 2, "上": h}[base[1]]
    a = math.radians(rot)
    ca, sa = math.cos(a), math.sin(a)
    out = []
    cx = 0.0
    for ch in s:
        cw = h / 2 if is_half(ch) else h
        lx, ly = cx + cw / 2 - ax, h / 2 - ay
        out.append((x + lx * ca - ly * sa, y + lx * sa + ly * ca, ch))
        cx += cw
    return out


# ---------------------------------------------------------------- クリップ
def clip_seg(p, q_, box):
    x0, y0, x1, y1 = box
    dx, dy = q_[0] - p[0], q_[1] - p[1]
    t0, t1 = 0.0, 1.0
    for pp, qq in ((-dx, p[0] - x0), (dx, x1 - p[0]), (-dy, p[1] - y0), (dy, y1 - p[1])):
        if pp == 0:
            if qq < 0:
                return None
        else:
            t = qq / pp
            if pp < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
    if t0 > t1:
        return None
    return ((p[0] + t0 * dx, p[1] + t0 * dy), (p[0] + t1 * dx, p[1] + t1 * dy))


def inside(pt, box):
    return box[0] <= pt[0] <= box[2] and box[1] <= pt[1] <= box[3]


# ---------------------------------------------------------------- 点マーカ（コ（イ）マーカ種別／描画仕様の寸法）
def marker(pg, x, y, kind, k=1.0):
    def P(dx, dy):
        return (x + dx * k, y + dy * k)

    def dot(d):
        pg.circle(x, y, d / 2 * k, True)
    if kind == "筆界点":
        pg.circle(x, y, 0.75 * k)
        dot(0.3)
    elif kind == "電子基準点":
        s = 2.5
        hgt = s * math.sqrt(3) / 2
        apex = P(0, hgt * 2 / 3)
        pg.poly([P(-s / 2, -hgt / 3), P(s / 2, -hgt / 3), apex])
        top = P(0, hgt * 2 / 3 + 2.5)
        pg.line([apex, top], 0.15)
        zz = [top]
        for i in range(1, 5):
            zz.append(P(i * 2.5 / 4, hgt * 2 / 3 + 2.5 + (-0.5 if i % 2 else 0)))
        pg.line(zz, 0.15)
        dot(0.3)
    elif kind == "三角点":
        pg.poly([P(-1.75, -1.0), P(1.75, -1.0), P(0, 2.0)], w=0.2)
        dot(0.4)
    elif kind == "公共基準点":
        pg.circle(x, y, 1.25 * k)
        dot(0.3)
    elif kind == "図根三角点":
        pg.poly([P(-1.75, 1.0), P(1.75, 1.0), P(0, -2.0)], w=0.2)
        dot(0.4)
    elif kind == "図根多角点":
        pg.circle(x, y, 1.25 * k)
        pg.line([P(0, -1.25), P(0, 1.25)], 0.15)
    elif kind == "登記基準点":
        pg.circle(x, y, 1.0 * k)
        pg.line([P(0, -1.0), P(0, 1.0)], 0.15)
        pg.line([P(-1.0, 0), P(1.0, 0)], 0.15)
    elif kind == "新電子基準点":
        r = 3.0 / math.sqrt(2)
        pg.poly([P(0, r), P(r, 0), P(0, -r), P(-r, 0)])
        dot(0.4)
    elif kind == "補助基準点":
        pg.circle(x, y, 1.0 * k)
        dot(0.3)
    elif kind == "恒久的地物":
        pg.circle(x, y, 0.75 * k)
        pg.circle(x, y, 1.0 * k)
        pg.line([P(0, -1.0), P(0, 1.0)], 0.15)
        pg.line([P(-1.0, 0), P(1.0, 0)], 0.15)


def north_arrow(pg, x, y, rot_deg, k):
    """（シ）方位図形（別11-66）：軸20mm（基点の上10mm・下10mm）、矢じりは先端から左5mm・下10mm、
    横棒2本（基点の高さと5mm下、どちらも左右5mm）、軸の上0.5mmに N（高さ2.5mm、幅1.25mm）。
    基点＝上の横棒と軸の交点。回転角は反時計回りが正。"""
    a = math.radians(rot_deg)

    def P(dx, dy):
        dx, dy = dx * k, dy * k
        return (x + dx * math.cos(a) - dy * math.sin(a), y + dx * math.sin(a) + dy * math.cos(a))
    pg.line([P(0, -10), P(0, 10)], 0.2)             # 軸
    pg.line([P(0, 10), P(-5, 0)], 0.2)              # 矢じり
    pg.line([P(-5, 0), P(5, 0)], 0.2)               # 上の横棒（基点）
    pg.line([P(-5, -5), P(5, -5)], 0.2)             # 下の横棒
    pg.line([P(-0.625, 10.5), P(-0.625, 13), P(0.625, 10.5), P(0.625, 13)], 0.2)   # N


# ---------------------------------------------------------------- 本体
def render(xml_bytes: bytes):
    root = ET.fromstring(xml_bytes)
    ids = {e.attrib["id"]: e for e in root.iter() if "id" in e.attrib}
    kind = root.tag.split("}")[1]

    gp = {}
    for g in root.iter(q("GM_Point")):
        dp = g.find(f"{q('GM_Point.position')}/{q('DirectPosition')}")
        gp[g.attrib["id"]] = (txt(dp, "X"), txt(dp, "Y"))      # 文字列のまま（表示桁を保つ）
    curve_pts, curve_ends = {}, {}
    for c in root.iter(q("GM_Curve")):
        pts = []
        for col in c.iter(q("GM_PointArray.column")):
            ind = col.find(f"{q('GM_Position.indirect')}/{q('GM_PointRef.point')}")
            if ind is not None:
                pts.append(ind.attrib["idref"])
            else:
                dp = col.find(q("GM_Position.direct"))
                key = f"_d{id(dp)}"
                gp[key] = (txt(dp, "X"), txt(dp, "Y"))
                pts.append(key)
        curve_ends[c.attrib["id"]] = pts
    for c in root.iter(q("GM_OrientableCurve")):
        prim = ref(c, "GM_OrientablePrimitive.primitive")
        curve_ends[c.attrib["id"]] = list(reversed(curve_ends[prim]))
    for k_, v in curve_ends.items():
        curve_pts[k_] = [(float(gp[p][0]), float(gp[p][1])) for p in v]

    ctx = dict(root=root, ids=ids, gp=gp, curve_pts=curve_pts, curve_ends=curve_ends)
    pages = []
    paper_tag = {"土地所在図-地積測量図": "用紙-土地所在図-地積測量図"}.get(kind, "用紙-土地所在図-地積測量図")
    for paper in root.findall(q(paper_tag)):
        pg = Page()
        if txt(paper, "飾りの表示有無", "true") == "true":
            frame(pg, root, paper)
        for v in paper:
            tg = v.tag.split("}")[1]
            if tg == "地図図形ビュー":
                map_view(pg, v, ctx)
            elif tg == "座標系ビュー":
                crs_view(pg, v, ctx)
            elif tg == "座標法ビュー":
                coord_table(pg, v, ctx)
            elif tg == "概測値表ビュー":
                gaisoku_table(pg, v, ctx)
            elif tg == "基本三角点等ビュー":
                control_table(pg, v, ctx)
            elif tg == "恒久的地物ビュー":
                kokyu_table(pg, v, ctx)
        pages.append(pg)
    return pages


# ---------------------------------------------------------------- ア 飾り部分（土地所在図-地積測量図、別11-150）
FRAME = (25, 10, 339, 237)          # 外枠：左25・右25・上20・下10 の余白
BAND_H = 14                         # 下段（作成者・申請人）の高さ


def field_text(pg, x0, y_top, w, h_avail, text, cols, rows, top_pad=0.6):
    """記入欄：全角 cols 文字 × rows 行の升目に左詰め・上詰めで書く"""
    ch = min(w / cols, (h_avail - top_pad) / rows) * 0.92
    pitch = (h_avail - top_pad) / rows
    for i, ln in enumerate(wrap_field(text, cols)[:rows]):
        pg.text(x0 + 0.5, y_top - top_pad - pitch * (i + 0.5), ln, ch, base="左中")


def frame(pg, root, paper):
    """飾り部分（別11-150 の様式。寸法は様式図と 400dpi の作図例で照合済み。mm、用紙左下原点）：
    外枠 x25〜339・y24〜237。下段の作成者欄 x25〜175・申請人欄 x189〜339 は外枠の下（y10〜24）に付き、
    間（x175〜189）の下辺は引かない。右上の地番行 x189〜281・y237〜247 は外枠の上、土地の所在行
    x189〜339・y227〜237 は枠内。図面タイトル x281〜339 は枠なし。中央の目印 x182（上下とも10mm）。
    各欄は 20｜94｜(二重線1)｜縮尺10｜1/分母26。縮尺欄は分母の記載がなくても左右とも描く。"""
    L, B, R, T = FRAME
    yb = B + BAND_H                                   # 24：外枠の下辺
    pg.line([(L, yb), (L, T), (R, T), (R, yb), (L, yb)], 0.5)
    cxm = L + 157
    pg.line([(cxm, T - 10), (cxm, T)], 0.3)
    pg.line([(cxm, yb), (cxm, yb + 10)], 0.3)

    # 右上：地番（枠の上）・土地の所在（枠内）
    bx = R - 150                                      # 189
    yt, ym, y2 = PAPER_H - 10, T, T - 10              # 247, 237, 227
    pg.line([(bx, ym), (bx, yt), (bx + 92, yt), (bx + 92, ym)], 0.3)
    pg.line([(bx, y2), (bx, ym)], 0.3)
    pg.line([(bx, y2), (R, y2)], 0.3)
    pg.line([(bx + 26, y2), (bx + 26, yt)], 0.2)
    _label(pg, bx, bx + 26, (ym + yt) / 2, "地番", 4.2)
    pg.text(bx + 13, (y2 + ym) / 2, "土地の所在", 4.2)
    field_text(pg, bx + 26, yt, 66, 10, txt(root, "地番"), 16, 2)
    field_text(pg, bx + 26, ym, 124, 10, txt(root, "土地の所在"), 30, 2)
    # 図面タイトル（表10）：枠なし。該当しない方に二重取消線
    tx0, tx1 = bx + 100.6, bx + 141.4                 # 289.6〜330.4
    shubetsu = txt(root, "図面種別")
    for row, (label, active) in enumerate((("土地所在図", shubetsu in ("土地所在図", "土地所在図-地積測量図")),
                                           ("地積測量図", shubetsu in ("地積測量図", "土地所在図-地積測量図")))):
        yc = yt - 2.4 - row * 4.6
        for i, ch in enumerate(label):
            pg.text(tx0 + 1.8 + i * (tx1 - tx0 - 3.6) / 4, yc, ch, 3.6)
        if not active:
            for d in (-0.5, 0.5):
                pg.line([(tx0, yc + d), (tx1, yc + d)], 0.2)

    # 下段：外枠の下に付く 作成者欄・申請人欄（各150×14）
    for x0, label, value, rows, slot in ((L, "作　成　者", txt(root, "作成者"), 2, "縮尺分母-左"),
                                         (L + 164, "申　請　人", txt(root, "申請人"), 3, "縮尺分母-右")):
        den = txt(paper, slot)
        pg.line([(x0, yb), (x0, B), (x0 + 150, B), (x0 + 150, yb)], 0.3)
        pg.line([(x0 + 20, B), (x0 + 20, yb)], 0.2)
        _label(pg, x0, x0 + 20, B + BAND_H / 2, label.replace("　", ""), 4.2)
        val_w = 94                                    # 様式（別11-150）：縮尺欄は左右とも常に設ける
        if rows == 2:
            field_text(pg, x0 + 20, yb, 94, 10, value, 22, 2)
            d = root.find(q("作成の年月日"))
            s = ymd(d, "作成") if d is not None else "　　　年　　月　　日作成"
            pg.text(x0 + 20 + val_w - 0.5, B + 2.0, f"（{s}）", 2.4, base="右中")
        else:
            field_text(pg, x0 + 20, yb, 94, 14, value, 22, 3)
        for dx in (114, 115, 124):
            pg.line([(x0 + dx, B), (x0 + dx, yb)], 0.2)
        pg.text(x0 + 119.5, B + BAND_H / 2, "縮尺", 3.6)
        sx = x0 + 124
        pg.text(sx + 4, yb - 2.8, "1", 3.4)
        pg.line([(sx + 3, B + 1.5), (sx + 9.5, yb - 2)], 0.25)
        if den:
            pg.text(sx + 9.5, B + 6.0, den, 3.0, base="左中")


def _label(pg, x0, x1, yc, s, h, pad=2.2):
    """見出しを欄の幅いっぱいに均等割り付け（出力例に合わせる）"""
    n = len(s)
    if n == 1:
        pg.text((x0 + x1) / 2, yc, s, h)
        return
    a, b = x0 + pad + h / 2, x1 - pad - h / 2
    for i, ch in enumerate(s):
        pg.text(a + (b - a) * i / (n - 1), yc, ch, h)


# ---------------------------------------------------------------- イ 地図図形ビュー
def map_view(pg, v, ctx):
    ids, gp, curve_pts = ctx["ids"], ctx["gp"], ctx["curve_pts"]
    S = float(txt(v, "縮尺分母"))
    rot_deg = float(txt(v, "回転角"))
    rot = math.radians(rot_deg)
    axis = txt(v, "右方向の軸")
    px, py = float(txt(v, "配置位置X座標")), float(txt(v, "配置位置Y座標"))
    box = (float(txt(v, "左下X座標")), float(txt(v, "左下Y座標")),
           float(txt(v, "右上X座標")), float(txt(v, "右上Y座標")))

    def T(p):   # 座標変換の方法 ①〜⑤
        x, y = (float(p[0]), float(p[1])) if axis == "X" else (float(p[1]), float(p[0]))
        x, y = x * 1000 / S + px, y * 1000 / S + py
        dx, dy = x - px, y - py
        return (px + dx * math.cos(rot) - dy * math.sin(rot), py + dx * math.sin(rot) + dy * math.cos(rot))

    def polyline(pts, w=0.3, dash=None):
        tp = [T(p) for p in pts]
        for a, b in zip(tp, tp[1:]):
            c = clip_seg(a, b, box)
            if c:
                pg.line(list(c), w, dash)

    def surf_curves(sid):
        return [g.attrib["idref"] for g in ids[sid].iter(q("GM_CompositeCurve.generator"))]

    def draw_curves(cids, w=0.3, dash=None):
        for cid in cids:
            polyline(curve_pts[cid], w, dash)

    def pt(gid):
        return T(gp[gid])

    for g in v.findall(q("複合図形グループ参照")):
        grp = ids[g.attrib["idref"]]
        if grp.tag == q("地図"):
            # （ア）地図の描画：筆・筆界点・基本三角点等・恒久的地物・一棟の建物・区分建物を出現順に
            for e in grp.find(q("主題属性")):
                tg = e.tag.split("}")[1]
                if tg in ("当該筆", "隣接筆等"):
                    s = ref(e, "面形状")
                    draw_curves(surf_curves(s) if s else [c.attrib["idref"] for c in e.findall(q("線形状"))])
                elif tg == "筆界点":
                    p = pt(ref(e, "形状"))
                    if inside(p, box):
                        marker(pg, *p, "筆界点")
                elif tg == "基本三角点等":
                    p = pt(ref(e, "形状"))
                    if inside(p, box):
                        marker(pg, *p, txt(e, "基本三角点等種別"))
                elif tg == "恒久的地物":
                    p = pt(ref(e, "形状"))
                    if inside(p, box):
                        marker(pg, *p, "恒久的地物")
                elif tg == "一棟の建物":
                    dash = DASH["実線"] if txt(e, "地上地下種別") == "地上" else DASH["二点鎖線"]
                    for r in [e.find(q("主たる建物形状"))] + e.findall(q("附属建物形状")):
                        draw_curves(surf_curves(r.attrib["idref"]), 0.3, dash)
                elif tg == "区分建物":
                    for r in [e.find(q("主たる建物形状"))] + e.findall(q("附属建物形状")):
                        draw_curves(surf_curves(r.attrib["idref"]))
                    ot = e.find(q("一棟の建物"))
                    dash = DASH["点線"] if txt(ot, "地上地下種別") == "地上" else DASH["二点鎖線"]
                    for r in [ot.find(q("主たる建物形状"))] + ot.findall(q("附属建物形状")):
                        draw_curves(surf_curves(r.attrib["idref"]), 0.3, dash)
                    fl = e.find(q("階の形状"))
                    if fl is not None:
                        draw_curves(surf_curves(fl.attrib["idref"]), 0.3, DASH["一点鎖線"])
        else:
            # （イ）図形の描画：出現順
            for e in grp:
                _figure(pg, e, ctx, T, S, rot_deg, box, polyline)
    # ビューの枠は描かない（仕様：範囲外を描かないだけ）。枠が必要なら折線図形で描く


def _figure(pg, e, ctx, T, S, view_rot, box, polyline):
    ids = ctx["ids"]
    tg = e.tag.split("}")[1]
    mm = 1000 / S    # 地上 1m → 用紙 mm

    def XY(xt, yt):
        return (txt(e, xt), txt(e, yt))

    if tg == "点マーカ図形":
        p = T(XY("配置点X座標", "配置点Y座標"))
        if inside(p, box):
            marker(pg, *p, txt(e, "マーカ種別"), float(txt(e, "倍率")))
    elif tg in ("折線図形", "矢印線図形"):
        xs = [c.text for c in e.findall(q("X座標"))]
        ys = [c.text for c in e.findall(q("Y座標"))]
        pts = list(zip(xs, ys))
        polyline(pts, 0.25, DASH.get(txt(e, "線種", "実線")))
        if tg == "矢印線図形":
            tp = [T(p) for p in pts]
            for flag, rate, a, b in (("始点側矢印有無フラグ", "始点側矢印配置倍率", tp[1], tp[0]),
                                     ("終点側矢印有無フラグ", "終点側矢印配置倍率", tp[-2], tp[-1])):
                if txt(e, flag) == "true" and inside(b, box):
                    k = float(txt(e, rate, "1"))
                    ang = math.atan2(b[1] - a[1], b[0] - a[0])
                    L, Wd = 7.5 * k, 2.5 * k / 2   # 矢印：長さ7.5mm、幅2.5mm（倍率で調整）
                    p1 = (b[0] - L * math.cos(ang) + Wd * math.sin(ang), b[1] - L * math.sin(ang) - Wd * math.cos(ang))
                    p2 = (b[0] - L * math.cos(ang) - Wd * math.sin(ang), b[1] - L * math.sin(ang) + Wd * math.cos(ang))
                    pg.poly([b, p1, p2], True)
    elif tg == "円図形":
        c = T(XY("中心X座標", "中心Y座標"))
        r = float(txt(e, "半径")) * mm
        _arc(pg, c, r, 0, 360, False, box)
    elif tg == "円弧図形":
        c = T(XY("中心X座標", "中心Y座標"))
        r = float(txt(e, "半径")) * mm
        _arc(pg, c, r, float(txt(e, "始角")) + view_rot, float(txt(e, "終角")) + view_rot,
             txt(e, "向きフラグ") == "true", box)
    elif tg == "ハッチング図形":
        fill = txt(e, "描画色") == "黒"
        cr = ref(e, "円図形")
        if cr:
            ce = ids[cr]
            c = T((txt(ce, "中心X座標"), txt(ce, "中心Y座標")))
            pg.items.append(("disc", c[0], c[1], float(txt(ce, "半径")) * mm, fill))
        else:
            pe = ids[ref(e, "ポリゴン図形")]
            pts = [T(p) for p in zip([c.text for c in pe.findall(q("X座標"))], [c.text for c in pe.findall(q("Y座標"))])]
            pg.items.append(("fill", pts, fill))
    elif tg == "イメージ図形":
        p = T(XY("左上X座標", "左上Y座標"))
        data = base64.b64decode(txt(e, "画像情報"))
        pg.items.append(("image", p[0], p[1], data))   # 幅・高さは画素数÷200dpi で決まる
    elif tg == "方位図形":
        p = T(XY("配置点X座標", "配置点Y座標"))
        north_arrow(pg, *p, float(txt(e, "回転角")), float(txt(e, "倍率")))   # 回転角はビューの回転の影響を受けない
    elif tg.endswith("文字図形"):
        p = T(XY("文字列配置基点X座標", "文字列配置基点Y座標"))
        if not inside(p, box):
            return
        h = float(txt(e, "文字高さ")) * mm          # 文字高さは地図図形座標系
        rot = float(txt(e, "文字列回転角")) + view_rot
        if tg == "文字図形":
            s = txt(e, "文字列")
        elif tg == "筆界点文字図形":
            s = txt(ids[ref(e, "筆界点参照")], "名称")
        elif tg == "点間距離文字図形":
            s = txt(ids[ref(e, "筆界線参照")], "点間距離")
        elif tg == "地番文字図形":
            f = ids[ref(e, "筆参照")]
            s = txt(f, "符号") + txt(f, "地番")
        elif tg == "基本三角点等文字図形":
            s = txt(ids[ref(e, "基本三角点等参照")], "名称")
        elif tg == "恒久的地物文字図形":
            s = txt(ids[ref(e, "恒久的地物参照")], "名称")
        else:
            return
        pg.text(p[0], p[1], s, h, rot, txt(e, "基点"), txt(e, "文字フォント", "ゴシック"))


def _arc(pg, c, r, a0, a1, clockwise, box):
    """円弧：水平右0度・反時計回り正。向きフラグ true は時計回りに結ぶ。"""
    if clockwise:
        a0, a1 = a1, a0
    sweep = (a1 - a0) % 360 or 360
    n = max(8, int(sweep / 4))
    pts = [(c[0] + r * math.cos(math.radians(a0 + sweep * i / n)),
            c[1] + r * math.sin(math.radians(a0 + sweep * i / n))) for i in range(n + 1)]
    for a, b in zip(pts, pts[1:]):
        s = clip_seg(a, b, box)
        if s:
            pg.line(list(s), 0.25)


# ---------------------------------------------------------------- 表の描画
def table(pg, x, top, widths, rows, h=4.0, outer=0.3):
    """rows: [[(文字列, 列数, 揃え)], ...]。揃え：左/中/右"""
    total = sum(widths)
    y = top
    for row in rows:
        ci, cx = 0, x
        for s, span, al in row:
            w = sum(widths[ci:ci + span])
            if al == "右":
                pg.text(cx + w - 0.8, y - h / 2, s, TH, base="右中")
            elif al == "左":
                pg.text(cx + 0.8, y - h / 2, s, TH, base="左中")
            elif al == "均":   # 見出し：字間を広げて中央
                _spread(pg, cx, y - h / 2, w, s)
            else:
                pg.text(cx + w / 2, y - h / 2, s, TH)
            cx += w
            ci += span
            if ci < len(widths):
                pg.line([(cx, y), (cx, y - h)], 0.15)
        y -= h
        pg.line([(x, y), (x + total, y)], 0.15)
    pg.rect(x, y, x + total, top, outer)
    return y


def _spread(pg, x, yc, w, s):
    n = len(s)
    if n == 1:
        pg.text(x + w / 2, yc, s, TH)
        return
    gap = min((w - 4) / (n - 1), TH * 2.2)
    start = x + w / 2 - gap * (n - 1) / 2
    for i, ch in enumerate(s):
        pg.text(start + gap * i, yc, ch, TH)


def C(s, span=1, al="中"):
    return (s, span, al)


# ---------------------------------------------------------------- ウ 座標系ビュー（78 = 27 + 51、行高4）
def crs_view(pg, v, ctx):
    mp = ctx["ids"][ref(v, "地図参照")]
    x, top = float(txt(v, "左上X座標")), float(txt(v, "左上Y座標"))
    rows = []
    sd = mp.find(q("測量年月日"))
    if sd is not None:
        rows.append([C("測量年月日", 1, "均"), C(ymd(sd), 1, "右")])
    crs = txt(mp, "座標系")
    if crs:
        if crs == "任意座標系":
            s = "任意"
        else:
            n = int(crs.replace("公共座標", "").replace("系", ""))
            s = ("\u3000" if n <= 10 else "") + ROMAN[n - 1] + "系"
    else:
        s = tabs(txt(mp, "座標系-任意入力"))
    rows.append([C("座標系", 1, "均"), C(s, 1, "右")])
    table(pg, x, top, [27, 51], rows)


# ---------------------------------------------------------------- エ（ア）座標法ビュー（147 = 30+21+21+18+21+15+21）
def coord_table(pg, v, ctx):
    root, ids, gp, curve_ends = ctx["root"], ctx["ids"], ctx["gp"], ctx["curve_ends"]
    tf = ids[ref(v, "当該筆参照")]
    x, top = float(txt(v, "左上X座標")), float(txt(v, "左上Y座標"))
    s, t = int(txt(v, "開始行点番号")), int(txt(v, "終了行点番号"))
    with_area = txt(v, "地積の記載の有無", "true") == "true"
    W = [30, 21, 21, 18, 21, 15, 21]
    xs = [x]
    for w in W:
        xs.append(xs[-1] + w)
    H = 4.0

    hp_by_gp = {ref(hp, "形状"): hp for hp in root.iter(q("筆界点"))}
    hl_by_curve = {ref(hl, "形状"): hl for hl in root.iter(q("筆界線"))}
    sid = ref(tf, "面形状")
    surf = ids[sid]
    # 点番号：外部境界の1番目の辺の始点＝1 … 最後の辺の終点（始点）も数える。内部境界はその後に続く
    seq = []
    for ringwrap in [surf.find(f".//{q('GM_SurfaceBoundary.exterior')}")] + surf.findall(f".//{q('GM_SurfaceBoundary.interior')}"):
        gens = [g.attrib["idref"] for g in ringwrap.iter(q("GM_CompositeCurve.generator"))]
        for cid in gens:
            seq.append((curve_ends[cid][0], hl_by_curve.get(cid)))
        seq.append((curve_ends[gens[0]][0], None))

    # ① 地番
    y = top
    pg.text(x + 15, y - H / 2, "地　　　　　番", TH)
    pg.text(x + 30.8, y - H / 2, txt(tf, "符号") + txt(tf, "地番"), TH, base="左中")
    pg.line([(x + 30, y), (x + 30, y - H)], 0.15)
    y -= H
    pg.line([(x, y), (xs[-1], y)], 0.15)
    heads = ["筆　界　点", "Ｘ座標（Ｘｎ）", "Ｙ座標（Ｙｎ）", "点間距離", "境界標種別", "座標値種別", "備　　考"]
    for i, hd in enumerate(heads):
        pg.text((xs[i] + xs[i + 1]) / 2, y - H / 2, hd, TH * (0.85 if len(hd) > 6 else 1))
    y -= H
    pg.line([(x, y), (xs[-1], y)], 0.15)
    body_top = y
    for i in range(s, t + 1):
        gid, hl = seq[i - 1]
        hp = hp_by_gp.get(gid)
        X, Y = gp[gid]
        yc = y - H / 2
        pg.text(xs[0] + W[0] / 2, yc, txt(hp, "名称"))
        pg.text(xs[2] - 0.8, yc, num(X), base="右中")
        pg.text(xs[3] - 0.8, yc, num(Y), base="右中")
        if hp is not None:
            pg.text((xs[4] + xs[5]) / 2, yc, txt(hp, "境界標種別") or "－")
            pg.text((xs[5] + xs[6]) / 2, yc, txt(hp, "座標値種別") or "－", TH * 0.9)
            pg.text(xs[6] + 0.8, yc, txt(hp, "備考"), base="左中")
        # ⑤ 点間距離：この点と次の点の行の間（半行ずらし）に書く。最後の辺の終点には書かない
        if hl is not None:
            pg.text(xs[4] - 0.8, y - H, num(txt(hl, "点間距離")), base="右中")
        y -= H
        # 点間距離列以外は行ごとに罫線、点間距離列は半行ずらした罫線
        pg.line([(x, y), (xs[3], y)], 0.15)
        pg.line([(xs[4], y), (xs[-1], y)], 0.15)
        if i < t:
            pg.line([(xs[3], y - H / 2), (xs[4], y - H / 2)], 0.15)
    pg.line([(xs[3], body_top - H / 2), (xs[4], body_top - H / 2)], 0.15)
    pg.line([(xs[3], y), (xs[4], y)], 0.15)
    for xi in xs[1:-1]:
        pg.line([(xi, top - H), (xi, y)], 0.15)
    if with_area:
        z = tf.find(q("座標法"))
        formula = {"直角座標法（横）": "2F=Σ{Xn(Yn+1 - Yn-1)}", "直角座標法（縦）": "2F=Σ{Yn(Xn+1 - Xn-1)}",
                   "倍横距法": "2F=Σ(Xn+1 - Xn)(Yn + Yn+1)", "倍縦距法": "2F=Σ(Yn+1 - Yn)(Xn + Xn+1)"}
        for lab, val, unit in (("計算方法", formula.get(txt(z, "計算方法"), ""), ""),
                               ("倍面積", num(txt(z, "倍面積")), ""),
                               ("面積（㎡）", num(txt(tf, "面積")), ""),
                               ("地積", num(txt(tf, "地積")), "㎡")):
            _spread(pg, x, y - H / 2, 30, lab) if lab != "面積（㎡）" else pg.text(x + 15, y - H / 2, "面　積（㎡）", TH)
            pg.text(xs[-1] - (4 if unit else 0.8), y - H / 2, val, base="右中")
            if unit:
                pg.text(xs[-1] - 0.6, y - H / 2, unit, TH, base="右中")
            pg.line([(x + 30, y), (x + 30, y - H)], 0.15)
            y -= H
            pg.line([(x, y), (xs[-1], y)], 0.15)
    pg.rect(x, y, xs[-1], top, 0.3)


# ---------------------------------------------------------------- エ（イ）概測値表ビュー（144 = 48×3）
def gaisoku_table(pg, v, ctx):
    tf = ctx["ids"][ref(v, "当該筆参照")]
    x, top = float(txt(v, "左上X座標")), float(txt(v, "左上Y座標"))
    g = tf.find(q("概測法"))
    reg = ""
    for t_ in ("登記記録上の面積-小数部7桁", "登記記録上の面積-小数部2桁", "登記記録上の面積-小数部0桁"):
        if txt(g, t_):
            reg = num(txt(g, t_))
    rows = [[C("地番", 1, "均"), C(txt(tf, "符号") + txt(tf, "地番"), 2, "左")],
            [C("登記記録上の面積（Ａ）"), C("合計面積（Ｂ）"), C("概測値（Ａ－Ｂ）")],
            [C(reg, 1, "右"), C(num(txt(g, "合計面積")), 1, "右"), C(num(txt(tf, "面積")), 1, "右")],
            [C(""), C("地積", 1, "均"), C(num(txt(tf, "地積")) + " ㎡", 1, "右")]]
    table(pg, x, top, [48, 48, 48], rows)


# ---------------------------------------------------------------- オ 基本三角点等ビュー（150 = 9+15+12+36+18+18+21+21）
def control_table(pg, v, ctx):
    gp = ctx["gp"]
    x, top = float(txt(v, "左上X座標")), float(txt(v, "左上Y座標"))
    rows = [[C("測量の基準", 3, "均"), C("既知点の名称及び座標値", 5, "均")],
            [C("測地系"), C("既知点"), C("座標変換"), C("点　　　　名"), C("Ｘ座標"), C("Ｙ座標"),
             C("標　　識"), C("備　　考")]]
    for r in v.findall(q("基本三角点等参照")):
        k = ctx["ids"][r.attrib["idref"]]
        X, Y = gp[ref(k, "形状")]
        kind = txt(k, "基本三角点等種別")
        rows.append([C(txt(k, "測地系")), C("電子基準点" if kind == "新電子基準点" else kind),
                     C(txt(k, "座標変換")), C(txt(k, "名称")), C(num(X), 1, "右"), C(num(Y), 1, "右"),
                     C(txt(k, "標識") or "－"), C(txt(k, "備考"), 1, "左")])
    table(pg, x, top, [9, 15, 12, 36, 18, 18, 21, 21], rows)


# ---------------------------------------------------------------- カ 恒久的地物ビュー（93 = 36+18+18+21）
def kokyu_table(pg, v, ctx):
    ids, gp = ctx["ids"], ctx["gp"]  # noqa: F841
    x, top = float(txt(v, "左上X座標")), float(txt(v, "左上Y座標"))
    rows = [[C("恒久的地物の座標値", 4, "均")],
            [C("点　　　　名"), C("Ｘ座標"), C("Ｙ座標"), C("標　　識")]]
    for r in v.findall(q("恒久的地物参照")):
        k = ids[r.attrib["idref"]]
        X, Y = gp[ref(k, "形状")]
        rows.append([C(txt(k, "名称")), C(num(X), 1, "右"), C(num(Y), 1, "右"), C(txt(k, "標識") or "－")])
    table(pg, x, top, [36, 18, 18, 21], rows)


# ---------------------------------------------------------------- PNG 出力
FONTS = {
    "ゴシック": ["C:/Windows/Fonts/msgothic.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"],
    "明朝": ["C:/Windows/Fonts/msmincho.ttc", "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
            "C:/Windows/Fonts/msgothic.ttc"],
}


def _dash_segments(pts, dash):
    """破線パターンを実線分の列に分解（mm）"""
    if not dash:
        return [pts]
    out, pat, i, rem, on = [], list(dash), 0, dash[0], True
    cur = [pts[0]]
    for a, b in zip(pts, pts[1:]):
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        pos = 0.0
        while L - pos > rem:
            pos += rem
            p = (a[0] + (b[0] - a[0]) * pos / L, a[1] + (b[1] - a[1]) * pos / L)
            if on:
                cur.append(p)
                out.append(cur)
            cur = [p]
            on = not on
            i = (i + 1) % len(pat)
            rem = pat[i]
        rem -= L - pos
        if on:
            cur.append(b)
        else:
            cur = [b]
    if on and len(cur) > 1:
        out.append(cur)
    return out


def to_png(pages, path_prefix, k=6):
    import io
    import os
    from PIL import Image, ImageDraw, ImageFont
    fpath = {f: next((p for p in c if os.path.exists(p)), None) for f, c in FONTS.items()}
    cache = {}

    def font(kind, px):
        px = max(6, int(round(px)))
        key = (kind, px)
        if key not in cache:
            p = fpath.get(kind) or fpath.get("ゴシック")
            cache[key] = ImageFont.truetype(p, px) if p else ImageFont.load_default()
        return cache[key]

    def P(x, y):
        return (x * k, (PAPER_H - y) * k)

    outs = []
    for n, pg in enumerate(pages, 1):
        img = Image.new("RGB", (PAPER_W * k, PAPER_H * k), "white")
        d = ImageDraw.Draw(img)
        for it in pg.items:
            t = it[0]
            if t == "line":
                for seg in _dash_segments(it[1], it[3]):
                    d.line([P(*p) for p in seg], fill="black", width=max(1, round(it[2] * k)))
            elif t == "circle":
                _, x, y, r, fill, w = it
                cx, cy = P(x, y)
                d.ellipse([cx - r * k, cy - r * k, cx + r * k, cy + r * k], outline="black",
                          fill="black" if fill else None, width=max(1, round(w * k)))
            elif t == "poly":
                d.polygon([P(*p) for p in it[1]], outline="black", fill="black" if it[2] else None,
                          width=max(1, round(it[3] * k)))
            elif t == "fill":
                d.polygon([P(*p) for p in it[1]], fill="black" if it[2] else "white")
            elif t == "disc":
                _, x, y, r, fill = it
                cx, cy = P(x, y)
                d.ellipse([cx - r * k, cy - r * k, cx + r * k, cy + r * k], fill="black" if fill else "white")
            elif t == "image":
                _, x, y, data = it
                im = Image.open(io.BytesIO(data)).convert("RGB")
                im = im.resize((max(1, round(im.width / 200 * 25.4 * k)), max(1, round(im.height / 200 * 25.4 * k))))
                img.paste(im, tuple(int(v) for v in P(x, y)))
            elif t == "text":
                _, x, y, s, h, rot, base, fk = it
                f = font(fk, h * k)
                for cx, cy, ch in layout_chars(x, y, s, h, rot, base):
                    px, py = P(cx, cy)
                    if abs(rot % 360) < 0.01:
                        d.text((px, py), ch, font=f, fill="black", anchor="mm")
                    else:
                        sz = int(h * k * 1.6) + 4
                        tmp = Image.new("L", (sz, sz), 0)
                        ImageDraw.Draw(tmp).text((sz / 2, sz / 2), ch, font=f, fill=255, anchor="mm")
                        tmp = tmp.rotate(rot, resample=Image.BICUBIC)
                        img.paste((0, 0, 0), (int(px - sz / 2), int(py - sz / 2)), tmp)
        out = f"{path_prefix}_{n}.png"
        img.save(out)
        outs.append(out)
    return outs
