"""地積測量図の PDF（CAD から出力したベクトル PDF）を読み、プロジェクトに取り込む。

読み取るもの
  求積表 ……… 「地番」の行＋ X・Y の見出しの表。筆ごとの点の並び（＝求積順）、座標、記載された地積
  座標の表 …… 点名・X・Y の表。備考や種別に基準点の種類があれば基準点、境界標の列があれば境界標
  表題 ……… 地番・土地の所在・作成者（作成日）・申請人・縮尺
  その他の表 … 測量年月日・測地系・座標系
  境界標 ……… 凡例（記号と種類）と、図形の各筆界点の記号を形で照合。表に境界標の列があればそちらを使う

画像の PDF（スキャン、TIF を PDF にしたもの）は文字が無いので読めない。
"""
import math
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional, Tuple

from . import core

PT = 25.4 / 72          # 1pt = PT mm
Z2H = str.maketrans("０１２３４５６７８９．，＋－−‐―ー", "0123456789.,+-----")
ERA = {"令和": 2018, "平成": 1988, "昭和": 1925}
ROMAN = {"Ⅰ": 1, "Ⅱ": 2, "Ⅲ": 3, "Ⅳ": 4, "Ⅴ": 5, "Ⅵ": 6, "Ⅶ": 7, "Ⅷ": 8, "Ⅸ": 9, "Ⅹ": 10,
         "Ⅺ": 11, "Ⅻ": 12, "XIII": 13, "XIV": 14, "XV": 15, "XVI": 16, "XVII": 17, "XVIII": 18, "XIX": 19,
         "XII": 12, "XI": 11, "X": 10, "IX": 9, "VIII": 8, "VII": 7, "VI": 6, "V": 5, "IV": 4, "III": 3, "II": 2, "I": 1}
# PDF の「-」はフォントによってソフトハイフン（U+00AD）などで出てくる。長音「ー」は変えない
DASHES = {ch: "-" for ch in "\u00ad\u2010\u2011\u2012\u2013\u2014\u2212\uff0d\ufe63"}
CTRL_WORDS = re.compile(r"(電子基準点|三角点|多角点|基準点|図根|街区|水準点|公共)")
NAME_HEAD = re.compile(r"^(NO|No|no|Ｎｏ|ＮＯ|点名|点番号|番号|筆界点|筆界点名|測点|点|名称)\.?$")
X_HEAD = re.compile(r"^(X|Ｘ|x)(n|ｎ|i|座標|座標値|\(m\)|（m）)?$")
Y_HEAD = re.compile(r"^(Y|Ｙ|y)(n|ｎ|i|座標|座標値|\(m\)|（m）)?$")
MARK_HEAD = re.compile(r"(境界標|標識|種類|杭種)")
NOTE_HEAD = re.compile(r"^(備考|種別|摘要|等級)$")


def compact(s: str) -> str:
    return re.sub(r"[\s　]", "", s)


def to_num(s: str) -> Optional[Decimal]:
    t = compact(s).translate(Z2H).replace(",", "").rstrip("m㎡").rstrip("ｍ")
    if not re.fullmatch(r"[-+]?\d+(\.\d+)?", t):
        return None
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


def parse_date(s: str) -> str:
    t = compact(s).translate(Z2H)
    m = re.search(r"(令和|平成|昭和)(\d+|元)年(\d+)月(\d+)日", t)
    if m:
        y = ERA[m.group(1)] + (1 if m.group(2) == "元" else int(m.group(2)))
        try:
            return date(y, int(m.group(3)), int(m.group(4))).isoformat()
        except ValueError:
            return ""
    m = re.search(r"(\d{4})[年/.-](\d+)[月/.-](\d+)", t)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return ""
    return ""


def parse_kei(s: str) -> int:
    t = compact(s).translate(Z2H)
    m = re.search(r"(?:第)?(\d{1,2})系", t)
    if m:
        return int(m.group(1))
    for k in sorted(ROMAN, key=len, reverse=True):
        if re.search(rf"{k}系", t):
            return ROMAN[k]
    return 0


# ---------------------------------------------------------------- PDF の中身
@dataclass
class Ch:
    s: str
    x0: float
    y0: float
    x1: float
    y1: float          # mm、y は下向き（PDF のページ座標）

    @property
    def cx(self):
        return (self.x0 + self.x1) / 2

    @property
    def cy(self):
        return (self.y0 + self.y1) / 2

    @property
    def h(self):
        return self.y1 - self.y0


@dataclass
class Cell:
    l: float
    t: float
    r: float
    b: float
    chars: List[Ch] = field(default_factory=list)

    def lines(self) -> List[str]:
        return join_lines(self.chars)

    @property
    def text(self) -> str:
        return "\n".join(self.lines())

    @property
    def key(self) -> str:
        return compact(self.text)


def join_lines(chars: List[Ch]) -> List[str]:
    """文字を行に分け、字間から空白を判断してつなぐ（1字ずつ置いた「上 伊 那 郡」も1語にする）"""
    if not chars:
        return []
    hs = sorted(c.h for c in chars)
    hm = hs[len(hs) // 2]
    rows: List[List[Ch]] = []
    for c in sorted(chars, key=lambda c: c.cy):
        if rows and abs(c.cy - sum(q.cy for q in rows[-1]) / len(rows[-1])) < hm * 0.55:
            rows[-1].append(c)
        else:
            rows.append([c])
    out = []
    for row in rows:
        row.sort(key=lambda c: c.x0)
        gaps = [max(0.0, b.x0 - a.x1) for a, b in zip(row, row[1:])]
        g_sorted = sorted(gaps)
        g_med = g_sorted[len(g_sorted) // 2] if gaps else 0.0
        s = row[0].s
        for g, c in zip(gaps, row[1:]):
            if g > max(1.6 * g_med + 0.3 * hm, 0.7 * hm):
                s += "　"
            s += c.s
        out.append(s)
    return out


@dataclass
class PageData:
    no: int
    w: float
    h: float
    chars: List[Ch]
    H: List[Tuple[float, float, float]]          # 横線 (y, x0, x1)
    V: List[Tuple[float, float, float]]          # 縦線 (x, y0, y1)
    prims: list                                  # 図形要素（記号の判定用）：("l", x0,y0,x1,y1) / ("c", [pts])
    cells: List[Cell] = field(default_factory=list)


def read_pages(path: str) -> List[PageData]:
    import pymupdf
    doc = pymupdf.open(path)
    pages = []
    for page in doc:
        chars = []
        rd = page.get_text("rawdict")
        for b in rd.get("blocks", []):
            for ln in b.get("lines", []):
                dx, dy = ln.get("dir", (1, 0))
                if abs(dy) > 0.05 or dx < 0:          # 横書き以外（辺長など）は表の読み取りに使わない
                    continue
                for sp in ln.get("spans", []):
                    for c in sp.get("chars", []):
                        s = DASHES.get(c["c"], c["c"])
                        if not s.strip():
                            continue
                        x0, y0, x1, y1 = c["bbox"]
                        # bbox はフォントの行送りを含むので、文字の大きさ（size）で高さをそろえる
                        sz = sp.get("size", y1 - y0)
                        oy = c.get("origin", (x0, y1))[1]
                        chars.append(Ch(s, x0 * PT, (oy - sz * 0.88) * PT, x1 * PT, (oy + sz * 0.12) * PT))
        H, V, prims = [], [], []
        tol = 0.15

        def seg(a, b):
            ax, ay, bx, by = a.x * PT, a.y * PT, b.x * PT, b.y * PT
            prims.append(("l", ax, ay, bx, by))
            if abs(ay - by) < tol and abs(ax - bx) > 0.3:
                H.append((ay, min(ax, bx), max(ax, bx)))
            elif abs(ax - bx) < tol and abs(ay - by) > 0.3:
                V.append((ax, min(ay, by), max(ay, by)))
        for d in page.get_drawings():
            if d.get("type") == "f" and (d.get("fill") is None or all(c > 0.95 for c in d.get("fill"))):
                continue           # 文字の背景に敷いた白い塗り（マスク）は罫線ではない
            for it in d.get("items", []):
                if it[0] == "l":
                    seg(it[1], it[2])
                elif it[0] == "re":
                    r = it[1]
                    pts = [pymupdf.Point(r.x0, r.y0), pymupdf.Point(r.x1, r.y0), pymupdf.Point(r.x1, r.y1),
                           pymupdf.Point(r.x0, r.y1)]
                    for i in range(4):
                        seg(pts[i], pts[(i + 1) % 4])
                elif it[0] == "qu":
                    q = it[1]
                    pts = [q.ul, q.ur, q.lr, q.ll]
                    for i in range(4):
                        seg(pts[i], pts[(i + 1) % 4])
                elif it[0] == "c":
                    prims.append(("c", [(p.x * PT, p.y * PT) for p in it[1:]]))
        pd = PageData(page.number, page.rect.width * PT, page.rect.height * PT, chars, H, V, prims)
        pd.cells = make_cells(pd)
        pages.append(pd)
    return pages


def make_cells(pd: PageData) -> List[Cell]:
    """各文字を、それを囲む罫線の枠（表のセル）に入れる。大きすぎる枠（図面の外枠など）はセルとしない"""
    import numpy as np
    if not pd.chars or not pd.H or not pd.V:
        return []
    Hy, Hx0, Hx1 = (np.array(v) for v in zip(*pd.H))
    Vx, Vy0, Vy1 = (np.array(v) for v in zip(*pd.V))
    t = 0.2
    cells: Dict[Tuple[float, float, float, float], Cell] = {}
    for c in pd.chars:
        cx, cy = c.cx, c.cy
        # 罫線は文字の高さ・幅をまたいでいるものだけ（記号の短い線や文字に重なる線は罫線としない）
        mv = (Vy0 - t <= c.y0 + 0.1 * c.h) & (c.y1 - 0.1 * c.h <= Vy1 + t)
        left = Vx[mv & (Vx < cx - 0.05)]
        right = Vx[mv & (Vx > cx + 0.05)]
        mh = (Hx0 - t <= c.x0) & (c.x1 <= Hx1 + t)
        top = Hy[mh & (Hy < cy - 0.05)]
        bot = Hy[mh & (Hy > cy + 0.05)]
        if not (len(left) and len(right) and len(top) and len(bot)):
            continue
        l_, r_, t_, b_ = float(left.max()), float(right.min()), float(top.max()), float(bot.min())
        if r_ - l_ > 170 or b_ - t_ > 30 or r_ - l_ < 1.0 or b_ - t_ < 1.0:
            continue
        k = (round(l_, 1), round(t_, 1), round(r_, 1), round(b_, 1))
        cells.setdefault(k, Cell(*k)).chars.append(c)
    return list(cells.values())


# ---------------------------------------------------------------- 表の組み立て
def make_rows(cells: List[Cell]) -> List[List[Cell]]:
    """上下の罫線が同じセルを横に並べて行にする（間が空いていれば別の表の行）"""
    by: Dict[Tuple[float, float], List[Cell]] = {}
    for c in cells:
        by.setdefault((round(c.t, 0), round(c.b, 0)), []).append(c)
    rows = []
    for k, cs in by.items():
        cs.sort(key=lambda c: c.l)
        cur = [cs[0]]
        for c in cs[1:]:
            if c.l - cur[-1].r > 3.0:
                rows.append(cur)
                cur = [c]
            else:
                cur.append(c)
        rows.append(cur)
    rows.sort(key=lambda r: (r[0].t, r[0].l))
    return rows


def make_tables(rows: List[List[Cell]]) -> List[List[List[Cell]]]:
    tables: List[List[List[Cell]]] = []
    for row in rows:
        l, r = row[0].l, row[-1].r
        best = None
        for tb in tables:
            last = tb[-1]
            if abs(last[0].b - row[0].t) < 1.0 or (0 < row[0].t - last[0].b < 1.2):
                ol = min(r, last[-1].r) - max(l, last[0].l)
                if ol > 0.5 * min(r - l, last[-1].r - last[0].l):
                    best = tb
                    break
        if best is not None:
            best.append(row)
        else:
            tables.append([row])
    return tables


TABLE_WORDS = {"地番", "土地の所在", "所在", "作成者", "申請人", "縮尺", "測量年月日", "測地系", "座標系", "合計", "地積",
               "点名", "NO", "No", "Xn", "Yn", "X座標", "Y座標", "備考", "筆界点", "境界標の種類", "合計面積", "総合計面積"}


def table_boxes(pages: List["PageData"]) -> Dict[int, List[Tuple[float, float, float, float]]]:
    """表として読む表（見出しの語がある表）のセルの枠（mm）。図形の線がたまたま囲んだ大きな枠は含めない"""
    out: Dict[int, List[Tuple[float, float, float, float]]] = {}
    for pd in pages:
        boxes = []
        for tb in make_tables(make_rows(pd.cells)):
            if not any(c.key.translate(Z2H) in TABLE_WORDS for row in tb for c in row):
                continue
            for row in tb:
                for c in row:
                    if c.b - c.t <= 15.0 and c.r - c.l <= 160.0:
                        boxes.append((c.l, c.t, c.r, c.b))
        out[pd.no] = boxes
    return out


def col_of(row: List[Cell], x: float) -> Optional[Cell]:
    for c in row:
        if c.l - 0.3 <= x <= c.r + 0.3:
            return c
    return None


# ---------------------------------------------------------------- 結果
@dataclass
class ImportResult:
    header: Dict[str, object] = field(default_factory=dict)
    points: Dict[str, List[str]] = field(default_factory=dict)        # 点名 → [X, Y]
    marks: Dict[str, Tuple[str, str]] = field(default_factory=dict)   # 点名 → (境界標種別, 元の呼び名)
    kinds: Dict[str, str] = field(default_factory=dict)              # 点名 → 座標値種別（計算点は「計算」）
    untyped_ctrl: List[str] = field(default_factory=list)            # 種別（備考）の書かれていない基準点
    t_ctrl: List[str] = field(default_factory=list)                  # そのうち点名「T○」で補助基準点にしたもの
    parcels: List[dict] = field(default_factory=list)                 # {chiban, fugou, points, stated}
    controls: List[core.ControlPoint] = field(default_factory=list)
    legend: Dict[tuple, str] = field(default_factory=dict)
    log: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    datum: str = ""

    def summary(self) -> str:
        h = self.header
        s = [f"筆界点 {len(self.points)} 点、筆 {len(self.parcels)} 筆、基準点 {len(self.controls)} 点"]
        for k, lab in (("chiban", "地番"), ("shozai", "土地の所在"), ("sakuseisha", "作成者"), ("shinseinin", "申請人"),
                       ("sakusei_date", "作成日"), ("sokuryo_date", "測量年月日"), ("zahyokei", "座標系"), ("scale", "縮尺")):
            if h.get(k):
                v = str(h[k]).replace("\n", "／")
                s.append(f"{lab}：{'1/' if k == 'scale' else ''}{v}")
        return "\n".join(s + self.log + [f"※ {w}" for w in self.warnings])


SPLIT_FUGOU = re.compile(r"^([①-⑳㉑-㉟]|[（(][^）)]{1,3}[）)]|[イロハニホヘトチリヌルヲワカヨタレソツネナラム][.．]?)\s*(.+)$")


CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


def split_fugou(s: str) -> Tuple[str, str]:
    t = s.strip()
    # 丸数字の円を線で描く CAD では「①」が「1」と空白で出てくる
    m = re.match(r"^(\d{1,2})[\s　]+(\d.*)$", t.translate(Z2H))
    if m and 1 <= int(m.group(1)) <= 20:
        return CIRCLED[int(m.group(1)) - 1], m.group(2).strip()
    m = SPLIT_FUGOU.match(t)
    if m and re.search(r"\d", m.group(2)):
        return m.group(1), m.group(2).strip()
    return "", t


def read_survey_pdf(path: str) -> ImportResult:
    res = ImportResult()
    pages = read_pages(path)
    if not any(p.chars for p in pages):
        res.warnings.append("文字が読めません。画像の PDF（スキャン・TIF を PDF にしたもの）は読めないので、"
                            "CAD から PDF を出力してください")
        return res
    if not any(p.cells for p in pages):
        res.warnings.append("罫線で囲まれた表が見つかりません")
    all_tables = []
    for pd in pages:
        for tb in make_tables(make_rows(pd.cells)):
            all_tables.append((pd, tb))
    _read_area_tables(res, all_tables)
    _read_coord_tables(res, all_tables)
    _read_header(res, pages)
    _fix_fugou(res)
    others_ = [n for n in res.untyped_ctrl if n not in res.t_ctrl]
    if res.t_ctrl:
        res.log.append("種別の書かれていない「T○」の点は補助基準点にしました：" + "、".join(res.t_ctrl))
    if others_:
        res.warnings.append("種別（備考）が書かれていない基準点：" + "、".join(others_) +
                            "（公共基準点として読みました。違うときは基準点タブで直してください）")
    _check_areas(res)
    if not res.parcels:
        res.warnings.append("求積表（「地番」の行と X・Y の見出しがある表）が見つかりません")
    _read_marks(res, path, pages)
    return res


def _xy_header(row: List[Cell]):
    """見出し行なら (点名の列, X の列, Y の列, 境界標の列, 備考の列) を返す"""
    ix = iy = inm = imk = ino = None
    for i, c in enumerate(row):
        k = c.key.translate(Z2H)
        if ix is None and X_HEAD.match(k):
            ix = i
        elif iy is None and Y_HEAD.match(k):
            iy = i
        elif inm is None and NAME_HEAD.match(k):
            inm = i
        elif imk is None and MARK_HEAD.search(k):
            imk = i
        elif ino is None and NOTE_HEAD.match(k):
            ino = i
    if ix is None or iy is None:
        return None
    if inm is None:
        inm = 0 if min(ix, iy) > 0 else None
    if inm is None:
        return None
    return row[inm], row[ix], row[iy], (row[imk] if imk is not None else None), (row[ino] if ino is not None else None)


def _cell_at(row, hc):
    return col_of(row, (hc.l + hc.r) / 2) if hc is not None else None


def _read_area_tables(res: ImportResult, tables):
    for pd, tb in tables:
        i = 0
        while i < len(tb):
            row = tb[i]
            if row[0].key == "地番" and len(row) >= 2 and i + 1 < len(tb) and _xy_header(tb[i + 1]):
                fugou, chiban = split_fugou(row[1].text.replace("\n", ""))
                cn, cx, cy, cm, _ = _xy_header(tb[i + 1])
                names, stated = [], None
                j = i + 2
                while j < len(tb):
                    r = tb[j]
                    txt = compact("".join(c.text for c in r))
                    if "地積" in txt or "面積" in txt or "合計" in txt or "計" == r[0].key:
                        if "地積" in txt and "合計" not in txt and "面積" not in txt:
                            for c in r:
                                v = to_num(c.key.replace("㎡", "").replace("m2", ""))
                                if v is not None:
                                    stated = v
                        j += 1
                        if r[0].key == "地番":
                            break
                        continue
                    if r[0].key == "地番":
                        break
                    nm_c, x_c, y_c = _cell_at(r, cn), _cell_at(r, cx), _cell_at(r, cy)
                    xv = to_num(x_c.key) if x_c else None
                    yv = to_num(y_c.key) if y_c else None
                    nm = nm_c.key if nm_c else ""
                    if nm and xv is not None and yv is not None:
                        if names and nm == names[0]:          # 始点を最後にもう一度書く表
                            j += 1
                            continue
                        names.append(nm)
                        prev = res.points.get(nm)
                        if prev and (Decimal(prev[0]) != xv or Decimal(prev[1]) != yv):
                            res.warnings.append(f"点 {nm} の座標が表によって違います（{prev[0]},{prev[1]} と {xv},{yv}）")
                        res.points.setdefault(nm, [str(xv), str(yv)])
                        mc = _cell_at(r, cm)
                        if mc and mc.key:
                            res.marks[nm] = (core.schema_mark(mc.key), mc.key)
                    j += 1
                if len(names) >= 3:
                    res.parcels.append(dict(chiban=chiban, fugou=fugou, points=names, stated=stated))
                i = j
                continue
            i += 1


def _read_coord_tables(res: ImportResult, tables):
    """求積表以外の座標の表：基準点・恒久的地物、または境界標の列がある座標一覧"""
    in_area = {n for p in res.parcels for n in p["points"]}
    for pd, tb in tables:
        for i, row in enumerate(tb):
            hd = _xy_header(row)
            if not hd or (i > 0 and tb[i - 1][0].key == "地番"):
                continue
            cn, cx, cy, cm, cnote = hd
            for r in tb[i + 1:]:
                if _xy_header(r) or r[0].key == "地番":
                    break
                nm_c, x_c, y_c = _cell_at(r, cn), _cell_at(r, cx), _cell_at(r, cy)
                xv = to_num(x_c.key) if x_c else None
                yv = to_num(y_c.key) if y_c else None
                nm = nm_c.key if nm_c else ""
                if not nm or xv is None or yv is None:
                    continue
                others = " ".join(c.key for c in r if c not in (nm_c, x_c, y_c))
                note_c = _cell_at(r, cnote)
                note = note_c.key if note_c else ""
                mk_c = _cell_at(r, cm)
                if nm in in_area:
                    if mk_c and mk_c.key and nm not in res.marks:
                        res.marks[nm] = (core.schema_mark(mk_c.key), mk_c.key)
                    continue
                if "恒久" in others or CTRL_WORDS.search(others) or (in_area and not mk_c):
                    kind_txt = note or others
                    if "恒久" in kind_txt:
                        kind, cnote_ = core.KOKYU, ""
                    else:
                        m = CTRL_WORDS.search(kind_txt)
                        kind, cnote_ = core.control_kind(kind_txt if m else "")
                        if not m and re.fullmatch(r"T\d+[A-Za-z]?", nm):   # 種別の無い「T○」は補助基準点
                            kind, cnote_ = "補助基準点", ""
                    sign = core.schema_mark(mk_c.key) if mk_c and mk_c.key else ""
                    if all(c.name != nm for c in res.controls):
                        res.controls.append(core.ControlPoint(nm, str(xv), str(yv), kind=kind, sign=sign,
                                                              note=(cnote_ or "")[:7]))
                        if not (note or CTRL_WORDS.search(others) or "恒久" in others):
                            res.untyped_ctrl.append(nm)
                            if kind == "補助基準点":
                                res.t_ctrl.append(nm)
                else:
                    res.points.setdefault(nm, [str(xv), str(yv)])
                    if mk_c and mk_c.key:
                        res.marks[nm] = (core.schema_mark(mk_c.key), mk_c.key)


def _right_of(cells: List[Cell], c: Cell) -> List[Cell]:
    """同じ高さで右に続くセル（間の空いた別の表は含めない）"""
    out, x = [], c.r
    for d in sorted((d for d in cells if d.l >= c.r - 0.5 and min(d.b, c.b) - max(d.t, c.t) > 0.5 * (c.b - c.t)),
                    key=lambda d: d.l):
        if d.l - x > 3.0:
            break
        out.append(d)
        x = d.r
    return out


def _read_header(res: ImportResult, pages: List[PageData]):
    h = res.header
    labels = {}
    for pd in pages:
        for c in pd.cells:
            labels.setdefault(c.key, []).append((pd, c))

    def value(label, multi=False):
        for pd, c in labels.get(label, []):
            rs = _right_of(pd.cells, c)
            if not rs:
                continue
            if label == "地番" and any(_xy_header(r) for r in [rs]):
                continue
            txt = rs[0].lines()
            if txt:
                return txt if multi else "".join(txt)
        return None

    # 表題の地番：求積表の「地番」は除く（次の行が X・Y の見出しかどうかで見分ける）
    for pd, c in labels.get("地番", []):
        rs = _right_of(pd.cells, c)
        below = sorted((d for d in pd.cells if abs(d.t - c.b) < 1.0 and d.l >= c.l - 0.5
                        and d.l <= (rs[-1].r if rs else c.r)), key=lambda d: d.l)
        if rs and not (below and _xy_header(below)):
            h["chiban"] = "".join(rs[0].lines())
            break
    v = value("土地の所在") or value("所在")
    if v:
        h["shozai"] = v
    for lab, key in (("作成者", "sakuseisha"), ("申請人", "shinseinin")):
        lines = value(lab, multi=True)
        if not lines:
            continue
        txt = "\n".join(lines)
        m = re.search(r"[（(]?\s*((?:令和|平成|昭和)[^）)\n]*?日|\d{4}\s*[年/.-][^）)\n]*?日?)\s*作成\s*[）)]?", txt)
        if m:
            d = parse_date(m.group(1))
            if d:
                h["sakusei_date"] = d
            txt = (txt[:m.start()] + txt[m.end():])
        h[key] = "\n".join(ln.strip("　 ") for ln in txt.split("\n") if ln.strip("　 "))
    for pd, c in labels.get("縮尺", []):
        rs = _right_of(pd.cells, c)
        nums = []
        for d in rs[:1]:
            for ln in d.lines():
                for tok in re.findall(r"\d+", ln.translate(Z2H)):
                    nums.append(int(tok))
        nums = [n for n in nums if n >= 50]
        if nums:
            h["scale"] = max(nums)
            break
    if "sakusei_date" not in h:
        v = value("作成年月日") or value("作成日")
        if v and parse_date(v):
            h["sakusei_date"] = parse_date(v)
    v = value("測量年月日") or value("測量年月")
    if v:
        d = parse_date(v)
        if d:
            h["sokuryo_date"] = d
    v = value("座標系")
    if v:
        k = parse_kei(v)
        if 1 <= k <= 19:
            h["zahyokei"] = f"公共座標{k}系"
        elif "任意" in v:
            h["zahyokei"] = "任意座標系"
    v = value("測地系")
    if v:
        res.datum = "日本" if "日本" in v else "世界"
        for c in res.controls:
            c.datum = res.datum
    if "zahyokei" not in h:       # 表になくても「Ⅷ系」「第8系」と書いてあれば
        for pd in pages:
            for ln in join_lines(pd.chars):
                k = parse_kei(ln) if "系" in ln and "測地" not in ln else 0
                if 1 <= k <= 19:
                    h["zahyokei"] = f"公共座標{k}系"
                    break
            if "zahyokei" in h:
                break
    if "chiban" not in h and res.parcels:
        h["chiban"] = "、".join(p["chiban"] for p in res.parcels)


def _fix_fugou(res: ImportResult):
    """丸数字の円を線で描く CAD で「⑩456-12」が「10456-12」と読めたものを、表題の地番の一覧で分け直す"""
    from . import neighbors as NB
    listed = [x.strip() for x in re.split(r"[,，、\s]+", str(res.header.get("chiban", ""))) if x.strip()]
    keys = {NB.norm_chiban(x): x for x in listed}
    for p in res.parcels:
        if p["fugou"] or NB.norm_chiban(p["chiban"]) in keys:
            continue
        for k, orig in keys.items():
            t = p["chiban"].translate(Z2H)
            for cut in (1, 2):
                head, tail = t[:cut], t[cut:]
                if head.isdigit() and NB.norm_chiban(tail) == k and 1 <= int(head) <= 20:
                    p["fugou"], p["chiban"] = CIRCLED[int(head) - 1], tail


def _check_areas(res: ImportResult):
    for p in res.parcels:
        xs = [Decimal(res.points[n][0]) for n in p["points"]]
        ys = [Decimal(res.points[n][1]) for n in p["points"]]
        a2 = core.area2(xs, ys)
        a = a2 / 2
        p["area"] = a
        lab = (p["fugou"] + " " if p["fugou"] else "") + p["chiban"]
        if p["stated"] is not None:
            ok = any(core.chiseki_from_area(a, k) == p["stated"] for k in core.CHIMOKU_KUBUN)
            if ok:
                res.log.append(f"{lab}：{len(p['points'])} 点、面積 {a:.6f}㎡ → 地積 {p['stated']}㎡（表の地積と一致）")
            else:
                res.warnings.append(f"{lab}：座標から求めた面積 {a:.6f}㎡ が表の地積 {p['stated']}㎡ と合いません。"
                                    "読み取った点の並びを確かめてください")
        else:
            res.log.append(f"{lab}：{len(p['points'])} 点、面積 {a:.6f}㎡（表に地積の記載なし）")


# ---------------------------------------------------------------- 境界標の記号
# 凡例が文字で読めないとき（凡例を線で描く CAD）に使う凡例：(円, 四角, ＋, ×, 中心点) → 境界標
DEFAULT_LEGEND = {
    (True, False, True, False, False): "金属標",           # ⊕
    (False, True, True, False, False): "金属プレート標",   # ⊞
    (False, True, False, False, True): "コンクリート標",   # ⊡
    (False, True, False, True, False): "プラスチック標",   # ⊠
    (True, False, False, True, False): "刻印標",           # ⊗
    (True, False, False, False, True): "計算点",           # ⊙ 計算点（境界標なし）
}
SYMBOL_TEXT = {(True, False, True, False, False): "⊕", (False, True, True, False, False): "⊞",
               (False, True, False, False, True): "⊡", (False, True, False, True, False): "⊠",
               (True, False, False, True, False): "⊗", (True, False, False, False, True): "⊙",
               (True, False, False, False, False): "○",
               (False, True, False, False, False): "□"}


def _pts(p):
    return [(p[1], p[2]), (p[3], p[4])] if p[0] == "l" else p[1]


def classify_symbol(prims, cx, cy, r):
    """(cx, cy) を中心とする半径 r の記号の形：(円, 四角, ＋, ×, 中心点) の組。
    線を細い輪郭（2本の平行線）で描く CAD、円を短い線分の連なりで描く CAD にも対応"""
    # 四角の角は中心から r×√2 にあるので、それより少し広く取る
    near = [p for p in prims if all(math.hypot(x - cx, y - cy) <= r * 1.55 for x, y in _pts(p))]
    circle = sum(1 for p in near if p[0] == "c") >= 2
    lines = [p for p in near if p[0] == "l"]
    tiny = [p for p in lines if math.hypot(p[3] - p[1], p[4] - p[2]) < r * 0.35]
    if not circle and len(tiny) >= 8:          # 円を短い線分で描く CAD
        ring = [p for p in tiny if math.hypot((p[1] + p[3]) / 2 - cx, (p[2] + p[4]) / 2 - cy) > 0.5 * r]
        if len(ring) >= 8:
            ds = sorted(math.hypot((p[1] + p[3]) / 2 - cx, (p[2] + p[4]) / 2 - cy) for p in ring)
            m = ds[len(ds) // 2]
            # 中央値の半径に乗っている線分（引出線の矢じりなど、まわりの線の切れ端は外れ値として除く）
            on = [p for p in ring if abs(math.hypot((p[1] + p[3]) / 2 - cx, (p[2] + p[4]) / 2 - cy) - m) < 0.2 * m]
            angs = {int((math.degrees(math.atan2((p[2] + p[4]) / 2 - cy, (p[1] + p[3]) / 2 - cx)) % 360) // 45) for p in on}
            if len(on) >= 8 and len(on) >= 0.6 * len(ring) and len(angs) >= 6:
                circle = True
    # 中心点：中心のごく近くだけにある小さな線・曲線（＋や×の線は外まで伸びているので含まない）
    dot = any(all(math.hypot(x - cx, y - cy) <= 0.25 * r for x, y in _pts(p)) for p in near)
    sq_h = sq_v = plus_h = plus_v = x1 = x2 = 0
    for _, ax, ay, bx, by in lines:
        L = math.hypot(bx - ax, by - ay)
        if L < r * 0.4:
            continue
        ang = math.degrees(math.atan2(by - ay, bx - ax)) % 180
        dpl = abs((bx - ax) * (ay - cy) - (ax - cx) * (by - ay)) / L      # 中心から線までの距離
        through = dpl < 0.2 * r
        if ang < 10 or ang > 170:
            if through:
                plus_h += 1
            elif dpl > 0.6 * r:
                sq_h += 1
        elif 80 < ang < 100:
            if through:
                plus_v += 1
            elif dpl > 0.6 * r:
                sq_v += 1
        elif 35 < ang < 55 and through:
            x1 += 1
        elif 125 < ang < 145 and through:
            x2 += 1
    plus = bool(plus_h and plus_v)
    x = bool(x1 and x2)
    return (circle, sq_h >= 2 and sq_v >= 2, plus, x, dot and not plus and not x)


def find_symbol(prims, x, y, search=1.8):
    """(x, y) のそばの記号：短い線・曲線を、外形の重なりでひとまとまりにし、点に最も近いまとまりの
    中心と半分の大きさを返す。記号が点の位置から少しずれて描かれていても拾える"""
    cand = []
    for p in prims:
        pts = _pts(p)
        if p[0] == "l" and math.hypot(p[3] - p[1], p[4] - p[2]) > 2.6:
            continue
        if all(math.hypot(px - x, py - y) <= search for px, py in pts):
            xs, ys = [q[0] for q in pts], [q[1] for q in pts]
            cand.append([min(xs), min(ys), max(xs), max(ys)])
    if not cand:
        return None
    parent = list(range(len(cand)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    e = 0.05
    for i in range(len(cand)):
        for j in range(i + 1, len(cand)):
            a, b = cand[i], cand[j]
            if a[0] - e <= b[2] and b[0] - e <= a[2] and a[1] - e <= b[3] and b[1] - e <= a[3]:
                parent[find(i)] = find(j)
    comps: Dict[int, List[float]] = {}
    for i, bb in enumerate(cand):
        k = find(i)
        c = comps.setdefault(k, [1e9, 1e9, -1e9, -1e9])
        c[0], c[1], c[2], c[3] = min(c[0], bb[0]), min(c[1], bb[1]), max(c[2], bb[2]), max(c[3], bb[3])
    # 外形が別のまとまりの外形の内側にあるもの（□の中の＋など、線どうしは触れていない）は1つにする
    boxes = list(comps.values())
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(len(boxes)):
                a, b = boxes[i], boxes[j]
                if i != j and a[0] >= b[0] - e and a[1] >= b[1] - e and a[2] <= b[2] + e and a[3] <= b[3] + e:
                    boxes.pop(i)
                    merged = True
                    break
            if merged:
                break
    best = None
    for c in boxes:
        w, h = c[2] - c[0], c[3] - c[1]
        if max(w, h) < 0.4:
            continue
        cx, cy = (c[0] + c[2]) / 2, (c[1] + c[3]) / 2
        d = math.hypot(cx - x, cy - y)
        if best is None or d < best[0]:
            best = (d, cx, cy, max(w, h) / 2, c)
    if not best:
        return None
    _, cx, cy, hs, c = best
    # ＋・× の交点が記号の中心（線の切れ端がくっついて外形が大きくなっても中心がずれない）
    segs = [p for p in prims if p[0] == "l" and 0.3 <= math.hypot(p[3] - p[1], p[4] - p[2]) <= 2.6
            and all(c[0] - e <= q[0] <= c[2] + e and c[1] - e <= q[1] <= c[3] + e for q in _pts(p))]
    xs_ = []
    for i in range(len(segs)):
        for j in range(i + 1, len(segs)):
            q = _intersect(segs[i], segs[j])
            if q:
                xs_.append(q)
    if xs_:
        # 交点を近いものどうしでまとめ、点に最も近いまとまりを中心にする（近くの別の記号の交点を混ぜない）
        groups: List[List[Tuple[float, float]]] = []
        for q in xs_:
            for g in groups:
                if math.hypot(q[0] - g[0][0], q[1] - g[0][1]) < 0.25:
                    g.append(q)
                    break
            else:
                groups.append([q])
        g = min(groups, key=lambda g: math.hypot(sum(q[0] for q in g) / len(g) - x, sum(q[1] for q in g) / len(g) - y))
        cx = sum(q[0] for q in g) / len(g)
        cy = sum(q[1] for q in g) / len(g)
    return cx, cy, hs


def _intersect(p, q):
    """2本の線分が線分の内側で、ほぼ直角に交わるときの交点"""
    ax, ay, bx, by = p[1:]
    cx, cy, dx, dy = q[1:]
    ux, uy, vx, vy = bx - ax, by - ay, dx - cx, dy - cy
    den = ux * vy - uy * vx
    lu, lv = math.hypot(ux, uy), math.hypot(vx, vy)
    if abs(den) < 0.9 * lu * lv:            # 直角から25°以上ずれている（ほぼ平行など）
        return None
    t = ((cx - ax) * vy - (cy - ay) * vx) / den
    w = ((cx - ax) * uy - (cy - ay) * ux) / den
    if 0.15 < t < 0.85 and 0.15 < w < 0.85:
        return ax + t * ux, ay + t * uy
    return None


def _read_legend(res: ImportResult, pages: List[PageData]):
    for pd in pages:
        for c in pd.cells:
            k = c.key
            if not k or not re.search(r"(鋲|標|杭|刻印|プレート|ﾌﾟﾚｰﾄ|ピン|石|十字|矢印|計算点)", k) or len(k) > 10:
                continue
            if re.search(r"(境界標|種類|番|系)", k):
                continue
            # 左隣の空いたセル（記号を描いた枠）
            xs = sorted(x for x, y0, y1 in pd.V if x < c.l - 0.8 and y0 - 0.3 <= c.t and c.b <= y1 + 0.3)
            if not xs:
                continue
            l2 = xs[-1]
            if c.l - l2 > 25:
                continue
            if any(d for d in pd.cells if d is not c and d.l >= l2 - 0.2 and d.r <= c.l + 0.2
                   and abs(d.t - c.t) < 0.5 and d.chars):
                continue          # 左のセルに文字がある＝凡例ではない
            sx, sy = (l2 + c.l) / 2, (c.t + c.b) / 2
            r = min(c.l - l2, c.b - c.t) / 2 * 0.9
            sig = classify_symbol(pd.prims, sx, sy, r)
            if not any(sig):
                continue
            if sig in res.legend and res.legend[sig] != k:
                res.warnings.append(f"凡例の記号が同じ形で区別できません：{res.legend[sig]}／{k}")
                res.legend[sig] = ""
            else:
                res.legend.setdefault(sig, k)


def _read_marks(res: ImportResult, path: str, pages: List[PageData]):
    """凡例の記号と、図形の各筆界点の記号を照らし合わせて境界標を決める"""
    need = list(dict.fromkeys(n for p in res.parcels for n in p["points"] if n not in res.marks))
    if not need:
        if res.marks:
            res.log.append(f"境界標：表から {len(res.marks)} 点")
        return
    _read_legend(res, pages)
    if res.legend:
        res.log.append("凡例：" + "、".join(f"{SYMBOL_TEXT.get(k, '?')}{v}" for k, v in res.legend.items() if v))
    else:
        res.legend = dict(DEFAULT_LEGEND)
        res.log.append("凡例を文字で読めないため、既定の凡例で判定：" +
                       "、".join(f"{SYMBOL_TEXT[k]}{v}" for k, v in DEFAULT_LEGEND.items()))
    from . import neighbors as NB
    try:
        src = NB.load_pdf(path)
        if res.header.get("scale"):         # 縮尺欄の分母（「1」と「500」が別の文字で書かれていて SCALE_RE では拾えない）
            src.scale_hint = int(res.header["scale"])
        on_parcel = {n for p in res.parcels for n in p["points"]}
        tg = NB.Target([], [], [], {n: (float(v[0]), float(v[1])) for n, v in res.points.items() if n in on_parcel}, "")
        tg.rings = [[tg.points[n] for n in p["points"]] for p in res.parcels]
        tg.ring_names = [p["points"] for p in res.parcels]
        NB.align(src, tg)
    except Exception as e:     # 位置合わせに失敗しても他の読み取り結果は使う
        res.warnings.append(f"図形の位置合わせができず、境界標は空欄にしました（{e}）")
        return
    if not src.ok or src.T is None:
        res.warnings.append(f"図形の位置合わせができず、境界標は空欄にしました（{src.note}）")
        return
    # 図形上の点の位置（ページ, x, y：mm）。点名の文字や記号の角に引かれた分のずれを、
    # 筆界線・ヒゲ線の端点（＝点の中心）に合わせ直して取り除く
    est = {}
    for n in res.points:
        v, u = src.T.inv(tuple(float(q) for q in res.points[n]))      # 変換は (v, u)＝(北, 東) の並び
        pno = int(math.floor(-v / 100000.0 + 1e-9)) if v < -50000 else 0
        est[n] = (pno, u * PT, -(v + pno * 100000.0) * PT)
    est = _snap_to_line_ends(est, res.points, pages)
    # 1回目：点のそばの記号のまとまりを探し、その中心と大きさで形を見る
    syms = {}
    for n in need:
        pno, cx, cy = est[n]
        pd = next((p for p in pages if p.no == pno), None)
        if pd is not None:
            syms[n] = find_symbol(pd.prims, cx, cy)
    sizes = sorted(v[2] for v in syms.values() if v)
    typical = sizes[len(sizes) // 2] if sizes else 0.9
    found, unknown = 0, []
    for n in need:
        pno, cx, cy = est[n]
        pd = next((p for p in pages if p.no == pno), None)
        if pd is None:
            continue
        best = None
        sym = syms.get(n)
        if sym:
            # 外形が大きすぎる（線の切れ端や近くの記号がつながった）ときは、ふつうの記号の大きさで見る
            r_ = sym[2] * 1.05 if sym[2] <= typical * 1.4 else typical * 1.05
            sig = classify_symbol(pd.prims, sym[0], sym[1], r_)
            if res.legend.get(sig):
                best = res.legend[sig]
        if not best:     # 2回目：点の位置そのものを中心に（記号が重なり合う密集した点）
            for r in (typical * 1.05, 0.8, 1.1, 1.5, 2.0):
                sig = classify_symbol(pd.prims, cx, cy, r)
                if res.legend.get(sig):
                    best = res.legend[sig]
                    break
        if best and "計算" in best:          # 計算点：境界標なし、座標値種別は「計算」
            res.marks[n] = ("", "計算点")
            res.kinds[n] = "計算"
            found += 1
        elif best:
            res.marks[n] = (core.schema_mark(best), best)
            found += 1
        else:
            unknown.append(n)
    res.log.append(f"境界標：図形の記号から {found} 点" + (f"（凡例にない記号 {len(unknown)} 点：{'、'.join(unknown[:8])}）" if unknown else ""))


def _snap_to_line_ends(est, points, pages, iters=3):
    from . import neighbors as NB
    ends: Dict[int, List[Tuple[float, float]]] = {}
    for pd in pages:
        e = []
        for p in pd.prims:
            if p[0] == "l" and math.hypot(p[3] - p[1], p[4] - p[2]) > 3.0:
                e += [(p[1], p[2]), (p[3], p[4])]
        ends[pd.no] = e
    pno = max(set(v[0] for v in est.values()), key=lambda k: sum(1 for v in est.values() if v[0] == k))
    E = ends.get(pno, [])
    if not E:
        return est
    cur = dict(est)
    for it, rad in enumerate((1.5, 0.8, 0.4)[:iters]):
        src_, dst = [], []
        for n, (pg, x, y) in cur.items():
            if pg != pno:
                continue
            q = min(E, key=lambda e: (e[0] - x) ** 2 + (e[1] - y) ** 2)
            if math.hypot(q[0] - x, q[1] - y) <= rad:
                X, Y = float(points[n][0]), float(points[n][1])
                src_.append((Y, X))
                dst.append((q[0], -q[1]))
        if len(src_) < 3:
            break
        T = NB.fit_similarity(src_, dst)
        for n in cur:
            if cur[n][0] == pno:
                X, Y = float(points[n][0]), float(points[n][1])
                x, my = T((Y, X))
                cur[n] = (pno, x, -my)
    return cur


# ---------------------------------------------------------------- プロジェクトへ
def to_project(res: ImportResult, base: Optional[core.Project] = None) -> core.Project:
    pj = core.Project()
    if base is not None:          # 地番の書き方・ヒゲ線の長さなど、表に書かれない設定は引き継ぐ
        for k in ("chiban_style", "hige_mm", "label_mode", "label_min_h", "dist_digits", "keisan_hoho",
                  "scale_slot", "include_controls_in_view", "new_line_for_shared", "shinseinin_center"):
            if hasattr(base.header, k):
                setattr(pj.header, k, getattr(base.header, k))
    for k, v in res.header.items():
        setattr(pj.header, k, v)
    for n, (x, y) in res.points.items():
        mk, orig = res.marks.get(n, ("", ""))
        note = orig[:7] if orig and orig != mk else ""
        pj.points.append(core.BoundaryPoint(n, x, y, mark=mk, kind=res.kinds.get(n, "実測値"), note=note))
    for p in res.parcels:
        pj.parcels.append(core.Parcel(p["chiban"], list(p["points"]), role="当該", fugou=p["fugou"]))
    pj.controls = list(res.controls)
    return pj
