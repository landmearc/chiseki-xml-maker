# -*- coding: utf-8 -*-
"""
地積測量図XML（法務省 図面XML／sokuryouzu#####.xml）生成コア

準拠：法務省「不動産登記規則第73条第1項の規定により法務大臣が定める土地所在図等の作成方式」
      および「電子申請における土地所在図等の作成方式 詳細資料」（図面XMLスキーマ ver1.0）

このモジュールは GUI に依存しない。入力データ（Project）から図面XMLを組み立て、
仕様書の追加ルール（XSDでは表現されていない「仕様」欄）をチェックする。
"""
from __future__ import annotations

import csv
import datetime as _dt
import io
import json
import math
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, asdict
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, InvalidOperation
from typing import Dict, List, Optional, Tuple

try:
    from . import labels as LB
except ImportError:          # スクリプトとして直接実行したとき
    import labels as LB  # type: ignore

NS = "http://www.moj.go.jp/MINJI/tizuzumen"
ET.register_namespace("", NS)

D = Decimal
Q3 = D("0.001")

# ---------------------------------------------------------------- 列挙値（スキーマどおり）
ZUMEN_SHUBETSU = ["地積測量図", "土地所在図-地積測量図"]
ZAHYOKEI = [f"公共座標{i}系" for i in range(1, 20)] + ["任意座標系"]
HYOSHIKI = ["石標", "コンクリート標", "金属標", "金属プレート標", "刻印標",
            "プラスチック標", "簡易", "その他"]
ZAHYOCHI_SHUBETSU = ["実測値", "計算", "その他"]
KIJUN_SHUBETSU = ["電子基準点", "三角点", "公共基準点", "図根三角点", "図根多角点",
                  "登記基準点", "新電子基準点", "補助基準点"]
KOKYU = "恒久的地物"          # 基準点表で恒久的地物を表す種別名（アプリ独自）
SOKUCHIKEI = ["世界", "日本"]
KEISAN_HOHO = ["直角座標法（横）", "直角座標法（縦）", "倍横距法", "倍縦距法"]
CHIMOKU_KUBUN = ["宅地・鉱泉地（1/100㎡未満切捨て）",
                 "その他の地目（10㎡超は1㎡未満切捨て）"]

# 現場でよく使う呼び名 → スキーマの境界標種別
MARK_ALIASES = [
    (r"(コンクリ|ｺﾝｸﾘ|ｺﾝ杭|コン杭|ＣＯ|^CO$)", "コンクリート標"),
    (r"(プレート|ﾌﾟﾚｰﾄ)", "金属プレート標"),
    (r"(金属|鋲|びょう|ﾋﾞｮｳ|ピン|ﾋﾟﾝ|真鍮|ステン|アルミ)", "金属標"),
    (r"(刻印|矢印|十字|ﾏｰｸ|マーク|ペイント)", "刻印標"),
    (r"(プラ|ﾌﾟﾗ|樹脂)", "プラスチック標"),
    (r"(石|御影)", "石標"),
    (r"(木杭|木|簡易|仮)", "簡易"),
]


def normalize_mark(text: str) -> Tuple[str, str]:
    """現場の呼び名を (境界標種別, 備考) に正規化する。
    既にスキーマの値ならそのまま。変換したときは元の呼び名を備考候補として返す（7文字まで）。"""
    t = (text or "").strip()
    if not t or t in ("-", "－", "なし", "無"):
        return "", ""
    if t in HYOSHIKI:
        return t, ""
    for pat, val in MARK_ALIASES:
        if re.search(pat, t):
            return val, t[:7]
    return "その他", t[:7]


def schema_mark(text: str) -> str:
    """XML に書く境界標種別・標識（スキーマの値に直す。金属鋲→金属標 など）"""
    return normalize_mark(text)[0] or "その他"


# ---------------------------------------------------------------- データモデル
@dataclass
class BoundaryPoint:
    name: str
    x: str              # 文字列で保持（Decimal 変換時に丸めない）
    y: str
    mark: str = ""      # 境界標種別（HYOSHIKI のいずれか、空なら省略）
    kind: str = "実測値"  # 座標値種別
    note: str = ""      # 備考（7文字まで）
    source: str = ""    # "auto" ＝ 隣接地の自動取得で作ったヒゲ方向点


@dataclass
class Parcel:
    chiban: str
    points: List[str]
    role: str = "当該"   # 当該 / 隣接
    fugou: str = ""     # 符号（①、(イ) など 4文字まで）
    closed: bool = True
    label_at: str = ""  # 地番の位置（点名、または "X,Y"）。空欄なら自動
    label_hint: str = ""  # 地図・図面から得た地番の位置（"X,Y"）。重なり解消では動かしてよい
    source: str = ""    # "auto:ファイル名" ＝ 隣接地の自動取得で作った筆
    label_text: str = ""  # 図面に書く文字（空欄なら符号＋地番）。例：道路、水路、1904-5 外
    auto_label: str = ""  # 自動取得したときの地番（手での修正を取得し直しても残すための鍵）


@dataclass
class ControlPoint:
    name: str
    x: str
    y: str
    kind: str = "公共基準点"   # KIJUN_SHUBETSU または 恒久的地物
    datum: str = "世界"
    transformed: str = "無"
    sign: str = ""            # 標識
    note: str = ""


@dataclass
class Header:
    zumen_shubetsu: str = "地積測量図"
    shozai: str = ""          # 土地の所在
    chiban: str = ""          # 地番（用紙の飾り欄）
    sakuseisha: str = ""      # 作成者（1行目 住所、2行目 資格・氏名。改行で区切る）
    shinseinin: str = ""      # 申請人（法人・複数人は改行で3行まで）
    shinseinin_center: bool = True   # 申請人が1行だけのときは3行の中段に書く（先頭に改行を入れる）
    sakusei_date: str = ""    # 作成の年月日 YYYY-MM-DD
    sokuryo_date: str = ""    # 測量年月日 YYYY-MM-DD
    zahyokei: str = "公共座標8系"
    zahyokei_free: str = ""   # 任意座標系の名称（15文字まで、空なら「任意座標系」）
    scale: int = 0            # 0 = 自動
    scale_slot: str = "右"     # 縮尺の記載欄（右/左）
    north_style: str = "標準"   # 方位マーク：標準（仕様の方位図形だけ）／飾り付き（方位図形に塗り・円を重ねる）
    kyuseki_pos: str = "1枚目"  # 求積表の位置：1枚目（左半分、B5綴込み様式）／2枚目（1枚目を図形に広く使う）
    map_rot: str = "0"          # 図形の回転：0（北が上）／自動（枠に大きく収まる向き）／角度（度、反時計回りが正）
    chimoku_kubun: str = CHIMOKU_KUBUN[0]
    dist_digits: int = 2      # 点間距離の小数桁
    keisan_hoho: str = "直角座標法（横）"
    include_controls_in_view: bool = False
    new_line_for_shared: bool = True   # 当該筆どうしで共有する筆界線を「新規」にする
    hige_mm: float = 7.0      # 隣接筆のヒゲ線の長さ（用紙上mm）。0 なら隣接筆を全体で描く
    chiban_style: str = "ハイフン"   # 図面上の地番の書き方：ハイフン（123-1）／番（123番1）
    label_mode: str = "自動"    # 注記の配置：自動（作るたびに重なりを解消）／手動（動かさない）
    label_min_h: float = 1.6  # 重なり解消で文字を小さくするときの下限（mm）
    leader_style: str = "下線＋矢印"   # 引出線の形：下線＋矢印（文字の下線から折れて対象へ、先に矢印）／直線
    leader_arrow: float = 0.3          # 引出線の矢印の配置倍率（1で長さ7.5mm・幅2.5mm）
    henkan_program: str = ""
    henkan_param: str = ""


@dataclass
class Project:
    header: Header = field(default_factory=Header)
    points: List[BoundaryPoint] = field(default_factory=list)
    parcels: List[Parcel] = field(default_factory=list)
    controls: List[ControlPoint] = field(default_factory=list)
    file_no: int = 1
    # 手で調整した注記：key → {du, dv（対象からの用紙上mm）, h, rot, base, leader}
    label_overrides: Dict[str, dict] = field(default_factory=dict)
    # 隣接地の取得に使ったファイル：[パス, "map"（登記所備付地図）／"drawing"（実測図）]
    neighbor_sources: List[List[str]] = field(default_factory=list)
    # 自動取得した隣接地への手での修正：取得時の地番 → {chiban, fugou, label_text} または {deleted: True}
    neighbor_edits: Dict[str, dict] = field(default_factory=dict)
    # 手で直したヒゲ線：key（隣接筆|筆界点|番号）→ {az: 方位角[度、北から時計回り] または None, mm: 長さ[用紙上mm] または None}
    hige_overrides: Dict[str, dict] = field(default_factory=dict)
    # 隣接地どうしの境の線（当該筆の辺に当てずに描く）：{owner: 隣接筆の地番, x, y: 辺上の起点（現地座標）,
    #   az: 方位角[度、北から時計回り], len_mm: 長さ[用紙mm], gap_mm: 辺から離す長さ[用紙mm], auto: 自動で取ったか}
    dividers: List[dict] = field(default_factory=list)

    # ---- 保存／読込
    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @staticmethod
    def from_json(text: str) -> "Project":
        d = json.loads(text)
        p = Project()
        p.header = Header(**d.get("header", {}))
        p.points = [BoundaryPoint(**x) for x in d.get("points", [])]
        p.parcels = [Parcel(**x) for x in d.get("parcels", [])]
        p.controls = [ControlPoint(**x) for x in d.get("controls", [])]
        p.file_no = d.get("file_no", 1)
        p.label_overrides = d.get("label_overrides", {})
        p.neighbor_sources = d.get("neighbor_sources", [])
        p.neighbor_edits = d.get("neighbor_edits", {})
        p.hige_overrides = d.get("hige_overrides", {})
        p.dividers = d.get("dividers", [])
        return p

    def point_map(self) -> Dict[str, BoundaryPoint]:
        return {p.name: p for p in self.points}


# ---------------------------------------------------------------- 入力ファイル
def _read_text(path: str) -> str:
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp932", "euc_jp"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("cp932", errors="replace")


def parse_sima(path: str):
    """SIMA（A01 座標／D00-B01-D99 画地）を読む。
    戻り値: (points: dict name->(x,y), parcels: list[(画地名=地番, [点名...], closed)])"""
    pts: Dict[str, Tuple[str, str]] = {}
    order: List[str] = []
    parcels = []
    cur = None
    for line in _read_text(path).splitlines():
        f = [s.strip() for s in line.split(",")]
        if not f or not f[0]:
            continue
        tag = f[0].upper()
        if tag == "A01" and len(f) >= 5:
            name = f[2] or f[1]
            pts[name] = (f[3], f[4])
            if name not in order:
                order.append(name)
        elif tag == "D00":
            label = f[2] if len(f) > 2 and f[2] else (f[1] if len(f) > 1 else "")
            closed = not (len(f) > 3 and f[3] == "2")
            cur = [label, [], closed]
        elif tag == "B01" and cur is not None:
            name = f[2] if len(f) > 2 and f[2] else f[1]
            cur[1].append(name)
        elif tag == "D99" and cur is not None:
            names = cur[1]
            if len(names) > 1 and names[0] == names[-1]:
                names = names[:-1]
            parcels.append((cur[0], names, cur[2]))
            cur = None
    return {k: pts[k] for k in order}, parcels


def parse_point_csv(path: str):
    """点名,X,Y[,境界標[,備考]] の CSV（見出し行は自動判定）"""
    rows = []
    for r in csv.reader(io.StringIO(_read_text(path))):
        r = [c.strip() for c in r]
        if len(r) < 3 or not r[0]:
            continue
        try:
            D(r[1]); D(r[2])
        except InvalidOperation:
            continue        # 見出し行など
        rows.append(r + [""] * (5 - len(r)))
    return rows


# ---------------------------------------------------------------- 計算
def dec3(v) -> Decimal:
    return D(str(v)).quantize(Q3, rounding=ROUND_HALF_UP)


def area2(xs: List[Decimal], ys: List[Decimal], method: str = "直角座標法（横）") -> Decimal:
    """倍面積（座標法）。xs, ys は閉じていない頂点列。符号は取り除く。"""
    n = len(xs)
    s = D(0)
    for i in range(n):
        xp, yp = xs[(i + 1) % n], ys[(i + 1) % n]
        xm, ym = xs[i - 1], ys[i - 1]
        if method == "直角座標法（横）":
            s += xs[i] * (yp - ym)
        elif method == "直角座標法（縦）":
            s += ys[i] * (xp - xm)
        elif method == "倍横距法":
            s += (xp - xs[i]) * (ys[i] + yp)
        else:  # 倍縦距法
            s += (yp - ys[i]) * (xs[i] + xp)
    return abs(s)


def chiseki_from_area(area: Decimal, kubun: str) -> Decimal:
    """不動産登記規則第100条の端数処理"""
    if kubun == CHIMOKU_KUBUN[1] and area > 10:
        return area.quantize(D("1"), rounding=ROUND_DOWN).quantize(D("0.01"))
    return area.quantize(D("0.01"), rounding=ROUND_DOWN)


def dist(p, q, digits: int) -> Decimal:
    dx = float(q[0] - p[0])
    dy = float(q[1] - p[1])
    v = D(repr(math.hypot(dx, dy)))
    return v.quantize(D(1).scaleb(-digits), rounding=ROUND_HALF_UP)


def to_wareki(iso: str):
    if not iso:
        return None
    y, m, d = (int(v) for v in iso.split("-"))
    date = _dt.date(y, m, d)
    if date >= _dt.date(2019, 5, 1):
        return ("令和", y - 2018, m, d)
    if date >= _dt.date(1989, 1, 8):
        return ("平成", y - 1988, m, d)
    return ("昭和", y - 1925, m, d)


def zen_len(s: str) -> float:
    """全角1・半角0.5 で数えた文字数（用紙の記入欄チェック用）"""
    n = 0.0
    for ch in s:
        n += 0.5 if ord(ch) < 0x80 or 0xFF61 <= ord(ch) <= 0xFF9F else 1.0
    return n


def wrap_field(text: str, width: int) -> List[str]:
    """描画仕様（３）ア：1行の文字数（全角換算）を超えたら改行、改行文字でも改行、タブは全角スペース"""
    lines = []
    for raw in text.replace("\t", "\u3000").replace("\r\n", "\n").split("\n"):
        cur, n = "", 0.0
        for ch in raw:
            w = zen_len(ch)
            if n + w > width:
                lines.append(cur)
                cur, n = "", 0.0
            cur += ch
            n += w
        lines.append(cur)
    return lines if text else []


def polygon_centroid(pts):
    a = cx = cy = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        c = x0 * y1 - x1 * y0
        a += c
        cx += (x0 + x1) * c
        cy += (y0 + y1) * c
    if abs(a) < 1e-12:
        return (sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n)
    return (cx / (3 * a), cy / (3 * a))


# ---------------------------------------------------------------- 用紙レイアウト（B4横 364×257mm）
# 描画仕様（３）ア 飾り部分（別11-150）：外枠 x25〜339・y10〜237。下段の作成者・申請人欄は y10〜24、
# 右上の地番・土地の所在欄は x189〜339・y227〜247（枠内に入るのは y227〜237）。中央の目印は x182。
FRAME_L, FRAME_R, FRAME_B, FRAME_T = 25, 339, 24, 237   # 図を置ける範囲（下端は作成者・申請人欄の上）
TOP_BLOCK = (189, 227, 339, 237)                        # 枠内に入り込む「土地の所在」行
CENTER_MARK_X = 182
LEFT_X = FRAME_L + 2                                    # 左半分（B5の2ページ目）：求積表など
LEFT_TOP = FRAME_T - 4
RIGHT_VIEW = (CENTER_MARK_X + 2, FRAME_B + 2, FRAME_R - 2, TOP_BLOCK[1] - 2)   # 右半分（1ページ目）：図形
ROW = 4                                                 # 表の行高（mm）
SCALES = [100, 150, 200, 250, 300, 400, 500, 600, 1000, 1500, 2000, 2500, 5000]


@dataclass
class Transform:
    scale: int
    px: int      # 配置位置X（用紙mm）
    py: int
    rot: float = 0.0   # 地図図形ビューの回転角（度、反時計回りが正。配置位置を中心に回す：描画仕様の座標変換⑤）

    def to_paper(self, x: float, y: float):     # 地図 X(北),Y(東) → 用紙 (右,上)
        du, dv = y * 1000 / self.scale, x * 1000 / self.scale
        if self.rot:
            a = math.radians(self.rot)
            du, dv = du * math.cos(a) - dv * math.sin(a), du * math.sin(a) + dv * math.cos(a)
        return (du + self.px, dv + self.py)

    def to_map(self, u: float, v: float):
        du, dv = u - self.px, v - self.py
        if self.rot:
            a = math.radians(-self.rot)
            du, dv = du * math.cos(a) - dv * math.sin(a), du * math.sin(a) + dv * math.cos(a)
        return (dv * self.scale / 1000, du * self.scale / 1000)


# ---------------------------------------------------------------- XML ヘルパ
def _q(tag: str) -> str:
    return f"{{{NS}}}{tag}"


def sub(parent, tag, text=None, **attrs):
    e = ET.SubElement(parent, _q(tag), {k: str(v) for k, v in attrs.items()})
    if text is not None:
        e.text = str(text)
    return e


def fmt3(v) -> str:
    return str(dec3(v))


def ang3(deg: float) -> str:
    v = D(repr(deg % 360)).quantize(Q3, rounding=ROUND_HALF_UP)
    if v >= 360:
        v = D(0)
    return str(v)


# ---------------------------------------------------------------- チェック
class Issue:
    def __init__(self, level: str, msg: str):
        self.level, self.msg = level, msg

    def __repr__(self):
        return f"[{self.level}] {self.msg}"


def check_project(pj: Project) -> List[Issue]:
    out: List[Issue] = []
    h = pj.header
    pm = pj.point_map()
    names = [p.name for p in pj.points]
    for n in set(x for x in names if names.count(x) > 1):
        out.append(Issue("エラー", f"筆界点名が重複しています：{n}"))
    for p in pj.points:
        if len(p.name) > 10:
            out.append(Issue("エラー", f"筆界点名は10文字以内：{p.name}"))
        if len(p.note) > 7:
            out.append(Issue("エラー", f"筆界点 {p.name} の備考は7文字以内"))
        try:
            for v in (p.x, p.y):
                if abs(D(v)) > D("999999.999"):
                    out.append(Issue("エラー", f"筆界点 {p.name} の座標が範囲外"))
        except InvalidOperation:
            out.append(Issue("エラー", f"筆界点 {p.name} の座標が数値ではありません"))
    targets = [pc for pc in pj.parcels if pc.role == "当該"]
    if not targets:
        out.append(Issue("エラー", "当該筆（求積する筆）がありません"))
    for pc in pj.parcels:
        lab = pc.fugou + pc.chiban
        if not (pc.chiban or pc.fugou or (pc.role == "隣接" and pc.label_text.strip())):
            out.append(Issue("エラー", "地番も符号もない筆があります"))
        if pc.role == "隣接" and len(pc.label_text.strip()) > 28:
            out.append(Issue("エラー", f"図面に書く文字は28文字以内：{pc.label_text}"))
        if len(pc.chiban) > 28:
            out.append(Issue("エラー", f"地番は28文字以内：{pc.chiban}"))
        if len(pc.fugou) > 4:
            out.append(Issue("エラー", f"符号は4文字以内：{pc.fugou}"))
        miss = [n for n in pc.points if n and n not in pm]
        if miss:
            out.append(Issue("エラー", f"筆 {lab}：座標がない点 {', '.join(miss)}"))
            continue
        need = 3 if (pc.role == "当該" or pc.closed) else 2
        if pc.role == "当該" and "" in pc.points:
            out.append(Issue("エラー", f"筆 {lab}：当該筆の点の並びに区切りは使えません"))
            continue
        if len([n for n in pc.points if n]) < need:
            out.append(Issue("エラー", f"筆 {lab}：点が{need}点未満"))
            continue
        ring = pc.points + ([pc.points[0]] if (pc.role == "当該" or pc.closed) else [])
        for a, b in zip(ring, ring[1:]):
            if not a or not b:
                continue
            if a == b or (pm[a].x == pm[b].x and pm[a].y == pm[b].y):
                out.append(Issue("エラー", f"筆 {lab}：連続する同一点 {a}-{b}"))
        if pc.role == "当該" and _self_intersects([(float(pm[n].x), float(pm[n].y)) for n in pc.points]):
            out.append(Issue("警告", f"筆 {lab}：筆界線が交差しています（点の順序を確認）"))
    for pc in pj.parcels:
        if pc.label_at and _parse_label_at(pc.label_at, pm) is None:
            out.append(Issue("警告", f"筆 {pc.fugou + pc.chiban}：地番の位置「{pc.label_at}」を解釈できないため自動配置します"))
    for c in pj.controls:
        if len(c.name) > 12:
            out.append(Issue("エラー", f"基準点名は12文字以内：{c.name}"))
        if c.kind not in KIJUN_SHUBETSU + [KOKYU]:
            out.append(Issue("エラー", f"基準点 {c.name} の種別「{c.kind}」はスキーマにない値"))
        if len(c.note) > 7:
            out.append(Issue("エラー", f"基準点 {c.name} の備考は7文字以内"))
    # スキーマにない境界標・標識の呼び名は変換して書く（知らせるだけ）
    for bp in pj.points:
        if bp.mark and bp.mark not in HYOSHIKI:
            out.append(Issue("情報", f"筆界点 {bp.name} の境界標「{bp.mark}」は「{schema_mark(bp.mark)}」として書きます"))
    for c in pj.controls:
        if c.sign and c.sign not in HYOSHIKI:
            out.append(Issue("情報", f"{'恒久的地物' if c.kind == KOKYU else '基準点'} {c.name} の標識「{c.sign}」は"
                                    f"「{schema_mark(c.sign)}」として書きます"))
    # 用紙の記入欄（描画仕様：地番16字×2行、所在30字×2行、作成者22字×2行、申請人22字×3行）
    if h.chiban and chiban_field_text(h.chiban) != h.chiban.strip():
        out.append(Issue("情報", f"地番が記入欄（全角16字×2行）に収まらないため「{chiban_field_text(h.chiban)}」と書きます"))
    for label, val, width, rows in (("地番", chiban_field_text(h.chiban), 16, 2), ("土地の所在", h.shozai, 30, 2),
                                    ("作成者", h.sakuseisha, 22, 2), ("申請人", h.shinseinin, 22, 3)):
        n = len(wrap_field(val, width))
        if n > rows:
            out.append(Issue("エラー", f"{label}が記入欄（全角{width}字×{rows}行）に収まりません（{n}行）"))
        if not val:
            out.append(Issue("警告", f"{label}が空欄です"))
    if h.sakuseisha and len([ln for ln in h.sakuseisha.split("\n") if ln.strip()]) < 2:
        out.append(Issue("警告", "作成者に住所がありません（1行目に事務所の住所、2行目に資格と氏名）"))
    if h.zahyokei == "任意座標系" and len(h.zahyokei_free) > 15:
        out.append(Issue("エラー", "任意座標系の名称は15文字以内"))
    if not h.sokuryo_date:
        out.append(Issue("警告", "測量年月日が空欄です（座標系ビューに表示されません）"))
    if not pj.controls:
        out.append(Issue("警告", "基準点（既知点）がありません。地積測量図には測量の基準とした点の記載が必要です"))
    return out


def _self_intersects(pts) -> bool:
    n = len(pts)

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    for i in range(n):
        a1, a2 = pts[i], pts[(i + 1) % n]
        for j in range(i + 1, n):
            if abs(i - j) <= 1 or (i == 0 and j == n - 1):
                continue
            b1, b2 = pts[j], pts[(j + 1) % n]
            d1, d2 = cross(b1, b2, a1), cross(b1, b2, a2)
            d3, d4 = cross(a1, a2, b1), cross(a1, a2, b2)
            if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 * d2 != 0 and d3 * d4 != 0:
                return True
    return False


# ---------------------------------------------------------------- 生成
@dataclass
class BuildResult:
    xml_bytes: bytes
    filename: str
    issues: List[Issue]
    areas: List[Tuple[str, Decimal, Decimal, Decimal]]   # (筆, 倍面積, 面積, 地積)
    scale: int
    labels: list = field(default_factory=list)   # 用紙上の注記（GUI の選択・ドラッグ用）
    hige: list = field(default_factory=list)     # 用紙上のヒゲ線（GUI で先端をつかんで直す用）
    rot: float = 0.0                              # 図形の回転角（度、反時計回り）
    tf: tuple = ()                                # (縮尺分母, 配置位置X, 配置位置Y, 回転角)：GUI で用紙→現地の換算に使う
    dividers: list = field(default_factory=list)  # 用紙上の隣接地の境の線（GUI 用）
    moved: int = 0                                # 重なり解消で動かした数


# 方位図形（別11-66）の局所座標：基点＝上の横棒と軸の交点、上が北。軸 -10〜+10、横棒 y=0 と y=-5（左右5mm）
NORTH_BOX = {"標準": [(-5.5, -10.5), (5.5, -10.5), (5.5, 13.5), (-5.5, 13.5)],
             "飾り付き": [(-9.2, -14.2), (9.2, -14.2), (9.2, 13.5), (-9.2, 13.5)]}   # 倍率1の外形


def north_box(x, y, m, style, rot=0.0):
    """方位図形（回した後）を囲む用紙上の長方形"""
    a = math.radians(rot)
    pts = [(x + (bx * math.cos(a) - by * math.sin(a)) * m, y + (bx * math.sin(a) + by * math.cos(a)) * m)
           for bx, by in NORTH_BOX.get(style, NORTH_BOX["標準"])]
    x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts)
    x1, y1 = max(p[0] for p in pts), max(p[1] for p in pts)
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def north_place(view, style, rot=0.0):
    """方位図形の基点（用紙mm）と倍率。回したときは、回した外形が右上の隅に収まるように置く"""
    m = 0.9 if style == "飾り付き" else 1.0      # 標準は仕様の表示例どおり倍率1（全高23mm）
    if not rot:
        return (view[2] - 9.5, view[3] - 13.0, m) if style == "飾り付き" else (view[2] - 7.0, view[3] - 14.0, m)
    b = north_box(0.0, 0.0, m, style, rot)
    return view[2] - 1.5 - b[1][0], view[3] - 1.5 - b[2][1], m


def _north_decor(grp, tf, x, y, m, mm, before):
    """仕様の方位図形はそのまま描き、その下に塗り（矢じりの黒白）、上に円と中心点を重ねる。
    使うのは折線図形・円図形・ハッチング図形だけ（どれも仕様の汎用図形）。"""
    def M(dx, dy):
        a = math.radians(tf.rot)          # 方位図形と同じだけ回す
        rx, ry = dx * math.cos(a) - dy * math.sin(a), dx * math.sin(a) + dy * math.cos(a)
        return tf.to_map(x + rx * m, y + ry * m)

    def poly(pts, pid, line=True):
        e = sub(grp, "折線図形", id=pid)
        sub(e, "線種", "実線")
        sub(e, "頂点数", len(pts))
        mp = [M(*p) for p in pts]
        for p in mp:
            sub(e, "X座標", fmt3(p[0]))
        for p in mp:
            sub(e, "Y座標", fmt3(p[1]))
        return e

    def circle(cx, cy, r, cid):
        c = sub(grp, "円図形", id=cid)
        mx, my = M(cx, cy)
        sub(c, "中心X座標", fmt3(mx))
        sub(c, "中心Y座標", fmt3(my))
        sub(c, "半径", fmt3(r * m * mm))
        return c

    def hatch(color, kind, ref_id):
        e = sub(grp, "ハッチング図形")
        sub(e, "描画色", color)
        sub(e, kind, idref=ref_id)

    R = 5 * math.sqrt(2)          # 矢じりの底の両端 (±5, 0) を通る円（中心は横棒の中央 (0, -5)）
    if before:
        circle(0, -5, R, "NAC1")                       # 円の中を白く（下の線を隠す）
        hatch("白", "円図形", "NAC1")
        poly([(0, 10), (-5, 0), (0, 0), (0, 10)], "NAP1")  # 左の矢じり（黒塗り）
        hatch("黒", "ポリゴン図形", "NAP1")
    else:
        circle(0, -5, R + 0.6, "NAC2")                 # 外側の細い二重円
        circle(0, -5, 0.7, "NAC3")                     # 中心の黒い点
        hatch("黒", "円図形", "NAC3")
        for i, (a0, a1) in enumerate((((R + 0.6, -5), (R + 2.0, -5)), ((-R - 0.6, -5), (-R - 2.0, -5)),
                                      ((0, -5 - R - 0.6), (0, -5 - R - 2.0)))):   # 東・西・南の目盛
            poly([a0, a1], f"NAT{i + 1}")


def _auto_rotation(edge_pairs, P, pages, choose, fits, fixed_scale, overflow=None) -> float:
    """図形を枠に大きく収める回転角（度、反時計回り）。候補は 0°、外周の辺を水平・垂直にする角度（長い辺から）、
    5°刻み。縮尺が大きくなる（縮尺分母が小さい）角度を選び、同じなら 0° → 長い辺をそろえる角度 → 小さい角度の順"""
    cands: List[Tuple[float, int]] = [(0.0, 0)]
    edges = []
    for a, b in edge_pairs:
        (xa, ya), (xb, yb) = P[a], P[b]
        L = math.hypot(float(xb - xa), float(yb - ya))
        ang = math.degrees(math.atan2(float(xb - xa), float(yb - ya)))   # 用紙の右向きから測った辺の向き
        edges.append((L, ang))
    edges.sort(reverse=True)
    for k, (L, ang) in enumerate(edges[:12]):
        for t in (-ang, 90 - ang):          # その辺を水平に／垂直にする
            t = ((t + 90) % 180) - 90       # -90〜90 に（上下逆さまにしない）
            cands.append((round(t, 3), 1 + k))
    for t in range(-85, 90, 5):
        cands.append((float(t), 100))
    best = None
    for t, pri in cands:
        view, sc, _ = choose(pages, t)
        if fixed_scale and not fits(view, fixed_scale, t):
            continue
        key = (sc if not fixed_scale else 0, pri, abs(t))
        if best is None or key < best[0]:
            best = (key, t)
    if best is None and overflow is not None:     # どの向きでも収まらない：いちばんはみ出しの少ない向き
        return min(cands, key=lambda c: (round(overflow(pages, c[0]), 3), c[1], abs(c[0])))[0]
    return best[1] if best else 0.0


def hige_key(pc, start: str, idx: int) -> str:
    return f"{pc.fugou}{pc.chiban}|{start}|{idx}"


def build_xml(pj: Project, resolve: str = "", place: Optional[Tuple[str, bool]] = None) -> BuildResult:
    """resolve: "" ＝ 配置モードに従う／"store" ＝ 重なっている注記だけ動かし、その位置を pj に保存する
    place: (注記の key, 引出線を付けるか) ＝ その注記を空いている所へ置き直し、位置を pj に保存する"""
    issues = check_project(pj)
    if any(i.level == "エラー" for i in issues):
        return BuildResult(b"", "", issues, [], 0)

    h = pj.header
    pm = pj.point_map()
    P = {p.name: (dec3(p.x), dec3(p.y)) for p in pj.points}
    targets = [pc for pc in pj.parcels if pc.role == "当該"]
    neighbors = [pc for pc in pj.parcels if pc.role != "当該"]

    def ring_edges(pc: Parcel):
        pts = pc.points
        closed = (pc.role == "当該" or pc.closed) and "" not in pts
        rng = range(len(pts)) if closed else range(len(pts) - 1)
        return [(pts[i], pts[(i + 1) % len(pts)]) for i in rng if pts[i] and pts[(i + 1) % len(pts)]]

    target_pt_names = []
    for pc in targets:
        for n in pc.points:
            if n not in target_pt_names:
                target_pt_names.append(n)
    tset = set(target_pt_names)
    all_tp = [(float(P[n][0]), float(P[n][1])) for n in target_pt_names]
    gcx, gcy = polygon_centroid(all_tp) if len(all_tp) >= 3 else all_tp[0]

    # ---------- 用紙の割付け：B4の右半分＝B5の1ページ目（図形）、左半分＝2ページ目（求積表など）
    ctrl_pts = [c for c in pj.controls if c.kind != KOKYU]
    kokyu_pts = [c for c in pj.controls if c.kind == KOKYU]
    parcel_ids = [f"TF{i + 1}" for i in range(len(targets))]
    table_rows = [(parcel_ids[i], len(pc.points) + 1) for i, pc in enumerate(targets)]
    crs_rows = 2 if h.sokuryo_date else 1
    second = h.kyuseki_pos == "2枚目"
    left_pages = _layout_left(table_rows, crs_rows, len(ctrl_pts), len(kokyu_pts), tables_on_second=second)

    # ---------- 縮尺と地図図形ビュー
    fit_pts = [P[n] for n in target_pt_names]
    if h.include_controls_in_view:
        fit_pts += [(dec3(c.x), dec3(c.y)) for c in pj.controls]
    xs = [float(p[0]) for p in fit_pts]
    ys = [float(p[1]) for p in fit_pts]
    margin = 28  # 点名・距離・隣接地番の文字分（mm）
    _ext_cache: Dict[float, Tuple[float, float, float, float]] = {}

    def extent(theta):
        """図形を theta 度（反時計回り）回したときの幅・高さ（m）と、外接長方形の中心（回した座標、m）"""
        if theta not in _ext_cache:
            a = math.radians(theta)
            us = [y_ * math.cos(a) - x_ * math.sin(a) for x_, y_ in zip(xs, ys)]
            vs = [y_ * math.sin(a) + x_ * math.cos(a) for x_, y_ in zip(xs, ys)]
            _ext_cache[theta] = (max(us) - min(us), max(vs) - min(vs), (max(us) + min(us)) / 2, (max(vs) + min(vs)) / 2)
        return _ext_cache[theta]

    rot_deg = 0.0

    def fits(view, s, theta=None):
        w_, h_, _, _ = extent(rot_deg if theta is None else theta)
        return w_ * 1000 / s + margin <= view[2] - view[0] and h_ * 1000 / s + margin <= view[3] - view[1]

    def best(view, theta=None):
        if view is None:
            return None
        for s in [v for v in SCALES if v >= 250]:   # 規則77条4項：原則 1/250
            if fits(view, s, theta):
                return s
        return None

    def choose(pages, theta=None):
        view_a = RIGHT_VIEW
        if not pages[0]["items"]:            # 1枚目に表が無い：枠の中すべて
            view_b = (LEFT_X, FRAME_B + 2, FRAME_R - 2, TOP_BLOCK[1] - 2)
        else:
            lb = pages[0]["bottom"] - 3      # 左の表の下から右端まで（折り目をまたぐ）
            view_b = (LEFT_X, FRAME_B + 2, FRAME_R - 2, min(TOP_BLOCK[1] - 2, lb)) if lb - (FRAME_B + 2) >= 60 else None
        if h.scale:
            sc = h.scale
            v = view_a if fits(view_a, sc, theta) or not (view_b and fits(view_b, sc, theta)) else view_b
            return v, sc, view_b
        sa, sb = best(view_a, theta), best(view_b, theta)
        if sa is not None and (sa == 250 or sb is None or sa <= sb):
            return view_a, sa, view_b
        if sb is not None:
            return view_b, sb, view_b
        return view_a, SCALES[-1], view_b

    def overflow(pages, theta):
        """その向きで、使えるビューに対して図形がどれだけはみ出すか（1以下なら収まる）"""
        v, sc, vb = choose(pages, theta)
        w_, h_, _, _ = extent(theta)
        return min(max((w_ * 1000 / sc + margin) / (vv[2] - vv[0]), (h_ * 1000 / sc + margin) / (vv[3] - vv[1]))
                   for vv in (v, vb) if vv)

    # 図形の回転
    mr = (h.map_rot or "0").strip()
    edge_pairs = [e for pc in targets for e in ring_edges(pc)]
    if mr == "自動":
        rot_deg = _auto_rotation(edge_pairs, P, left_pages, choose, fits, h.scale, overflow)
        if second and h.scale and overflow(left_pages, rot_deg) > 1.0:
            # 2枚目にしても収まらない：座標系・既知点の表も2枚目に回して、1枚目を図形だけにする
            alt = _layout_left(table_rows, crs_rows, len(ctrl_pts), len(kokyu_pts), all_on_second=True)
            t2 = _auto_rotation(edge_pairs, P, alt, choose, fits, h.scale, overflow)
            if overflow(alt, t2) < overflow(left_pages, rot_deg):
                left_pages, rot_deg = alt, t2
                issues.append(Issue("情報", "図形を大きく描くため、座標系・既知点の表も2枚目にしました（1枚目は図形だけ）"))
        if rot_deg:
            issues.append(Issue("情報", f"図形を {rot_deg:.1f}° 回して枠に収めました（方位図形も同じだけ回ります）"))
    else:
        try:
            rot_deg = float(mr) % 360
        except ValueError:
            issues.append(Issue("警告", f"図形の回転「{mr}」が数値ではないため 0° にしました"))
            rot_deg = 0.0
    rot_deg = round(rot_deg, 3) % 360

    view, scale, view_b = choose(left_pages)
    if not second and (scale > 250 or not fits(view, scale)):
        # 求積表を2枚目にしたら大きくできるか（知らせるだけ）
        alt_pages = _layout_left(table_rows, crs_rows, len(ctrl_pts), len(kokyu_pts), tables_on_second=True)
        if h.scale:
            alt_v = choose(alt_pages)[0]
            if fits(alt_v, h.scale) and not fits(view, h.scale):
                issues.append(Issue("情報", f"求積表を2枚目にすると縮尺1/{h.scale}で枠に収まります（基本情報タブ「求積表の位置」）"))
        else:
            alt_s = choose(alt_pages)[1]
            if alt_s < scale:
                issues.append(Issue("情報", f"求積表を2枚目にすると縮尺1/{alt_s}で描けます（今は1/{scale}。基本情報タブ「求積表の位置」）"))
    if view is view_b and not second:
        issues.append(Issue("情報", "図形が右半分に収まらないため、地図図形ビューを左の表の下まで広げました（折り目をまたぎます）"))
    vw, vh = view[2] - view[0], view[3] - view[1]
    ew, eh, ecu, ecv = extent(rot_deg)
    if ew * 1000 / scale > vw or eh * 1000 / scale > vh:
        issues.append(Issue("警告", f"縮尺1/{scale}では図形が地図図形ビューからはみ出します"))
    vcx, vcy = (view[0] + view[2]) / 2, (view[1] + view[3]) / 2
    tf = Transform(scale, round(vcx - ecu * 1000 / scale), round(vcy - ecv * 1000 / scale), rot_deg)
    mm = scale / 1000.0   # 用紙1mm = 地上 mm[m]

    # ---------- 隣接筆：ヒゲ線（当該筆の筆界点から隣接筆の筆界線を短く描く）
    target_edges = {frozenset(e) for pc in targets for e in ring_edges(pc)}
    nb_plan = []          # (mode, edges[(a,b)], shared[(a,b)], hige[(a,b)])
    hige_info = []        # (key, 始点, 先端, 既定の方位角, 既定の長さmm, 手で直したか)
    for pc in neighbors:
        if h.hige_mm <= 0:
            nb_plan.append(("full", ring_edges(pc), [], []))
            continue
        edges, shared, hige = [], [], []
        n_at: Dict[str, int] = {}
        for a, b in ring_edges(pc):
            if frozenset((a, b)) in target_edges:
                edges.append((a, b))
                shared.append((a, b))
            elif a in tset or b in tset:
                s_, o_ = (a, b) if a in tset else (b, a)
                k_ = hige_key(pc, s_, n_at.get(s_, 0))
                n_at[s_] = n_at.get(s_, 0) + 1
                ov = pj.hige_overrides.get(k_) or {}
                L = float(ov.get("mm") or h.hige_mm) * mm
                dx = float(P[o_][0] - P[s_][0])
                dy = float(P[o_][1] - P[s_][1])
                d = math.hypot(dx, dy) or 1.0
                az0 = math.degrees(math.atan2(dy, dx)) % 360
                if ov.get("az") is not None:         # 向きを手で直したヒゲ線
                    t_ = math.radians(float(ov["az"]))
                    dx, dy, d = math.cos(t_), math.sin(t_), 1.0
                if d <= L and not ov:
                    end = o_
                else:
                    end = f"{s_}→{o_}#{n_at[s_]}"
                    P[end] = (dec3(float(P[s_][0]) + dx / d * L), dec3(float(P[s_][1]) + dy / d * L))
                edges.append((s_, end))
                hige.append((s_, end))
                hige_info.append((k_, s_, end, az0, h.hige_mm, bool(ov)))
        if not edges:
            issues.append(Issue("警告", f"隣接筆 {pc.fugou + pc.chiban} は当該筆に接していないため描きません"))
        nb_plan.append(("hige", edges, shared, hige))

    # 隣接地どうしの境の線：辺から gap_mm 離した所から len_mm（どちらも用紙上）。当該筆の辺には当てない
    div_info = []
    for k_, dv in enumerate(pj.dividers):
        j_ = next((j for j, pc in enumerate(neighbors)
                   if dv.get("owner") in (pc.chiban, pc.auto_label, nb_chiban_text(pc, h.chiban_style))), None)
        if j_ is None:
            issues.append(Issue("警告", f"隣接地の境の線：隣接地「{dv.get('owner')}」が無いため描きません"))
            continue
        t_ = math.radians(float(dv.get("az", 0.0)))
        ux_, uy_ = math.cos(t_), math.sin(t_)
        g_ = float(dv.get("gap_mm", 1.0)) * mm
        L_ = float(dv.get("len_mm", h.hige_mm or 7.0)) * mm
        x0_, y0_ = float(dv["x"]), float(dv["y"])
        na_, nb2_ = f"~境{k_ + 1}a", f"~境{k_ + 1}b"
        P[na_] = (dec3(x0_ + ux_ * g_), dec3(y0_ + uy_ * g_))
        P[nb2_] = (dec3(x0_ + ux_ * (g_ + L_)), dec3(y0_ + uy_ * (g_ + L_)))
        nb_plan[j_][1].append((na_, nb2_))
        div_info.append((k_, na_, nb2_))
    # ---------- トポロジ：点・線・面
    used_pts: List[str] = list(target_pt_names)
    for mode, edges, _, _ in nb_plan:
        for e in edges:
            for n in e:
                if n not in used_pts:
                    used_pts.append(n)
    gp_id = {n: f"GP{i + 1}" for i, n in enumerate(used_pts)}

    curves: Dict[Tuple[str, str], str] = {}     # (始点,終点) → GM_Curve id（正の向き）
    orient: Dict[Tuple[str, str], str] = {}     # 実際に使う向きごとの GM_OrientableCurve id
    curve_order: List[Tuple[str, str, str, str]] = []  # (id, kind '+'/'-', a, b)

    def use_edge(a: str, b: str) -> str:
        if (a, b) in orient:
            return orient[(a, b)]
        if (a, b) in curves:
            orient[(a, b)] = curves[(a, b)]
            return orient[(a, b)]
        if (b, a) in curves:                       # 逆向き → 負の GM_OrientableCurve
            oid = f"OC{len(curve_order) + 1}"
            curve_order.append((oid, "-", a, b))
            orient[(a, b)] = oid
            return oid
        cid = f"GC{len(curve_order) + 1}"
        curve_order.append((cid, "+", a, b))
        curves[(a, b)] = cid
        orient[(a, b)] = cid
        return cid

    parcel_edges = []
    for pc in targets:
        parcel_edges.append([use_edge(a, b) for a, b in ring_edges(pc)])
    for mode, edges, _, _ in nb_plan:
        parcel_edges.append([use_edge(a, b) for a, b in edges])

    # 筆界線：当該筆が使う向き付き曲線ごとに1つ（仕様①：唯一の筆界線）
    target_edge_use: Dict[frozenset, int] = {}
    for pc in targets:
        for a, b in ring_edges(pc):
            k = frozenset((a, b))
            target_edge_use[k] = target_edge_use.get(k, 0) + 1
    hl_for_orient: Dict[str, Tuple[str, str, str]] = {}   # orient id → (筆界線id, a, b)
    hl_list = []
    for pc in targets:
        for a, b in ring_edges(pc):
            oid = orient[(a, b)]
            if oid in hl_for_orient:
                continue
            hid = f"HL{len(hl_list) + 1}"
            d = dist(P[a], P[b], h.dist_digits)
            shared = target_edge_use[frozenset((a, b))] > 1
            kind = ("新規" if shared else "既存") if (h.new_line_for_shared and len(targets) > 1) else None
            hl_for_orient[oid] = (hid, a, b)
            hl_list.append((hid, oid, d, kind, a, b))

    hp_id = {n: f"HP{i + 1}" for i, n in enumerate(target_pt_names)}

    # ---------- 求積
    areas = []
    for i, pc in enumerate(targets):
        xs = [P[n][0] for n in pc.points]
        ys = [P[n][1] for n in pc.points]
        a2 = area2(xs, ys, h.keisan_hoho)
        a = a2 / 2
        cz = chiseki_from_area(a, h.chimoku_kubun)
        areas.append((pc.fugou + pc.chiban, a2, a, cz))
    nb_ids = [f"RN{i + 1}" for i in range(len(neighbors))]

    # ---------- ルート
    root = ET.Element(_q("土地所在図-地積測量図"))
    sub(root, "version", "ver1.0")
    sub(root, "図面種別", h.zumen_shubetsu)
    if h.chiban:
        sub(root, "地番", chiban_field_text(h.chiban))
    if h.shozai:
        sub(root, "土地の所在", h.shozai)
    if h.sakuseisha:
        sub(root, "作成者", h.sakuseisha)
    w = to_wareki(h.sakusei_date)
    if w:
        e = sub(root, "作成の年月日")
        for t, v in zip(("元号", "年", "月", "日"), w):
            sub(e, t, v)
    if h.shinseinin:
        sub(root, "申請人", shinseinin_text(h))

    info = sub(root, "地積測量図情報")
    mp = sub(info, "地図", id="MAP1")
    if h.zahyokei == "任意座標系" and h.zahyokei_free:
        sub(mp, "座標系-任意入力", h.zahyokei_free)
    else:
        sub(mp, "座標系", h.zahyokei)
    w = to_wareki(h.sokuryo_date)
    if w:
        e = sub(mp, "測量年月日")
        for t, v in zip(("元号", "年", "月", "日"), w):
            sub(e, t, v)
    if h.henkan_program:
        sub(mp, "変換プログラム名", h.henkan_program[:15])
    if h.henkan_param:
        sub(mp, "変換パラメータバージョン", h.henkan_param[:20])

    # 空間属性
    sp = sub(mp, "空間属性")
    ctrl_gp = {}
    for n in used_pts:
        g = sub(sp, "GM_Point", id=gp_id[n])
        dp = sub(sub(g, "GM_Point.position"), "DirectPosition")
        sub(dp, "X", str(P[n][0]))
        sub(dp, "Y", str(P[n][1]))
    for i, c in enumerate(pj.controls):
        gid = f"GK{i + 1}"
        ctrl_gp[c.name] = gid
        g = sub(sp, "GM_Point", id=gid)
        dp = sub(sub(g, "GM_Point.position"), "DirectPosition")
        sub(dp, "X", fmt3(c.x))
        sub(dp, "Y", fmt3(c.y))
    for oid, kind, a, b in curve_order:
        if kind == "+":
            c = sub(sp, "GM_Curve", id=oid)
            sub(c, "GM_OrientablePrimitive.orientation", "+")
            sub(c, "GM_OrientablePrimitive.primitive", idref=oid)
            arr = sub(sub(sub(c, "GM_Curve.segment"), "GM_LineString"), "GM_LineString.controlPoint")
            for n in (a, b):
                col = sub(arr, "GM_PointArray.column")
                sub(sub(col, "GM_Position.indirect"), "GM_PointRef.point", idref=gp_id[n])
        else:
            c = sub(sp, "GM_OrientableCurve", id=oid)
            sub(c, "GM_OrientablePrimitive.orientation", "-")
            sub(c, "GM_OrientablePrimitive.primitive", idref=curves[(b, a)])
    surf_ids = []
    for i, pc in enumerate(targets + neighbors):
        if pc.role != "当該" and (nb_plan[i - len(targets)][0] != "full" or not pc.closed or "" in pc.points):
            surf_ids.append(None)
            continue
        sid = f"GS{i + 1}"
        surf_ids.append(sid)
        s = sub(sp, "GM_Surface", id=sid)
        bnd = sub(sub(sub(sub(s, "GM_Surface.patch"), "GM_Polygon"), "GM_Polygon.boundary"), "GM_SurfaceBoundary")
        ring = sub(sub(bnd, "GM_SurfaceBoundary.exterior"), "GM_Ring")
        for oid in parcel_edges[i]:
            sub(ring, "GM_CompositeCurve.generator", idref=oid)

    # 主題属性
    th = sub(mp, "主題属性")
    for i, c in enumerate(ctrl_pts):
        k = sub(th, "基本三角点等", id=f"KJ{i + 1}")
        sub(k, "名称", c.name)
        sub(k, "形状", idref=ctrl_gp[c.name])
        sub(k, "基本三角点等種別", c.kind)
        sub(k, "測地系", c.datum or "世界")
        sub(k, "座標変換", c.transformed or "無")
        if c.sign:
            sub(k, "標識", schema_mark(c.sign))
        if c.note:
            sub(k, "備考", c.note)
    for i, c in enumerate(kokyu_pts):
        k = sub(th, "恒久的地物", id=f"KB{i + 1}")
        sub(k, "名称", c.name)
        sub(k, "形状", idref=ctrl_gp[c.name])
        if c.sign:
            sub(k, "標識", schema_mark(c.sign))
    for n in target_pt_names:
        bp = pm[n]
        e = sub(th, "筆界点", id=hp_id[n])
        sub(e, "名称", n)
        sub(e, "形状", idref=gp_id[n])
        if bp.mark:
            sub(e, "境界標種別", schema_mark(bp.mark))
        if bp.kind:
            sub(e, "座標値種別", bp.kind)
        if bp.note:
            sub(e, "備考", bp.note)
    for hid, oid, d, kind, a, b in hl_list:
        e = sub(th, "筆界線", id=hid)
        sub(e, "形状", idref=oid)
        sub(e, "点間距離", str(d))
        if kind:
            sub(e, "筆界線種別", kind)
    for i, pc in enumerate(targets):
        e = sub(th, "当該筆", id=parcel_ids[i])
        sub(e, "面形状", idref=surf_ids[i])
        if pc.fugou:
            sub(e, "符号", pc.fugou)
        if pc.chiban:
            sub(e, "地番", fmt_chiban(pc.chiban, h.chiban_style))
        _, a2, a, cz = areas[i]
        sub(e, "面積", str(a))
        sub(e, "地積", str(cz))
        z = sub(e, "座標法")
        sub(z, "計算方法", h.keisan_hoho)
        sub(z, "倍面積", str(a2))
    for j, pc in enumerate(neighbors):
        if not parcel_edges[len(targets) + j]:
            continue
        e = sub(th, "隣接筆等", id=nb_ids[j])
        sid = surf_ids[len(targets) + j]
        if sid:
            sub(e, "面形状", idref=sid)
        else:
            for oid in parcel_edges[len(targets) + j]:
                sub(e, "線形状", idref=oid)
        if pc.fugou:
            sub(e, "符号", pc.fugou)
        nb_txt = nb_chiban_text(pc, h.chiban_style)
        if nb_txt:     # 地番文字図形はこの欄を参照して描かれる（道路・水路などもここに書く）
            sub(e, "地番", nb_txt[:28])

    # ---------- 注記（グループ図形）
    grp = sub(info, "グループ図形", id="GRP1")

    def paper(x, y):
        return tf.to_paper(x, y)

    def unit(dx, dy):
        L = math.hypot(dx, dy) or 1.0
        return dx / L, dy / L

    labs: List[LB.Label] = []
    gpx, gpy = paper(gcx, gcy)
    # 筆界点名：図形の重心から外向きに 3.2mm
    for n in target_pt_names:
        ax_, ay_ = paper(float(P[n][0]), float(P[n][1]))
        o = unit(ax_ - gpx, ay_ - gpy)
        labs.append(LB.Label(f"pt:{n}", "pt", n, (ax_, ay_), (ax_ + o[0] * 3.2, ay_ + o[1] * 3.2), 2.2, out=o,
                             xml=dict(tag="筆界点文字図形", ref="筆界点参照", id=hp_id[n])))
    # 点間距離：辺の中点から外側へ 1.8mm、辺に沿って回転（同じ線は1回だけ）
    done = set()
    for hid, oid, d, kind, a, b in hl_list:
        k = frozenset((a, b))
        if k in done:
            continue
        done.add(k)
        pa, pb = paper(float(P[a][0]), float(P[a][1])), paper(float(P[b][0]), float(P[b][1]))
        mx, my = (pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2
        ang = math.degrees(math.atan2(pb[1] - pa[1], pb[0] - pa[0]))
        if ang > 90:
            ang -= 180
        elif ang <= -90:
            ang += 180
        nrm = unit(-(pb[1] - pa[1]), pb[0] - pa[0])
        if (mx - gpx) * nrm[0] + (my - gpy) * nrm[1] < 0:
            nrm = (-nrm[0], -nrm[1])
        key = "dist:" + "|".join(sorted((a, b)))
        labs.append(LB.Label(key, "dist", str(d), (mx, my), (mx + nrm[0] * 1.8, my + nrm[1] * 1.8), 1.8,
                             rot=ang, edge=(pa, pb), out=nrm,
                             xml=dict(tag="点間距離文字図形", ref="筆界線参照", id=hid)))
    # 地番
    for i, pc in enumerate(targets):
        cpt = polygon_centroid([(float(P[n][0]), float(P[n][1])) for n in pc.points])
        p_ = paper(*cpt)
        labs.append(LB.Label(f"chiban:{pc.fugou}{pc.chiban}", "chiban", pc.fugou + fmt_chiban(pc.chiban, h.chiban_style), p_, p_, 3.5,
                             region=[paper(float(P[n][0]), float(P[n][1])) for n in pc.points],
                             xml=dict(tag="地番文字図形", ref="筆参照", id=parcel_ids[i])))
    for j, pc in enumerate(neighbors):
        mode, edges, shared, hige = nb_plan[j]
        if not edges:
            continue
        if mode == "full":
            pts = [(float(P[n][0]), float(P[n][1])) for n in pc.points if n]
            if pc.closed and "" not in pc.points and len(pts) >= 3:
                cpt = polygon_centroid(pts)
            else:   # 開放画地（道路・水路など）：線の中央から当該筆と反対側へ 7mm
                mx = sum(p[0] for p in pts) / len(pts)
                my = sum(p[1] for p in pts) / len(pts)
                dx, dy = mx - gcx, my - gcy
                L = math.hypot(dx, dy) or 1.0
                cpt = (mx + dx / L * 7 * mm, my + dy / L * 7 * mm)
        else:
            cpt = _neighbor_label_pos(P, shared, hige, gcx, gcy, mm)
        hint = _parse_label_at(pc.label_hint, pm)
        if hint:
            cpt = hint
        manual = _parse_label_at(pc.label_at, pm)
        if manual:
            cpt = manual
        p_ = paper(*cpt)
        labs.append(LB.Label(nb_label_key(pc), "nb", nb_label_text(pc, h.chiban_style), p_, p_, 2.8,
                             out=unit(p_[0] - gpx, p_[1] - gpy), pinned=bool(manual),
                             xml=dict(tag="地番文字図形", ref="筆参照", id=nb_ids[j])))
    # 基準点名・恒久的地物名
    for i, c_ in enumerate(ctrl_pts):
        p_ = paper(float(c_.x), float(c_.y))
        labs.append(LB.Label(f"ctrl:{c_.name}", "ctrl", c_.name, p_, (p_[0] + 2.5, p_[1] + 2.5), 2.2,
                             base="左下", out=(0.707, 0.707),
                             xml=dict(tag="基本三角点等文字図形", ref="基本三角点等参照", id=f"KJ{i + 1}")))
    for i, c_ in enumerate(kokyu_pts):
        p_ = paper(float(c_.x), float(c_.y))
        labs.append(LB.Label(f"kokyu:{c_.name}", "kokyu", c_.name, p_, (p_[0] + 2.5, p_[1] + 2.5), 2.2,
                             base="左下", out=(0.707, 0.707),
                             xml=dict(tag="恒久的地物文字図形", ref="恒久的地物参照", id=f"KB{i + 1}")))

    for lab in labs:
        lab.lstyle = h.leader_style
    # 手で調整した位置を当てる
    for lab in labs:
        ov = pj.label_overrides.get(lab.key)
        if ov:
            lab.pos = (lab.anchor[0] + ov.get("du", lab.pos[0] - lab.anchor[0]),
                       lab.anchor[1] + ov.get("dv", lab.pos[1] - lab.anchor[1]))
            lab.h = ov.get("h", lab.h)
            lab.rot = ov.get("rot", lab.rot)
            lab.base = ov.get("base", lab.base)
            lab.leader = ov.get("leader", lab.leader)
            lab.pinned = True

    # 障害物：筆界線・ヒゲ線・筆界点・基準点・方位
    obs = LB.Obstacles(view=view)
    seg_keys = set()
    for pc in targets:
        for a, b in ring_edges(pc):
            seg_keys.add(frozenset((a, b)))
    for mode, edges, _, _ in nb_plan:
        for a, b in edges:
            seg_keys.add(frozenset((a, b)))
    for k in seg_keys:
        a, b = tuple(k)
        obs.segments.append((paper(float(P[a][0]), float(P[a][1])), paper(float(P[b][0]), float(P[b][1]))))
    for n in target_pt_names:
        obs.marks.append((paper(float(P[n][0]), float(P[n][1])), LB.MARK_R))
    for c_ in pj.controls:
        obs.marks.append((paper(float(c_.x), float(c_.y)), 1.8))
    nx_, ny_, nm_ = north_place(view, h.north_style, tf.rot)     # 方位図形の基点と倍率
    obs.boxes.append(north_box(nx_, ny_, nm_, h.north_style, tf.rot))

    moved = {}
    if place:                 # 1つの注記を置き直す（引出線を付ける／外す）
        lab_ = next((l for l in labs if l.key == place[0]), None)
        if lab_ is not None:
            LB.place_one(lab_, labs, obs, h.label_min_h, leader=place[1])
            pj.label_overrides[lab_.key] = dict(du=round(lab_.pos[0] - lab_.anchor[0], 2),
                                                dv=round(lab_.pos[1] - lab_.anchor[1], 2),
                                                h=lab_.h, rot=round(lab_.rot, 3), base=lab_.base, leader=lab_.leader)
            lab_.pinned = True
    if resolve == "store":
        moved = LB.resolve(labs, obs, h.label_min_h, only_conflicting=True, allow_pinned=False)
        for lab in moved.values():
            pj.label_overrides[lab.key] = dict(du=round(lab.pos[0] - lab.anchor[0], 2),
                                               dv=round(lab.pos[1] - lab.anchor[1], 2),
                                               h=lab.h, rot=round(lab.rot, 3), base=lab.base, leader=lab.leader)
    elif h.label_mode == "自動":
        moved = LB.resolve(labs, obs, h.label_min_h, only_conflicting=True, allow_pinned=False)
    for msg in LB.overlap_report(labs, obs):
        issues.append(Issue("警告", "注記：" + msg))

    # XML へ
    for lab in labs:
        e = sub(grp, lab.xml["tag"])
        sub(e, "文字フォント", "ゴシック")
        sub(e, lab.xml["ref"], idref=lab.xml["id"])
        mx_, my_ = tf.to_map(*lab.pos)
        sub(e, "文字列配置基点X座標", fmt3(mx_))
        sub(e, "文字列配置基点Y座標", fmt3(my_))
        sub(e, "文字高さ", fmt3(max(lab.h * mm, 0.001)))
        sub(e, "文字列回転角", ang3(lab.rot - tf.rot))      # 表示側がビューの回転角を足すので、その分を引く
        sub(e, "基点", lab.base)
    for lab in labs:
        path = LB.leader_path(lab)
        if not path:
            continue
        mp = [tf.to_map(*q) for q in path]
        if lab.lstyle == "下線＋矢印":       # 矢印線図形：終点（対象の側）にだけ矢印
            e = sub(grp, "矢印線図形")
            sub(e, "始点側矢印有無フラグ", "false")
            sub(e, "終点側矢印有無フラグ", "true")
            sub(e, "終点側矢印配置倍率", fmt3(max(0.05, float(h.leader_arrow or 0.3))))
        else:
            e = sub(grp, "折線図形")
            sub(e, "線種", "実線")
        sub(e, "頂点数", len(mp))
        for q in mp:
            sub(e, "X座標", fmt3(q[0]))
        for q in mp:
            sub(e, "Y座標", fmt3(q[1]))
    label_info = [dict(key=l.key, kind=l.kind, text=l.text, anchor=l.anchor, pos=l.pos, h=l.h, rot=l.rot,
                       base=l.base, leader=l.leader, pinned=l.pinned, box=l.corners(0)) for l in labs]
    div_paper = [dict(idx=k_, start=paper(float(P[a_][0]), float(P[a_][1])), end=paper(float(P[b_][0]), float(P[b_][1])),
                      anchor=paper(float(pj.dividers[k_]["x"]), float(pj.dividers[k_]["y"])))
                 for k_, a_, b_ in div_info]
    hige_paper = [dict(key=k_, start=paper(float(P[s_][0]), float(P[s_][1])), end=paper(float(P[e_][0]), float(P[e_][1])),
                       at=s_, az0=az0, mm0=mm0, edited=ed_) for k_, s_, e_, az0, mm0, ed_ in hige_info]
    # 方位
    ox, oy = tf.to_map(nx_, ny_)   # 右上
    if h.north_style == "飾り付き":
        _north_decor(grp, tf, nx_, ny_, nm_, mm, before=True)
    o = sub(grp, "方位図形")
    sub(o, "配置点X座標", fmt3(ox))
    sub(o, "配置点Y座標", fmt3(oy))
    sub(o, "回転角", ang3(tf.rot))            # 用紙上の角度（北の向き＝図形の回転と同じ）
    sub(o, "倍率", f"{nm_:.3f}")
    if h.north_style == "飾り付き":
        _north_decor(grp, tf, nx_, ny_, nm_, mm, before=False)

    # ---------- 用紙
    for page_no, page in enumerate(left_pages):
        paper = sub(root, "用紙-土地所在図-地積測量図")
        sub(paper, "飾りの表示有無", "true")
        sub(paper, "縮尺分母-右" if h.scale_slot == "右" else "縮尺分母-左", scale)
        if page_no == 0:
            v = sub(paper, "地図図形ビュー")
            sub(v, "複合図形グループ参照", idref="MAP1")
            sub(v, "複合図形グループ参照", idref="GRP1")
            sub(v, "縮尺分母", scale)
            sub(v, "回転角", ang3(tf.rot))
            sub(v, "右方向の軸", "Y")
            sub(v, "配置位置X座標", tf.px)
            sub(v, "配置位置Y座標", tf.py)
            sub(v, "左下X座標", view[0])
            sub(v, "左下Y座標", view[1])
            sub(v, "右上X座標", view[2])
            sub(v, "右上Y座標", view[3])
        # スキーマの出現順：座標系ビュー → 求積表ビュー → 基本三角点等ビュー → 恒久的地物ビュー
        for kind, data, top in page["items"]:
            if kind == "crs":
                z = sub(paper, "座標系ビュー")
                sub(z, "地図参照", idref="MAP1")
                sub(z, "左上X座標", LEFT_X)
                sub(z, "左上Y座標", top)
        for kind, data, top in page["items"]:
            if kind == "table":
                pid, start, end, with_area = data
                t = sub(paper, "座標法ビュー")
                sub(t, "当該筆参照", idref=pid)
                sub(t, "左上X座標", LEFT_X)
                sub(t, "左上Y座標", top)
                sub(t, "開始行点番号", start)
                sub(t, "終了行点番号", end)
                sub(t, "地積の記載の有無", "true" if with_area else "false")
        for kind, data, top in page["items"]:
            if kind == "ctrl":
                b_ = sub(paper, "基本三角点等ビュー")
                for i in range(len(ctrl_pts)):
                    sub(b_, "基本三角点等参照", idref=f"KJ{i + 1}")
                sub(b_, "左上X座標", LEFT_X)
                sub(b_, "左上Y座標", top)
        for kind, data, top in page["items"]:
            if kind == "kokyu":
                b_ = sub(paper, "恒久的地物ビュー")
                for i in range(len(kokyu_pts)):
                    sub(b_, "恒久的地物参照", idref=f"KB{i + 1}")
                sub(b_, "左上X座標", LEFT_X)
                sub(b_, "左上Y座標", top)

    ET.indent(root, space=" ")
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    if len(data) > 200 * 1024:
        ET.indent(root, space="")
        data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        data = re.sub(rb">\s+<", b"><", data)
    if len(data) > 200 * 1024:
        issues.append(Issue("エラー", f"図面XMLが200KBを超えています（{len(data) // 1024}KB）"))
    fname = f"sokuryouzu{pj.file_no:05d}.xml"
    issues += check_xml(data)
    return BuildResult(data, fname, issues, areas, scale, labels=label_info, moved=len(moved), hige=hige_paper, rot=tf.rot,
                       tf=(tf.scale, tf.px, tf.py, tf.rot), dividers=div_paper)


def _parse_label_at(text, pm):
    t = (text or "").strip()
    if not t:
        return None
    if t in pm:
        return float(pm[t].x), float(pm[t].y)
    try:
        x, y = (float(v) for v in t.replace("，", ",").split(","))
        return x, y
    except ValueError:
        return None


def _neighbor_label_pos(P, shared, hige, gcx, gcy, mm):
    """隣接地番の位置。共有する筆界線があれば最も長い線の中点から外側へ 8mm。
    ヒゲ線だけで接する場合は、接する筆界点からヒゲ線の向きと外向きの合成方向へ 9mm。"""
    def xy(n):
        return float(P[n][0]), float(P[n][1])
    if shared:
        a, b = max(shared, key=lambda e: math.dist(xy(e[0]), xy(e[1])))
        (xa, ya), (xb, yb) = xy(a), xy(b)
        mx, my = (xa + xb) / 2, (ya + yb) / 2
        nx, ny = -(yb - ya), (xb - xa)
        Ln = math.hypot(nx, ny) or 1.0
        nx, ny = nx / Ln, ny / Ln
        if (mx - gcx) * nx + (my - gcy) * ny < 0:
            nx, ny = -nx, -ny
        return mx + nx * 8 * mm, my + ny * 8 * mm
    if len(hige) == 1:   # ヒゲ線1本：先端の先、当該筆と反対側の横
        (sx, sy), (ex, ey) = xy(hige[0][0]), xy(hige[0][1])
        mx, my = (sx + ex) / 2, (sy + ey) / 2
        nx, ny = -(ey - sy), (ex - sx)
        Ln = math.hypot(nx, ny) or 1.0
        nx, ny = nx / Ln, ny / Ln
        if (mx - gcx) * nx + (my - gcy) * ny < 0:
            nx, ny = -nx, -ny
        ux, uy = (ex - sx), (ey - sy)
        Lu = math.hypot(ux, uy) or 1.0
        # ヒゲ線の先端から、さらに線の向きへ 3mm・外側へ 4mm
        return ex + ux / Lu * 3 * mm + nx * 4 * mm, ey + uy / Lu * 3 * mm + ny * 4 * mm
    sx, sy = xy(hige[0][0])
    vx, vy = sx - gcx, sy - gcy
    L = math.hypot(vx, vy) or 1.0
    vx, vy = vx / L, vy / L
    for s_, e_ in hige:
        ex, ey = xy(e_)
        d = math.hypot(ex - sx, ey - sy) or 1.0
        vx, vy = vx + (ex - sx) / d, vy + (ey - sy) / d
    L = math.hypot(vx, vy) or 1.0
    return sx + vx / L * 9 * mm, sy + vy / L * 9 * mm


def _layout_left(tables, crs_rows, n_ctrl, n_kokyu, tables_on_second=False, all_on_second=False):
    """左半分（B5の2ページ目）に上から 求積表 → 座標系 → 既知点表 → 恒久的地物表 の順に積む。
    求積表が収まらなければ行を分けて次の用紙へ。戻り値の各ページは items と bottom（使った最下端）を持つ。
    tables_on_second=True なら、1枚目には座標系・既知点表・恒久的地物表だけを置き、求積表は2枚目から。"""
    bottom_lim = FRAME_B + 2
    gap = 4
    pages = [{"items": [], "bottom": LEFT_TOP}]
    y = LEFT_TOP

    def new_page():
        pages.append({"items": [], "bottom": LEFT_TOP})
        return LEFT_TOP

    def put(kind, data, h_mm):
        nonlocal y
        if y - h_mm < bottom_lim and pages[-1]["items"]:
            y = new_page()
        pages[-1]["items"].append((kind, data, y))
        y -= h_mm
        pages[-1]["bottom"] = y
        y -= gap

    if all_on_second:                  # 1枚目は図形だけ。表はすべて2枚目から
        y = new_page()
    elif tables_on_second:
        put("crs", None, crs_rows * ROW)
        if n_ctrl:
            put("ctrl", None, (2 + n_ctrl) * ROW)
        if n_kokyu:
            put("kokyu", None, (2 + n_kokyu) * ROW)
        y = new_page()
    for pid, nrows in tables:
        start = 1
        while start <= nrows:
            avail = int((y - bottom_lim) // ROW)
            remaining = nrows - start + 1
            if avail >= 2 + remaining + 4:
                put("table", (pid, start, nrows, True), (2 + remaining + 4) * ROW)
                start = nrows + 1
            elif avail - 2 >= 3 and remaining > 1:
                take = min(avail - 2, remaining - 1)
                put("table", (pid, start, start + take - 1, False), (2 + take) * ROW)
                start += take
                y = new_page()
            else:
                y = new_page()
    if not tables_on_second or all_on_second:
        put("crs", None, crs_rows * ROW)
        if n_ctrl:
            put("ctrl", None, (2 + n_ctrl) * ROW)
        if n_kokyu:
            put("kokyu", None, (2 + n_kokyu) * ROW)
    return pages

# ---------------------------------------------------------------- XML 検証
_SCHEMA = None


def xsd_path() -> str:
    import sys
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "xsd", "sokuryouzu.xsd")


def check_xml(data: bytes) -> List[Issue]:
    """XSD 検証（lxml がある場合）＋ 仕様書の追加ルール（参照整合・トポロジ）"""
    out: List[Issue] = []
    global _SCHEMA
    try:
        from lxml import etree
        if _SCHEMA is None:
            _SCHEMA = etree.XMLSchema(etree.parse(xsd_path()))
        doc = etree.fromstring(data)
        if not _SCHEMA.validate(doc):
            for e in list(_SCHEMA.error_log)[:20]:
                out.append(Issue("エラー", f"XSD: 行{e.line} {e.message}"))
        else:
            out.append(Issue("情報", "XSD（sokuryouzu.xsd ver1.0）検証：適合"))
    except ImportError:
        out.append(Issue("警告", "lxml が無いため XSD 検証を省略しました"))

    root = ET.fromstring(data)
    q = _q
    ids = {}
    for e in root.iter():
        if "id" in e.attrib:
            if e.attrib["id"] in ids:
                out.append(Issue("エラー", f"id 重複：{e.attrib['id']}"))
            ids[e.attrib["id"]] = e
    for e in root.iter():
        r = e.attrib.get("idref")
        if r is not None and r not in ids:
            out.append(Issue("エラー", f"参照先がありません：{r}"))

    def tag(e):
        return e.tag.split("}")[1]

    # 曲線の始点・終点
    endpoints = {}
    for c in root.iter(q("GM_Curve")):
        refs = [p.attrib["idref"] for p in c.iter(q("GM_PointRef.point"))]
        endpoints[c.attrib["id"]] = (refs[0], refs[-1])
    for c in root.iter(q("GM_OrientableCurve")):
        prim = c.find(q("GM_OrientablePrimitive.primitive")).attrib["idref"]
        s, t = endpoints[prim]
        endpoints[c.attrib["id"]] = (t, s)
    # GM_Ring の連続性
    for ring in root.iter(q("GM_Ring")):
        gens = [g.attrib["idref"] for g in ring.findall(q("GM_CompositeCurve.generator"))]
        for i, g in enumerate(gens):
            nxt = gens[(i + 1) % len(gens)]
            if endpoints[g][1] != endpoints[nxt][0]:
                out.append(Issue("エラー", f"GM_Ring が連続していません（{g}→{nxt}）"))
    # 当該筆の仕様①②
    hl_by_curve = {}
    for hl in root.iter(q("筆界線")):
        r = hl.find(q("形状")).attrib["idref"]
        hl_by_curve.setdefault(r, []).append(hl.attrib["id"])
    hp_by_point = {}
    for hp in root.iter(q("筆界点")):
        r = hp.find(q("形状")).attrib["idref"]
        hp_by_point.setdefault(r, []).append(hp.attrib["id"])
    surfaces = {s.attrib["id"]: s for s in root.iter(q("GM_Surface"))}
    used_endpoints = set()
    for tfp in root.iter(q("当該筆")):
        sref = tfp.find(q("面形状")).attrib["idref"]
        for g in surfaces[sref].iter(q("GM_CompositeCurve.generator")):
            oc = g.attrib["idref"]
            if len(hl_by_curve.get(oc, [])) != 1:
                out.append(Issue("エラー", f"当該筆 {tfp.attrib['id']}：曲線 {oc} を参照する筆界線が1つではありません"))
            for pt in endpoints[oc]:
                used_endpoints.add(pt)
                if len(hp_by_point.get(pt, [])) != 1:
                    out.append(Issue("エラー", f"当該筆 {tfp.attrib['id']}：点 {pt} を参照する筆界点が1つではありません"))
    # 座標法ビューの行番号
    for v in root.iter(q("座標法ビュー")):
        ref = v.find(q("当該筆参照")).attrib["idref"]
        s = int(v.find(q("開始行点番号")).text)
        t = int(v.find(q("終了行点番号")).text)
        sref = ids[ref].find(q("面形状")).attrib["idref"]
        n = len(list(surfaces[sref].iter(q("GM_CompositeCurve.generator"))))
        if t < s or t > n + 1:
            out.append(Issue("エラー", f"座標法ビュー：行点番号が範囲外（{s}〜{t}／最大{n + 1}）"))
    # 地図図形ビューの範囲
    for v in root.iter(q("地図図形ビュー")):
        x0, y0 = int(v.find(q("左下X座標")).text), int(v.find(q("左下Y座標")).text)
        x1, y1 = int(v.find(q("右上X座標")).text), int(v.find(q("右上Y座標")).text)
        if not (x1 > x0 and y1 > y0):
            out.append(Issue("エラー", "地図図形ビュー：右上座標は左下座標より大きくすること"))
    # 地図は1つまで
    for infotag in ("地積測量図情報", "土地所在図情報"):
        for inf in root.iter(q(infotag)):
            if len(inf.findall(q("地図"))) > 1:
                out.append(Issue("エラー", f"{infotag}に地図が2つ以上あります"))
    if len(data) <= 200 * 1024:
        out.append(Issue("情報", f"ファイルサイズ {len(data) / 1024:.1f}KB（上限200KB）"))
    return out


# ---------------------------------------------------------------- 取り込み（GUI とテストで共用）
def import_sima_into(pj: Project, path: str, replace: bool = True) -> str:
    pts, pcs = parse_sima(path)
    old = pj.point_map()
    if replace:
        pj.points, pj.parcels = [], []
    for name, (x, y) in pts.items():
        prev = old.get(name)
        bp = BoundaryPoint(name, x, y)
        if prev:   # 既に入力済みの境界標などは引き継ぐ
            bp.mark, bp.kind, bp.note = prev.mark, prev.kind, prev.note
        pj.points = [p for p in pj.points if p.name != name] + [bp]
    for label, names, closed in pcs:
        chiban = label.strip()
        pj.parcels.append(Parcel(chiban=chiban, points=names, role="当該" if closed and not pj.parcels else "隣接", closed=closed))
    # 画地に使われない A01 点は筆界点表から外さない（基準点として移す操作は GUI で）
    return f"点 {len(pts)} 点、画地 {len(pcs)} 筆を読み込みました"


def chiban_field_text(s: str) -> str:
    """表題の地番欄（全角16字×2行）に入れる文字。入らなければ「最初の地番 外○筆」の形に縮める"""
    s = (s or "").strip()
    if len(wrap_field(s, 16)) <= 2:
        return s
    items = [x for x in re.split(r"[,，、\s]+", s) if x]
    sep = "、" if "、" in s else ","
    for k in range(len(items) - 1, 0, -1):
        t = sep.join(items[:k]) + f"　外{len(items) - k}筆"
        if len(wrap_field(t, 16)) <= 2:
            return t
    return s


def shinseinin_text(h) -> str:
    """申請人欄（全角22字×3行の升目）に入れる文字列。1行だけなら先頭に改行を入れて中段に置く"""
    s = h.shinseinin.strip("\n")
    if h.shinseinin_center and len(wrap_field(s, 22)) == 1:
        return "\n" + s
    return s


def nb_label_key(pc) -> str:
    return f"nb:{pc.fugou}{pc.chiban}"


def nb_chiban_text(pc, style: str = "ハイフン") -> str:
    """隣接筆等の地番欄に入れる文字（図面に書く文字が指定されていればそれ）"""
    return pc.label_text.strip() or fmt_chiban(pc.chiban, style)


def nb_label_text(pc, style: str = "ハイフン") -> str:
    """隣接地番として図面に書く文字（符号＋地番欄。図面上の地番文字図形はこれを描く）"""
    return pc.fugou + nb_chiban_text(pc, style)


def fmt_chiban(s: str, style: str = "ハイフン") -> str:
    """図面に書く地番の書式。数字の地番だけを変換し、それ以外（道路、水路など）はそのまま"""
    t = (s or "").strip()
    z = t.translate(str.maketrans("０１２３４５６７８９－ー‐−", "0123456789----"))
    m = re.fullmatch(r"(\d+)(?:番地?|-)(\d+)", z) or re.fullmatch(r"(\d+)(?:番地?)?()", z)
    if not m:
        return t
    a, b = m.group(1), m.group(2)
    if style == "番":
        return f"{a}番{b}" if b else f"{a}番"
    return f"{a}-{b}" if b else a


def sima_label_to_chiban(label: str) -> str:
    """'123-1' → '123番1'、'123' → '123番'（数字だけの画地名のとき）"""
    m = re.fullmatch(r"(\d+)-(\d+)", label)
    if m:
        return f"{m.group(1)}番{m.group(2)}"
    if re.fullmatch(r"\d+", label):
        return f"{label}番"
    return label


def apply_marks_csv(pj: Project, path: str) -> str:
    """点名,境界標[,備考] の CSV で境界標を一括設定"""
    pm = pj.point_map()
    n = 0
    for r in csv.reader(io.StringIO(_read_text(path))):
        r = [c.strip() for c in r] + ["", ""]
        if r[0] in pm:
            mark, note = normalize_mark(r[1])
            pm[r[0]].mark = mark
            pm[r[0]].note = (r[2] or note)[:7]
            n += 1
    return f"{n} 点の境界標を設定しました"


def control_kind(text: str) -> Tuple[str, str]:
    """基準点の種別名 → (基本三角点等種別, 備考)。
    スキーマにない街区基準点などは「公共基準点」とし、元の名称を備考（7字まで）に入れる。
    街区三角点＝公共基準点2級相当、街区多角点＝3級相当（都市再生街区基本調査の街区基準点）。"""
    t = (text or "").strip()
    if t in KIJUN_SHUBETSU or t == KOKYU:
        return t, ""
    if not t:
        return "公共基準点", ""
    return "公共基準点", t[:7]


def import_controls_csv(pj: Project, path: str, replace: bool = True) -> str:
    """点名,X,Y[,種別[,標識[,備考]]] の CSV（SIMA の A01 も可）"""
    rows = []
    if path.lower().endswith((".sim", ".sima")):
        pts, _ = parse_sima(path)
        rows = [[k, v[0], v[1], "", "", ""] for k, v in pts.items()]
    else:
        for r in csv.reader(io.StringIO(_read_text(path))):
            r = [c.strip() for c in r] + [""] * 6
            try:
                D(r[1]); D(r[2])
            except InvalidOperation:
                continue
            rows.append(r)
    if replace:
        pj.controls = []
    for r in rows:
        kind, auto_note = control_kind(r[3])
        sign, _ = normalize_mark(r[4]) if r[4] else ("", "")
        pj.controls.append(ControlPoint(r[0], r[1], r[2], kind=kind, sign=sign, note=(r[5] or auto_note)[:7]))
    return f"基準点等 {len(rows)} 点を読み込みました"
