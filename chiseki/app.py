# -*- coding: utf-8 -*-
"""地積測量図XMLメーカー（Tkinter GUI）"""
from __future__ import annotations

import datetime as dt
import math
import os
import sys
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from chiseki import core, render, neighbors, pdfimport   # noqa: E402

APP = "地積測量図XMLメーカー"


class TextVar:
    """複数行の Text を StringVar と同じ get/set で扱う"""

    def __init__(self, widget):
        self.w = widget

    def get(self):
        return "\n".join(ln.rstrip() for ln in self.w.get("1.0", "end-1c").split("\n")).strip("\n")

    def set(self, s):
        self.w.delete("1.0", "end")
        self.w.insert("1.0", s)


class ImportDialog(tk.Toplevel):
    """PDF から読み取った内容の確認"""

    def __init__(self, master, path, res, has_data):
        super().__init__(master)
        self.title("測量図PDFの読み取り結果")
        self.transient(master)
        self.ok = False
        ttk.Label(self, text=os.path.basename(path), font=("", 10, "bold")).pack(anchor="w", padx=10, pady=(10, 2))
        tx = tk.Text(self, width=96, height=22, font=("MS Gothic", 10), wrap="word")
        tx.pack(fill="both", expand=True, padx=10, pady=4)
        tx.insert("1.0", res.summary())
        pts = "\n".join(f"  {n:<10} X={x:>14} Y={y:>14}  {res.marks.get(n, ('', ''))[1] or '（境界標なし）'}"
                        for n, (x, y) in res.points.items())
        tx.insert("end", "\n\n筆界点：\n" + pts)
        if res.controls:
            tx.insert("end", "\n\n基準点：\n" + "\n".join(f"  {c.name:<10} X={c.x:>14} Y={c.y:>14}  {c.kind} {c.note}"
                                                        for c in res.controls))
        tx.configure(state="disabled")
        self.v_nb = tk.BooleanVar(value=True)
        ttk.Checkbutton(self, text="同じ PDF の図形から隣接地番とヒゲ線も取り込む", variable=self.v_nb).pack(anchor="w", padx=10)
        ttk.Label(self, text=("今のプロジェクトの内容は置き換わります（地番の書き方・ヒゲ線の長さなどの設定は引き継ぎます）。"
                              if has_data else "取り込んだら、チェック／プレビューで内容を確かめてください。"),
                  foreground="#a33" if has_data else "#555").pack(anchor="w", padx=10, pady=4)
        b = ttk.Frame(self)
        b.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(b, text="取り込む", command=self._ok).pack(side="right", padx=4)
        ttk.Button(b, text="キャンセル", command=self.destroy).pack(side="right")
        self.with_nb = True
        self.grab_set()
        self.wait_window()

    def _ok(self):
        self.ok, self.with_nb = True, self.v_nb.get()
        self.destroy()


class EditDialog(tk.Toplevel):
    """表の1行を編集するダイアログ（fields: [(ラベル, 初期値, 選択肢 or None)]）"""

    def __init__(self, master, title, fields):
        super().__init__(master)
        self.title(title)
        self.resizable(False, False)
        self.result = None
        self.vars = []
        for i, (lab, val, choices) in enumerate(fields):
            ttk.Label(self, text=lab).grid(row=i, column=0, sticky="e", padx=6, pady=3)
            v = tk.StringVar(value=val)
            if choices is not None:
                w = ttk.Combobox(self, textvariable=v, values=choices, width=32,
                                 state="readonly" if "" not in choices or len(choices) < 3 else "normal")
            else:
                w = ttk.Entry(self, textvariable=v, width=35)
            w.grid(row=i, column=1, padx=6, pady=3)
            self.vars.append(v)
        b = ttk.Frame(self)
        b.grid(row=len(fields), column=0, columnspan=2, pady=6)
        ttk.Button(b, text="OK", command=self.ok).pack(side="left", padx=4)
        ttk.Button(b, text="キャンセル", command=self.destroy).pack(side="left", padx=4)
        self.bind("<Return>", lambda e: self.ok())
        self.transient(master)
        self.grab_set()
        self.wait_window()

    def ok(self):
        self.result = [v.get().strip() for v in self.vars]
        self.destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP)
        self.geometry("1180x780")
        self.pj = core.Project()
        self.pj.header.sakusei_date = dt.date.today().isoformat()
        self.project_path = None
        self.last_xml = None
        self._build()
        self.refresh_all()

    # ------------------------------------------------------------ 画面
    def _build(self):
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=6, pady=4)
        for txt, cmd in (("新規", self.new), ("開く", self.open_project), ("保存", self.save_project),
                         ("SIMA読込", self.load_sima), ("境界標CSV", self.load_marks),
                         ("基準点読込", self.load_controls)):
            ttk.Button(bar, text=txt, command=cmd).pack(side="left", padx=2)
        ttk.Button(bar, text="測量図PDFから作成…", command=self.load_survey_pdf).pack(side="left", padx=(14, 2))
        ttk.Button(bar, text="▶ XML作成", command=self.generate).pack(side="right", padx=2)
        ttk.Button(bar, text="チェック／プレビュー", command=self.preview).pack(side="right", padx=2)

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=6, pady=4)
        self._tab_header()
        self._tab_points()
        self._tab_parcels()
        self._tab_controls()
        self._tab_neighbors()
        self._tab_preview()
        self.status = tk.StringVar(value="SIMA を読み込むか、各タブで入力してください。")
        ttk.Label(self, textvariable=self.status, anchor="w").pack(fill="x", padx=8, pady=(0, 4))

    def _tab_header(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="基本情報")
        self.hv = {}
        rows = [
            ("zumen_shubetsu", "図面種別", core.ZUMEN_SHUBETSU),
            ("shozai", "土地の所在", None),
            ("chiban", "地番（表題欄）", None),
            ("sakuseisha", "作成者（1行目 住所／2行目 資格・氏名）", 2),
            ("shinseinin", "申請人（法人・複数人は改行して3行まで）", 3),
            ("sakusei_date", "作成の年月日（YYYY-MM-DD）", None),
            ("sokuryo_date", "測量年月日（YYYY-MM-DD）", None),
            ("zahyokei", "座標系", core.ZAHYOKEI),
            ("zahyokei_free", "任意座標系の名称（任意時のみ）", None),
            ("scale", "縮尺分母（0＝自動・原則250）", ["0", "100", "150", "200", "250", "300", "500", "600", "1000"]),
            ("scale_slot", "縮尺の記載欄", ["右", "左"]),
            ("kyuseki_pos", "求積表の位置（2枚目＝1枚目を図形に広く使う）", ["1枚目", "2枚目"]),
            ("map_rot", "図形の回転（0＝北が上、自動＝枠に大きく収まる向き、または角度°・左回り）", ["0", "自動", "90", "-90"]),
            ("north_style", "方位マーク（飾り付き＝仕様の方位図形に塗りと円を重ねる）", ["標準", "飾り付き"]),
            ("chimoku_kubun", "地積の端数処理", core.CHIMOKU_KUBUN),
            ("keisan_hoho", "求積の計算方法", core.KEISAN_HOHO),
            ("dist_digits", "点間距離の小数桁", ["2", "3"]),
            ("hige_mm", "ヒゲ線の長さ（用紙上 mm。0＝隣接筆を全体で描く）", ["0", "3", "5", "7", "10"]),
            ("chiban_style", "図面上の地番の書き方", ["ハイフン", "番"]),
            ("label_mode", "注記の配置（自動＝作るたびに重なりを解消／手動＝動かさない）", ["自動", "手動"]),
            ("label_min_h", "重なり解消で縮小する下限 mm", ["1.4", "1.6", "1.8", "2.0"]),
            ("leader_style", "引出線の形（下線＋矢印＝文字の下線から折れて対象へ、先に矢印）", ["下線＋矢印", "直線"]),
            ("leader_arrow", "引出線の矢印の大きさ（倍率。1＝長さ7.5mm・幅2.5mm）", ["0.2", "0.3", "0.4", "0.5"]),
            ("henkan_program", "変換プログラム名（座標変換時）", None),
            ("henkan_param", "変換パラメータバージョン", None),
        ]
        for i, (key, lab, ch) in enumerate(rows):
            ttk.Label(f, text=lab).grid(row=i, column=0, sticky="e", padx=6, pady=3)
            if isinstance(ch, int):         # 複数行の記入欄
                w = tk.Text(f, width=46, height=ch, font=("MS Gothic", 10), undo=True)
                w.grid(row=i, column=1, sticky="w", padx=6, pady=3)
                self.hv[key] = TextVar(w)
                continue
            v = tk.StringVar()
            if ch:
                w = ttk.Combobox(f, textvariable=v, values=ch, width=50,
                                 state="normal" if key in ("scale", "hige_mm", "label_min_h", "map_rot", "leader_arrow") else "readonly")
            else:
                w = ttk.Entry(f, textvariable=v, width=53)
            w.grid(row=i, column=1, sticky="w", padx=6, pady=3)
            self.hv[key] = v
        r = len(rows)
        self.v_shin_center = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="申請人が1行のときは記入欄（3行）の中段に書く",
                        variable=self.v_shin_center).grid(row=r, column=1, sticky="w", padx=6)
        r += 1
        self.v_ctrl_in_view = tk.BooleanVar()
        ttk.Checkbutton(f, text="基準点も図の範囲に入れる（縮尺が小さくなります）",
                        variable=self.v_ctrl_in_view).grid(row=r, column=1, sticky="w", padx=6)
        self.v_newline = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="当該筆どうしの共有線（分筆線）を「新規」、他を「既存」とする",
                        variable=self.v_newline).grid(row=r + 1, column=1, sticky="w", padx=6)
        ttk.Label(f, text="ファイル番号（sokuryouzu#####.xml）").grid(row=r + 2, column=0, sticky="e", padx=6)
        self.v_fileno = tk.StringVar(value="1")
        ttk.Spinbox(f, from_=1, to=99999, textvariable=self.v_fileno, width=8).grid(row=r + 2, column=1, sticky="w", padx=6)
        ttk.Label(f, foreground="#555", justify="left", text=(
            "記入欄は仕様で升目が決まっています：地番 全角16字×2行／土地の所在 30字×2行／作成者 22字×2行／申請人 22字×3行\n"
            "（半角は1/2字）。字数を超えるか改行があると次の行へ。1行だけなら1行目（上段）に書かれます。")).grid(
            row=r + 3, column=0, columnspan=2, sticky="w", padx=6, pady=8)

    def _tree(self, parent, cols, widths):
        fr = ttk.Frame(parent)
        fr.pack(fill="both", expand=True)
        t = ttk.Treeview(fr, columns=cols, show="headings", selectmode="extended")
        for c, w in zip(cols, widths):
            t.heading(c, text=c)
            t.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(fr, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=sb.set)
        t.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return t

    def _tab_points(self):
        f = ttk.Frame(self.nb, padding=6)
        self.nb.add(f, text="筆界点・境界標")
        b = ttk.Frame(f)
        b.pack(fill="x", pady=4)
        ttk.Button(b, text="追加", command=self.add_point).pack(side="left", padx=2)
        ttk.Button(b, text="編集", command=self.edit_point).pack(side="left", padx=2)
        ttk.Button(b, text="削除", command=self.del_point).pack(side="left", padx=2)
        ttk.Label(b, text="  選択した点の境界標：").pack(side="left")
        self.v_bulk = tk.StringVar()
        ttk.Combobox(b, textvariable=self.v_bulk, values=[""] + core.HYOSHIKI, width=14,
                     state="readonly").pack(side="left")
        ttk.Button(b, text="一括設定", command=self.bulk_mark).pack(side="left", padx=2)
        ttk.Button(b, text="選択点を基準点へ移動", command=self.move_to_controls).pack(side="right", padx=2)
        self.t_pts = self._tree(f, ("点名", "X", "Y", "境界標種別", "座標値種別", "備考", "使用筆"),
                                (90, 130, 130, 130, 90, 120, 200))
        self.t_pts.bind("<Double-1>", lambda e: self.edit_point())

    def _tab_parcels(self):
        f = ttk.Frame(self.nb, padding=6)
        self.nb.add(f, text="画地（当該筆・隣接筆）")
        b = ttk.Frame(f)
        b.pack(fill="x", pady=4)
        ttk.Button(b, text="追加", command=self.add_parcel).pack(side="left", padx=2)
        ttk.Button(b, text="編集", command=self.edit_parcel).pack(side="left", padx=2)
        ttk.Button(b, text="削除", command=self.del_parcel).pack(side="left", padx=2)
        ttk.Button(b, text="当該／隣接 切替", command=self.toggle_role).pack(side="left", padx=8)
        ttk.Button(b, text="↑", width=3, command=lambda: self.move_parcel(-1)).pack(side="left")
        ttk.Button(b, text="↓", width=3, command=lambda: self.move_parcel(1)).pack(side="left")
        ttk.Label(b, foreground="#555", text="  当該筆＝求積表を作る筆。点の並びが求積表の順になります。").pack(side="left")
        self.t_pcs = self._tree(f, ("区分", "符号", "地番", "閉合", "点数", "点の並び", "地積（試算）"),
                                (60, 50, 120, 50, 50, 420, 120))
        self.t_pcs.bind("<Double-1>", lambda e: self.edit_parcel())

    def _tab_controls(self):
        f = ttk.Frame(self.nb, padding=6)
        self.nb.add(f, text="基準点・恒久的地物")
        b = ttk.Frame(f)
        b.pack(fill="x", pady=4)
        ttk.Button(b, text="追加", command=self.add_control).pack(side="left", padx=2)
        ttk.Button(b, text="編集", command=self.edit_control).pack(side="left", padx=2)
        ttk.Button(b, text="削除", command=self.del_control).pack(side="left", padx=2)
        ttk.Button(b, text="選択した点を一括設定…", command=self.bulk_controls).pack(side="left", padx=(12, 2))
        ttk.Button(b, text="すべて選択", command=lambda: self.t_ctl.selection_set(self.t_ctl.get_children())
                   ).pack(side="left", padx=2)
        ttk.Label(b, foreground="#555", text="  CSV：点名,X,Y,種別,標識,備考（種別に「恒久的地物」も可）").pack(side="left")
        self.t_ctl = self._tree(f, ("点名", "X", "Y", "種別", "測地系", "座標変換", "標識", "備考"),
                                (110, 130, 130, 110, 60, 70, 110, 90))
        self.t_ctl.bind("<Double-1>", lambda e: self.edit_control())

    def _tab_neighbors(self):
        f = ttk.Frame(self.nb, padding=6)
        self.tab_nb = f
        self.nb.add(f, text="隣接地（地図・実測図）")
        ttk.Label(f, justify="left", foreground="#444", text=(
            "隣接地番とヒゲ線を自動で入れるため、次のファイルを追加してください（複数可）。\n"
            "・登記所備付地図：地図XML／SIMA／PDF。隣接地が別の地図にあるときは、その地図も追加してください。\n"
            "・境界確定図などの実測図：PDF／DXF（現地の点名が図面に2つ以上あると位置を合わせられます）。"
        )).pack(anchor="w", pady=(0, 6))
        b = ttk.Frame(f)
        b.pack(fill="x")
        ttk.Button(b, text="登記所備付地図を追加（XML・SIMA・PDF）",
                   command=lambda: self.add_nb_source("map")).pack(side="left", padx=2)
        ttk.Button(b, text="実測図を追加（PDF・DXF）",
                   command=lambda: self.add_nb_source("drawing")).pack(side="left", padx=2)
        ttk.Button(b, text="取り除く", command=self.del_nb_source).pack(side="left", padx=8)
        ttk.Label(b, text="許容誤差 m").pack(side="left", padx=(16, 2))
        self.v_nb_tol = tk.StringVar(value="0.5")
        ttk.Combobox(b, textvariable=self.v_nb_tol, values=["0.3", "0.5", "1.0", "2.0"], width=5).pack(side="left")
        ttk.Button(b, text="▶ 隣接地番とヒゲ線を作成", command=self.run_neighbors).pack(side="right", padx=2)
        ttk.Button(b, text="手での修正を取り消す", command=self.clear_nb_edits).pack(side="right", padx=8)
        self.t_src = self._tree(f, ("種類", "ファイル", "結果"), (110, 260, 620))
        ttk.Label(f, text="取得した隣接地（作成すると「画地」タブに区分「隣接」で入ります。以前に自動で入れた隣接地は置き換えます）",
                  foreground="#444").pack(anchor="w", pady=(6, 0))
        self.t_found = self._tree(f, ("地番", "接する点・ヒゲ線", "出典"), (120, 560, 300))

    def refresh_nb_sources(self, results=None):
        t = self.t_src
        t.delete(*t.get_children())
        notes = {r.path: ("○ " if r.ok else "× ") + r.note for r in (results or [])}
        for i, (path, role) in enumerate(self.pj.neighbor_sources):
            t.insert("", "end", iid=str(i), values=("登記所備付地図" if role == "map" else "実測図",
                                                     os.path.basename(path), notes.get(path, "")))

    def add_nb_source(self, role):
        ft = ([("登記所備付地図", "*.xml *.sim *.sima *.pdf"), ("すべて", "*.*")] if role == "map"
              else [("実測図", "*.pdf *.dxf"), ("すべて", "*.*")])
        for p in filedialog.askopenfilenames(filetypes=ft):
            if [p, role] not in self.pj.neighbor_sources:
                self.pj.neighbor_sources.append([p, role])
        self.refresh_nb_sources()

    def del_nb_source(self):
        for i in sorted((int(i) for i in self.t_src.selection()), reverse=True):
            del self.pj.neighbor_sources[i]
        self.refresh_nb_sources()

    def clear_nb_edits(self):
        n = len(self.pj.neighbor_edits)
        if not n:
            messagebox.showinfo(APP, "自動で取得した隣接地への手での修正はありません。")
            return
        if messagebox.askyesno(APP, f"自動で取得した隣接地への手での修正（地番・文字の変更、削除）{n} 件を取り消しますか？\n"
                                    "「隣接地番とヒゲ線を作成」をもう一度押すと、取得したままの内容に戻ります。"):
            self.pj.neighbor_edits.clear()

    # 自動取得した隣接地を手で直したら、取得し直しても残るように記録する
    def _record_nb_edit(self, pc, deleted=False):
        if not pc.auto_label:
            return
        if deleted:
            self.pj.neighbor_edits[pc.auto_label] = {"deleted": True}
        else:
            self.pj.neighbor_edits[pc.auto_label] = dict(chiban=pc.chiban, fugou=pc.fugou, label_text=pc.label_text)

    def _after_nb_edit(self, pc, old_key):
        if pc.role != "隣接":
            return
        self._record_nb_edit(pc)
        new_key = core.nb_label_key(pc)
        if new_key != old_key and old_key in self.pj.label_overrides:
            self.pj.label_overrides[new_key] = self.pj.label_overrides.pop(old_key)
        if self.sel_key == old_key:
            self.sel_key = new_key

    def _drop_unused_dirs(self):
        """どの画地にも使われなくなった自動のヒゲ方向点を消す"""
        used = {n for pc in self.pj.parcels for n in pc.points if n}
        self.pj.points = [p for p in self.pj.points if not (p.source == "auto" and p.name not in used)]

    def run_neighbors(self):
        if not self.pj.neighbor_sources:
            messagebox.showinfo(APP, "登記所備付地図か実測図を追加してください。")
            return
        if not any(p.role == "当該" for p in self.pj.parcels):
            messagebox.showinfo(APP, "先に当該筆（画地タブ）を入れてください。位置合わせに使います。")
            return
        self.pull_header()
        try:
            tol = float(self.v_nb_tol.get())
        except ValueError:
            tol = 0.5
        missing = [p for p, _ in self.pj.neighbor_sources if not os.path.exists(p)]
        if missing:
            messagebox.showwarning(APP, "見つからないファイルがあります：\n" + "\n".join(missing))
        srcs, nbs = neighbors.collect(self.pj, [tuple(x) for x in self.pj.neighbor_sources if os.path.exists(x[0])], tol)
        self.refresh_nb_sources(srcs)
        t = self.t_found
        t.delete(*t.get_children())
        for i, nb in enumerate(sorted(nbs, key=lambda n: n.label)):
            desc = " ｜ ".join("→".join("ヒゲ" if n.startswith("~") else n for n in c) for c in nb.chains)
            t.insert("", "end", iid=str(i), values=(nb.label, desc, nb.source))
        if not nbs:
            messagebox.showwarning(APP, "隣接地を取得できませんでした。上の「結果」欄を確認してください。")
            return
        auto = [p for p in self.pj.parcels if p.source.startswith("auto")]
        if auto and not messagebox.askyesno(APP, f"以前に自動で入れた隣接地 {len(auto)} 筆を置き換えます。よろしいですか？"):
            return
        self.status.set(neighbors.apply_to_project(self.pj, nbs))
        self.refresh_all()

    @staticmethod
    def _chain_text(points):
        out, cur = [], []
        for n in points + [""]:
            if n:
                cur.append("ヒゲ" if n.startswith("~") else n)
            elif cur:
                out.append("→".join(cur))
                cur = []
        return " ｜ ".join(out)

    def _ask_neighbors_if_missing(self):
        """隣接地が無いまま作ろうとしたら、地図・実測図を求める"""
        if any(p.role != "当該" for p in self.pj.parcels) or getattr(self, "_nb_asked", False):
            return False
        self._nb_asked = True
        if messagebox.askyesno(APP, "隣接地番とヒゲ線がまだありません。\n"
                                    "登記所備付地図（XML・SIMA・PDF）や境界確定図（PDF・DXF）を読み込んで、"
                                    "自動で入れますか？"):
            self.nb.select(self.tab_nb)
            return True
        return False

    def _tab_preview(self):
        f = ttk.Frame(self.nb, padding=4)
        self.tab_preview = f
        self.nb.add(f, text="チェック・プレビュー")
        pw = ttk.PanedWindow(f, orient="vertical")
        pw.pack(fill="both", expand=True)
        cf = ttk.Frame(pw)
        self.canvas = tk.Canvas(cf, background="#e9e9e9")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self.draw_preview())
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Double-Button-1>", self._on_double)
        self._hdrag = None      # ヒゲ線の先端をつかんでいるとき
        # 拡大縮小（ホイール）とパン（右／中ボタンのドラッグ、何もない所の左ドラッグ）
        self.canvas.bind("<MouseWheel>", self._on_wheel)                       # Windows / macOS
        self.canvas.bind("<Button-4>", lambda e: self._zoom_at(e.x, e.y, 1.25))   # Linux
        self.canvas.bind("<Button-5>", lambda e: self._zoom_at(e.x, e.y, 1 / 1.25))
        for b in (2, 3):
            self.canvas.bind(f"<ButtonPress-{b}>", self._pan_start)
            self.canvas.bind(f"<B{b}-Motion>", self._pan_move)
            self.canvas.bind(f"<ButtonRelease-{b}>", self._pan_end)
        # 選択した注記を矢印キーで微調整（0.2mm、Shift で 1mm）
        for key, d in (("Left", (-1, 0)), ("Right", (1, 0)), ("Up", (0, 1)), ("Down", (0, -1))):
            self.canvas.bind(f"<{key}>", lambda e, d=d: self._nudge(d, 0.2))
            self.canvas.bind(f"<Shift-{key}>", lambda e, d=d: self._nudge(d, 1.0))
        self.canvas.bind("<Home>", lambda e: self.fit_view())
        self.canvas.bind("<plus>", lambda e: self._zoom_center(1.25))
        self.canvas.bind("<KP_Add>", lambda e: self._zoom_center(1.25))
        self.canvas.bind("<minus>", lambda e: self._zoom_center(1 / 1.25))
        self.canvas.bind("<KP_Subtract>", lambda e: self._zoom_center(1 / 1.25))
        self._view = None      # None＝全体表示、(k, ox, oy)＝拡大表示中
        self._pan = None
        self.res = None
        self.sel_key = None
        self._drag = None
        pw.add(cf, weight=4)
        lf = ttk.Frame(pw)
        self.log = tk.Text(lf, height=8, wrap="word")
        self.log.pack(fill="both", expand=True)
        pw.add(lf, weight=1)
        self.pages = []
        self.page_idx = 0
        nav = ttk.Frame(f)
        nav.pack(fill="x")
        ttk.Button(nav, text="◀ 前の用紙", command=lambda: self.flip(-1)).pack(side="left")
        ttk.Button(nav, text="次の用紙 ▶", command=lambda: self.flip(1)).pack(side="left")
        ttk.Button(nav, text="全体表示", command=self.fit_view).pack(side="left", padx=(8, 0))
        self.v_zoom = tk.StringVar(value="")
        ttk.Label(nav, textvariable=self.v_zoom, width=8).pack(side="left", padx=4)
        ttk.Label(nav, text="ホイール：拡大縮小　右ドラッグ／空白を左ドラッグ：移動　矢印キー：注記を0.2mm（Shift 1mm）",
                  foreground="#555").pack(side="left", padx=4)
        ttk.Button(nav, text="PNGで保存", command=self.save_png).pack(side="right")
        ttk.Button(nav, text="手動調整をすべて解除", command=self.clear_overrides).pack(side="right", padx=4)
        ttk.Button(nav, text="重なりだけ自動移動", command=self.auto_fix).pack(side="right", padx=4)
        ed = ttk.Frame(f)
        ed.pack(fill="x", pady=(2, 0))
        self.v_sel = tk.StringVar(value="注記をクリックで選択、ドラッグで移動")
        ttk.Label(ed, textvariable=self.v_sel, width=40).pack(side="left")
        ttk.Button(ed, text="小さく", command=lambda: self.adjust_sel(dh=-0.2)).pack(side="left", padx=2)
        ttk.Button(ed, text="大きく", command=lambda: self.adjust_sel(dh=0.2)).pack(side="left", padx=2)
        ttk.Button(ed, text="引出線 有／無", command=self.toggle_leader).pack(side="left", padx=2)
        ttk.Button(ed, text="この注記を元に戻す", command=self.reset_sel).pack(side="left", padx=2)
        ttk.Button(ed, text="注記を編集…（ダブルクリック）", command=self.edit_label).pack(side="left", padx=(10, 2))

    # ------------------------------------------------------------ 反映
    def pull_header(self):
        h = self.pj.header
        for k, v in self.hv.items():
            val = v.get().strip()
            if k in ("scale", "dist_digits"):
                try:
                    val = int(val or 0)
                except ValueError:
                    val = 0
            elif k == "hige_mm":
                try:
                    val = max(0.0, float(val or 0))
                except ValueError:
                    val = 7.0
            elif k == "leader_arrow":
                try:
                    val = min(1.0, max(0.05, float(val or 0.3)))
                except ValueError:
                    val = 0.3
            elif k == "label_min_h":
                try:
                    val = min(3.0, max(1.0, float(val or 1.6)))
                except ValueError:
                    val = 1.6
            setattr(h, k, val)
        h.include_controls_in_view = self.v_ctrl_in_view.get()
        h.shinseinin_center = self.v_shin_center.get()
        h.new_line_for_shared = self.v_newline.get()
        try:
            self.pj.file_no = max(1, min(99999, int(self.v_fileno.get())))
        except ValueError:
            self.pj.file_no = 1

    def push_header(self):
        h = self.pj.header
        for k, v in self.hv.items():
            v.set(str(getattr(h, k)))
        self.v_ctrl_in_view.set(h.include_controls_in_view)
        self.v_shin_center.set(h.shinseinin_center)
        self.v_newline.set(h.new_line_for_shared)
        self.v_fileno.set(str(self.pj.file_no))

    def refresh_all(self):
        self.push_header()
        if hasattr(self, "t_src"):
            self.refresh_nb_sources()
        self.refresh_points()
        self.refresh_parcels()
        self.refresh_controls()

    def refresh_points(self):
        t = self.t_pts
        t.delete(*t.get_children())
        use = {}
        for pc in self.pj.parcels:
            for n in pc.points:
                use.setdefault(n, []).append(pc.fugou + pc.chiban)
        for p in self.pj.points:
            t.insert("", "end", iid=p.name, values=(p.name, p.x, p.y, p.mark or "－", p.kind, p.note,
                                                     "、".join(dict.fromkeys(use.get(p.name, [])))))

    def refresh_parcels(self):
        t = self.t_pcs
        t.delete(*t.get_children())
        pm = self.pj.point_map()
        kubun = self.hv["chimoku_kubun"].get() or core.CHIMOKU_KUBUN[0]
        for i, pc in enumerate(self.pj.parcels):
            area = ""
            if pc.role == "当該" and len(pc.points) >= 3 and all(n in pm for n in pc.points):
                try:
                    xs = [core.dec3(pm[n].x) for n in pc.points]
                    ys = [core.dec3(pm[n].y) for n in pc.points]
                    area = f"{core.chiseki_from_area(core.area2(xs, ys) / 2, kubun)} ㎡"
                except Exception:
                    area = "計算不可"
            t.insert("", "end", iid=str(i), values=(pc.role, pc.fugou, pc.chiban, "○" if pc.closed else "開",
                                                     len([n for n in pc.points if n]), self._chain_text(pc.points), area))

    def refresh_controls(self):
        t = self.t_ctl
        t.delete(*t.get_children())
        for i, c in enumerate(self.pj.controls):
            t.insert("", "end", iid=str(i), values=(c.name, c.x, c.y, c.kind, c.datum, c.transformed,
                                                     c.sign or "－", c.note))

    # ------------------------------------------------------------ ファイル
    def new(self):
        if messagebox.askyesno(APP, "入力内容を破棄して新規作成しますか？"):
            self.pj = core.Project()
            self.pj.header.sakusei_date = dt.date.today().isoformat()
            self.project_path = None
            self.refresh_all()

    def load_survey_pdf(self):
        """TIF 提出用に CAD で作った地積測量図の PDF を読み、プロジェクトを作る"""
        p = filedialog.askopenfilename(title="地積測量図の PDF（CAD から出力したもの）",
                                       filetypes=[("PDF", "*.pdf"), ("すべて", "*.*")])
        if not p:
            return
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            res = pdfimport.read_survey_pdf(p)
        except Exception as e:      # 壊れた PDF など
            messagebox.showerror(APP, f"PDF を読めませんでした：{e}")
            return
        finally:
            self.config(cursor="")
        if not res.points or not res.parcels:
            messagebox.showwarning(APP, "求積表を読み取れませんでした。\n\n" + res.summary())
            return
        d = ImportDialog(self, p, res, has_data=bool(self.pj.points or self.pj.parcels))
        if not d.ok:
            return
        self.pull_header()
        pj = pdfimport.to_project(res, base=self.pj)
        pj.file_no = self.pj.file_no
        self.pj = pj
        self.project_path = None
        msg = f"PDF から作成：{os.path.basename(p)}"
        if d.with_nb:
            pj.neighbor_sources = [[p, "drawing"]]
            try:
                srcs, nbs = neighbors.collect(pj, [(p, "drawing")])
                msg += "／" + (neighbors.apply_to_project(pj, nbs) if nbs else "隣接地番は取れませんでした")
            except Exception as e:  # 隣接地が取れなくても取り込んだ内容は使う
                msg += f"／隣接地番は取れませんでした（{e}）"
        self.refresh_all()
        self.status.set(msg)
        self.preview()

    def open_project(self):
        p = filedialog.askopenfilename(filetypes=[("プロジェクト", "*.json"), ("すべて", "*.*")])
        if p:
            self.pj = core.Project.from_json(open(p, encoding="utf-8").read())
            self.project_path = p
            self.refresh_all()
            self.status.set(f"開きました：{p}")

    def save_project(self):
        self.pull_header()
        p = self.project_path or filedialog.asksaveasfilename(defaultextension=".json",
                                                               filetypes=[("プロジェクト", "*.json")])
        if p:
            open(p, "w", encoding="utf-8").write(self.pj.to_json())
            self.project_path = p
            self.status.set(f"保存しました：{p}")

    def load_sima(self):
        p = filedialog.askopenfilename(filetypes=[("SIMA", "*.sim *.SIM *.sima"), ("すべて", "*.*")])
        if not p:
            return
        replace = True
        if self.pj.points:
            replace = messagebox.askyesno(APP, "既存の筆界点・画地を置き換えますか？\n（いいえ＝追加）")
        self.pull_header()
        self.status.set(core.import_sima_into(self.pj, p, replace))
        self.refresh_all()
        self.nb.select(2)
        messagebox.showinfo(APP, "画地を読み込みました。\n「画地」タブで当該筆／隣接筆、符号・地番を確認してください。")

    def load_marks(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv *.txt"), ("すべて", "*.*")])
        if p:
            self.status.set(core.apply_marks_csv(self.pj, p))
            self.refresh_points()

    def load_controls(self):
        p = filedialog.askopenfilename(filetypes=[("CSV／SIMA", "*.csv *.txt *.sim"), ("すべて", "*.*")])
        if p:
            replace = not self.pj.controls or messagebox.askyesno(APP, "既存の基準点を置き換えますか？\n（いいえ＝追加）")
            self.status.set(core.import_controls_csv(self.pj, p, replace))
            self.refresh_controls()

    # ------------------------------------------------------------ 筆界点
    def _point_fields(self, p):
        return [("点名（10字以内）", p.name, None), ("X（北）", p.x, None), ("Y（東）", p.y, None),
                ("境界標種別", p.mark, [""] + core.HYOSHIKI), ("座標値種別", p.kind, [""] + core.ZAHYOCHI_SHUBETSU),
                ("備考（7字以内）", p.note, None)]

    def add_point(self):
        d = EditDialog(self, "筆界点の追加", self._point_fields(core.BoundaryPoint("", "", "")))
        if d.result and d.result[0]:
            self.pj.points.append(core.BoundaryPoint(*self._fix_mark(d.result, 3, 5)))
            self.refresh_points()

    def edit_point(self):
        sel = self.t_pts.selection()
        if not sel:
            return
        p = self.pj.point_map()[sel[0]]
        d = EditDialog(self, f"筆界点 {p.name}", self._point_fields(p))
        if d.result:
            old = p.name
            p.name, p.x, p.y, p.mark, p.kind, p.note = self._fix_mark(d.result, 3, 5)
            if old != p.name:
                for pc in self.pj.parcels:
                    pc.points = [p.name if n == old else n for n in pc.points]
            self.refresh_points()
            self.refresh_parcels()

    def del_point(self):
        sel = set(self.t_pts.selection())
        if sel and messagebox.askyesno(APP, f"{len(sel)} 点を削除しますか？"):
            self.pj.points = [p for p in self.pj.points if p.name not in sel]
            self.refresh_points()

    def bulk_mark(self):
        pm = self.pj.point_map()
        for n in self.t_pts.selection():
            pm[n].mark = self.v_bulk.get()
        self.refresh_points()

    def move_to_controls(self):
        sel = list(self.t_pts.selection())
        if not sel:
            return
        pm = self.pj.point_map()
        for n in sel:
            p = pm[n]
            self.pj.controls.append(core.ControlPoint(p.name, p.x, p.y))
        self.pj.points = [p for p in self.pj.points if p.name not in sel]
        self.refresh_points()
        self.refresh_controls()
        self.status.set(f"{len(sel)} 点を基準点へ移しました。種別・標識を設定してください。")

    # ------------------------------------------------------------ 画地
    def _parcel_fields(self, pc):
        return [("区分", pc.role, ["当該", "隣接"]), ("符号（4字以内）", pc.fugou, None),
                ("地番", pc.chiban, None), ("閉合", "閉合" if pc.closed else "開放", ["閉合", "開放"]),
                ("点の並び（カンマ区切り、｜で区切ると別の線）", ",".join(n if n else "｜" for n in pc.points), None),
                ("地番の位置（点名 or X,Y、空欄＝自動）", pc.label_at, None),
                ("図面に書く文字（隣接地のみ。空欄＝地番どおり）", pc.label_text, None)]

    def _apply_parcel(self, pc, r):
        pc.role, pc.fugou, pc.chiban = r[0], r[1], r[2]
        pc.closed = r[3] == "閉合"
        raw = r[4].replace("→", ",").replace("、", ",").replace("|", ",｜,")
        raw = raw.replace("｜", ",｜,")
        seq = []
        for s_ in raw.split(","):
            s_ = s_.strip()
            if s_ == "｜":
                if seq and seq[-1] != "":
                    seq.append("")
            elif s_:
                seq.append(s_)
        pc.points = seq[:-1] if seq and seq[-1] == "" else seq
        pc.label_at = r[5]
        pc.label_text = r[6] if pc.role == "隣接" else ""

    def add_parcel(self):
        pc = core.Parcel("", [])
        d = EditDialog(self, "画地の追加", self._parcel_fields(pc))
        if d.result:
            self._apply_parcel(pc, d.result)
            self.pj.parcels.append(pc)
            self.refresh_parcels()
            self.refresh_points()

    def edit_parcel(self):
        sel = self.t_pcs.selection()
        if not sel:
            return
        pc = self.pj.parcels[int(sel[0])]
        old_key = core.nb_label_key(pc)
        d = EditDialog(self, "画地の編集", self._parcel_fields(pc))
        if d.result:
            self._apply_parcel(pc, d.result)
            self._after_nb_edit(pc, old_key)
            self.refresh_parcels()
            self.refresh_points()

    def del_parcel(self):
        sel = sorted((int(i) for i in self.t_pcs.selection()), reverse=True)
        for i in sel:
            self._record_nb_edit(self.pj.parcels[i], deleted=True)
            self.pj.label_overrides.pop(core.nb_label_key(self.pj.parcels[i]), None)
            del self.pj.parcels[i]
        self._drop_unused_dirs()
        self.refresh_parcels()
        self.refresh_points()

    def toggle_role(self):
        for i in self.t_pcs.selection():
            pc = self.pj.parcels[int(i)]
            pc.role = "隣接" if pc.role == "当該" else "当該"
            if pc.role == "当該":
                pc.closed = True
        self.refresh_parcels()

    def move_parcel(self, d):
        sel = self.t_pcs.selection()
        if not sel:
            return
        i = int(sel[0])
        j = i + d
        if 0 <= j < len(self.pj.parcels):
            ps = self.pj.parcels
            ps[i], ps[j] = ps[j], ps[i]
            self.refresh_parcels()
            self.t_pcs.selection_set(str(j))

    # ------------------------------------------------------------ 基準点
    def bulk_controls(self):
        """選んだ基準点・恒久的地物の種別・測地系・座標変換・標識・備考をまとめて設定（「（変えない）」の項目はそのまま）"""
        sel = [int(i) for i in self.t_ctl.selection()]
        if not sel:
            messagebox.showinfo(APP, "一括設定する点を選んでください（Ctrl・Shift＋クリックで複数、「すべて選択」も可）。")
            return
        K = "（変えない）"
        cs = [self.pj.controls[i] for i in sel]

        def same(attr):          # 選んだ点がみな同じ値ならそれを初期値に
            vals = {getattr(c, attr) for c in cs}
            return vals.pop() if len(vals) == 1 else K
        d = EditDialog(self, f"基準点・恒久的地物の一括設定（{len(sel)} 点）", [
            ("種別", same("kind") if len(sel) == 1 else K, [K] + core.KIJUN_SHUBETSU + [core.KOKYU]),
            ("測地系", K, [K] + core.SOKUCHIKEI),
            ("座標変換", K, [K, "無", "有"]),
            ("標識（空欄＝なし）", K, [K, ""] + core.HYOSHIKI),
            ("備考（7字以内。空欄＝消す）", K, None)])
        if not d.result:
            return
        kind, datum, trans, sign, note = d.result
        if note != K and len(note) > 7:
            messagebox.showerror(APP, "備考は7字以内です。")
            return
        if sign not in (K, "") and sign not in core.HYOSHIKI:      # 手で打った呼び名（金属鋲など）
            sign = core.normalize_mark(sign)[0] or "その他"
        for c in cs:
            if kind != K:
                c.kind = kind
            if datum != K:
                c.datum = datum
            if trans != K:
                c.transformed = trans
            if sign != K:
                c.sign = sign
            if note != K:
                c.note = note
        self.refresh_controls()
        for i in sel:
            self.t_ctl.selection_add(str(i))
        changed = [lab for lab, v in (("種別", kind), ("測地系", datum), ("座標変換", trans), ("標識", sign), ("備考", note))
                   if v != K]
        self.status.set(f"{len(sel)} 点の" + "・".join(changed) + "を設定しました" if changed else "変更はありません")

    def _control_fields(self, c):
        return [("点名（12字以内）", c.name, None), ("X（北）", c.x, None), ("Y（東）", c.y, None),
                ("種別", c.kind, core.KIJUN_SHUBETSU + [core.KOKYU]), ("測地系", c.datum, core.SOKUCHIKEI),
                ("座標変換", c.transformed, ["無", "有"]), ("標識", c.sign, [""] + core.HYOSHIKI),
                ("備考（7字以内）", c.note, None)]

    @staticmethod
    def _fix_mark(r, i_mark, i_note):
        """手で打った境界標・標識の呼び名（金属鋲など）をスキーマの値に直し、元の呼び名は備考が空なら備考へ"""
        r = list(r)
        if r[i_mark] and r[i_mark] not in core.HYOSHIKI:
            val, orig = core.normalize_mark(r[i_mark])
            r[i_mark] = val or "その他"
            if not r[i_note]:
                r[i_note] = orig
        return r

    def add_control(self):
        c = core.ControlPoint("", "", "")
        d = EditDialog(self, "基準点の追加", self._control_fields(c))
        if d.result and d.result[0]:
            self.pj.controls.append(core.ControlPoint(*self._fix_mark(d.result, 6, 7)))
            self.refresh_controls()

    def edit_control(self):
        sel = self.t_ctl.selection()
        if not sel:
            return
        c = self.pj.controls[int(sel[0])]
        d = EditDialog(self, f"基準点 {c.name}", self._control_fields(c))
        if d.result:
            (c.name, c.x, c.y, c.kind, c.datum, c.transformed, c.sign, c.note) = self._fix_mark(d.result, 6, 7)
            self.refresh_controls()

    def del_control(self):
        for i in sorted((int(i) for i in self.t_ctl.selection()), reverse=True):
            del self.pj.controls[i]
        self.refresh_controls()

    # ------------------------------------------------------------ 生成・プレビュー
    def run_build(self, resolve="", place=None):
        self.pull_header()
        try:
            res = core.build_xml(self.pj, resolve, place=place)
        except Exception as e:   # 想定外の入力
            messagebox.showerror(APP, f"作成中にエラーが発生しました：\n{e}")
            return None
        self.log.delete("1.0", "end")
        for a in res.areas:
            self.log.insert("end", f"■ {a[0]}  倍面積 {a[1]}  面積 {a[2]}㎡  地積 {a[3]}㎡\n")
        if res.scale:
            self.log.insert("end", f"■ 縮尺 1/{res.scale}\n")
        for i in res.issues:
            self.log.insert("end", f"[{i.level}] {i.msg}\n")
        if res.xml_bytes:
            self.pages = render.render(res.xml_bytes)
            self.page_idx = min(self.page_idx, len(self.pages) - 1)
        else:
            self.pages = []
        self.res = res
        self.nb.select(self.tab_preview)
        self.draw_preview()
        return res

    def preview(self):
        if self._ask_neighbors_if_missing():
            return
        self.run_build()

    def generate(self):
        if self._ask_neighbors_if_missing():
            return
        res = self.run_build()
        if not res:
            return
        if not res.xml_bytes or any(i.level == "エラー" for i in res.issues):
            messagebox.showerror(APP, "エラーがあるため XML を作成できません。下の一覧を確認してください。")
            return
        d = filedialog.askdirectory(title="保存先フォルダ（申請データのフォルダ）")
        if not d:
            return
        out = os.path.join(d, res.filename)
        if os.path.exists(out) and not messagebox.askyesno(APP, f"{res.filename} は既にあります。上書きしますか？"):
            return
        open(out, "wb").write(res.xml_bytes)
        self.last_xml = out
        warn = [i for i in res.issues if i.level == "警告"]
        msg = (f"作成しました：\n{out}\n\n次に、申請用総合ソフトにこのXMLを取り込み、形式エラーのチェックと"
               f"電子署名の付与（{res.filename}.sig.xml の作成）を行ってください。")
        if warn:
            msg += f"\n\n警告が {len(warn)} 件あります。"
        messagebox.showinfo(APP, msg)
        self.status.set(f"作成：{out}")

    def flip(self, d):
        if self.pages:
            self.page_idx = max(0, min(len(self.pages) - 1, self.page_idx + d))
            self.draw_preview()

    def draw_preview(self):
        c = self.canvas
        c.delete("all")
        if not self.pages:
            c.create_text(20, 20, anchor="nw", text="「チェック／プレビュー」を押すと、作成されるXMLの内容を描画します。")
            return
        W, H = c.winfo_width(), c.winfo_height()
        kfit = self._fit()[0]
        if self._view:
            k, ox, oy = self._view
        else:
            k, ox, oy = self._fit()
        self.v_zoom.set(f"{k / kfit * 100:.0f}%")
        x0, y0 = -k * 5, -k * 5           # 画面外の文字は描かない（拡大時の負荷軽減）
        x1, y1 = W + k * 5, H + k * 5

        def P(x, y):
            return (ox + x * k, oy + (render.PAPER_H - y) * k)
        c.create_rectangle(*P(0, render.PAPER_H), *P(render.PAPER_W, 0), fill="white", outline="#999")
        tkfont = {"ゴシック": "MS Gothic", "明朝": "MS Mincho"}
        for it in self.pages[self.page_idx].items:
            t = it[0]
            if t == "line":
                for seg in render._dash_segments(it[1], it[3]):
                    c.create_line(*[v for p in seg for v in P(*p)], width=max(1, it[2] * k))
            elif t in ("circle", "disc"):
                x, y, r = it[1], it[2], it[3]
                cx, cy = P(x, y)
                fill = it[4]
                c.create_oval(cx - r * k, cy - r * k, cx + r * k, cy + r * k,
                              fill="black" if fill else ("white" if t == "disc" else ""),
                              outline="" if t == "disc" else "black")
            elif t in ("poly", "fill"):
                c.create_polygon(*[v for p in it[1] for v in P(*p)],
                                 outline="" if t == "fill" else "black",
                                 fill="black" if it[2] else ("white" if t == "fill" else ""))
            elif t == "image":
                pass   # イメージ図形はプレビュー対象外（PNG 出力では描画）
            elif t == "text":
                _, x, y, s, h, rot, base, fk = it
                size = -max(5, int(round(h * k)))   # 負値＝ピクセル指定
                for cx, cy, ch in render.layout_chars(x, y, s, h, rot, base):
                    px, py = P(cx, cy)
                    if not (x0 <= px <= x1 and y0 <= py <= y1):
                        continue
                    c.create_text(px, py, text=ch, font=(tkfont.get(fk, "MS Gothic"), size), angle=rot % 360)
        c.create_text(10, 10, anchor="nw", text=f"用紙 {self.page_idx + 1}/{len(self.pages)}", fill="#333")
        self._vk, self._vox, self._voy = k, ox, oy
        lab = self._sel_label()
        if lab and self.page_idx == 0:
            c.create_polygon(*[v for p in lab["box"] for v in P(*p)], outline="#d22", fill="", width=2, tags="sel")
        # ヒゲ線の先端のつまみ（プレビューだけの表示。つかんで伸ばす・向きを変える）
        if self.res and self.page_idx == 0:
            r_ = max(3.0, 0.5 * k)
            for hg in self.res.hige:
                ex, ey = P(*hg["end"])
                col = "#e65100" if hg["edited"] else "#1565c0"
                c.create_rectangle(ex - r_, ey - r_, ex + r_, ey + r_, outline=col, fill="white", width=1, tags="hige_h")
            for dv in self.res.dividers:          # 隣接地どうしの境の線の先（ひし形）
                ex, ey = P(*dv["end"])
                c.create_polygon(ex, ey - r_ * 1.3, ex + r_ * 1.3, ey, ex, ey + r_ * 1.3, ex - r_ * 1.3, ey,
                                 outline="#2e7d32", fill="white", width=1, tags="hige_h")

    # ------------------------------------------------------------ 表示の拡大縮小・パン
    def _fit(self):
        c = self.canvas
        W, H = max(c.winfo_width(), 50), max(c.winfo_height(), 50)
        k = min((W - 20) / render.PAPER_W, (H - 20) / render.PAPER_H)
        return k, (W - render.PAPER_W * k) / 2, (H - render.PAPER_H * k) / 2

    def fit_view(self):
        self._view = None
        self.draw_preview()

    def _zoom_at(self, cx, cy, f):
        """画面上の (cx, cy) にある用紙上の点を動かさずに f 倍する。"""
        if not self.pages:
            return
        kfit = self._fit()[0]
        k, ox, oy = self._view or self._fit()
        k2 = min(max(k * f, kfit * 0.5), kfit * 40)
        if abs(k2 - k) < 1e-9:
            return
        px, py = (cx - ox) / k, (cy - oy) / k          # 画面座標系での用紙位置（mm）
        self._view = (k2, cx - px * k2, cy - py * k2)
        self.draw_preview()

    def _zoom_center(self, f):
        self._zoom_at(self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2, f)

    def _on_wheel(self, e):
        n = e.delta / 120 if abs(e.delta) >= 120 else (1 if e.delta > 0 else -1 if e.delta < 0 else 0)
        if n:
            self._zoom_at(e.x, e.y, 1.25 ** n)

    def _pan_start(self, e):
        self.canvas.focus_set()
        if self.pages:
            self._pan = (e.x, e.y)
            self._pan0 = (e.x, e.y, e.num)
            self.canvas.configure(cursor="fleur")

    def _pan_move(self, e):
        if not self._pan:
            return
        dx, dy = e.x - self._pan[0], e.y - self._pan[1]
        self._pan = (e.x, e.y)
        k, ox, oy = self._view or self._fit()
        self._view = (k, ox + dx, oy + dy)
        self._vox, self._voy = ox + dx, oy + dy
        self.canvas.move("all", dx, dy)              # 再描画せずに動かす（離したら描き直す）

    def _pan_end(self, e):
        if self._pan:
            self._pan = None
            self.canvas.configure(cursor="")
            x, y, num = self._pan0
            if num == 1 and abs(e.x - x) < 3 and abs(e.y - y) < 3 and self.sel_key:
                self.sel_key = None          # 空白をクリックしただけなら選択解除
                self._show_sel()
            self.draw_preview()
            if num == 3 and abs(e.x - x) < 3 and abs(e.y - y) < 3:
                self._context_menu(e)        # 右クリックだけならメニュー

    # ------------------------------------------------------------ ヒゲ線を直接直す
    def _hige_at(self, x, y):
        if not (self.res and self.page_idx == 0 and self.res.hige):
            return None
        k = self._vk
        best, bd = None, max(7.0, 0.6 * k)
        for hg in self.res.hige:
            ex, ey = self._vox + hg["end"][0] * k, self._voy + (render.PAPER_H - hg["end"][1]) * k
            d = math.hypot(ex - x, ey - y)
            if d <= bd:
                best, bd = hg, d
        return best

    def _div_at(self, x, y):
        if not (self.res and self.page_idx == 0 and getattr(self.res, "dividers", None)):
            return None
        k = self._vk
        best, bd = None, max(7.0, 0.6 * k)
        for dv in self.res.dividers:
            ex, ey = self._vox + dv["end"][0] * k, self._voy + (render.PAPER_H - dv["end"][1]) * k
            d = math.hypot(ex - x, ey - y)
            if d <= bd:
                best, bd = dv, d
        return best

    def edit_divider(self, idx):
        dv = self.pj.dividers[idx]
        owners = [p.chiban for p in self.pj.parcels if p.role == "隣接"]
        d = EditDialog(self, "隣接地どうしの境の線（当該筆の辺に当てずに描く）", [
            ("方位 度（北から時計回り）", f"{float(dv.get('az', 0)):.1f}", None),
            ("長さ mm（用紙上）", f"{float(dv.get('len_mm', 7)):.1f}", None),
            ("辺から離す mm（用紙上）", f"{float(dv.get('gap_mm', 1)):.1f}", None),
            ("どの隣接地の線として持つか", dv.get("owner", ""), owners or [""]),
            ("", "このまま", ["このまま", "削除する"])])
        if not d.result:
            return
        r = d.result
        if r[4] == "削除する":
            del self.pj.dividers[idx]
        else:
            try:
                dv["az"], dv["len_mm"], dv["gap_mm"] = float(r[0]) % 360, max(0.5, float(r[1])), max(0.0, float(r[2]))
            except ValueError:
                messagebox.showerror(APP, "方位・長さ・離す長さは数値で入れてください。")
                return
            dv["owner"] = r[3] or dv.get("owner", "")
            dv["auto"] = False
        self.run_build()

    def add_divider_at(self, e):
        """当該筆の外周の辺の途中に、隣接地どうしの境の線を足す（辺に直角に外向き）"""
        tf = core.Transform(*self.res.tf)
        pm = self.pj.point_map()
        tg = neighbors.target_from_project(self.pj)
        outer = neighbors.outer_ring(tg)
        if len(outer) < 3:
            return
        p = self._to_paper(e.x, e.y)
        X, Y = tf.to_map(*p)
        best = None
        for i in range(len(outer)):
            a, b = outer[i], outer[(i + 1) % len(outer)]
            pa, pb = (float(pm[a].x), float(pm[a].y)), (float(pm[b].x), float(pm[b].y))
            d = neighbors.seg_dist((X, Y), pa, pb)
            if best is None or d < best[0]:
                best = (d, pa, pb)
        d, pa, pb = best
        if d * 1000 / tf.scale > 4.0:
            messagebox.showinfo(APP, "当該筆の外周の辺の近くで右クリックしてください。")
            return
        L = math.dist(pa, pb)
        ux, uy = (pb[0] - pa[0]) / L, (pb[1] - pa[1]) / L
        t = min(max((X - pa[0]) * ux + (Y - pa[1]) * uy, 0.0), L)
        ax, ay = pa[0] + ux * t, pa[1] + uy * t
        nx, ny = -uy, ux                                   # 外向きの法線
        if any(neighbors.in_poly((ax + nx * 0.3, ay + ny * 0.3), r) for r in tg.rings):
            nx, ny = -nx, -ny
        nbs = [lab for lab in self.res.labels if lab["kind"] == "nb"]
        owner = ""
        if nbs:
            near = min(nbs, key=lambda lab: math.dist(lab["pos"], p))
            pc = next((q for q in self.pj.parcels if q.role == "隣接" and core.nb_label_key(q) == near["key"]), None)
            owner = pc.chiban if pc else ""
        if not owner:
            messagebox.showinfo(APP, "隣接地がありません。先に隣接地を入れてください。")
            return
        self.pj.dividers.append(dict(owner=owner, x=round(ax, 3), y=round(ay, 3),
                                     az=round(math.degrees(math.atan2(ny, nx)) % 360, 2),
                                     len_mm=float(self.pj.header.hige_mm or 7.0), gap_mm=1.0, auto=False))
        self.run_build()
        self.status.set("隣接地どうしの境の線を足しました（先のひし形をドラッグ、ダブルクリックで数値入力）")

    def _hige_drag_value(self, e):
        """ドラッグ中のカーソル位置から（方位角[度], 長さ[mm]）。Shift は長さ、Ctrl は向きをそのまま"""
        d = self._hdrag
        hg = d["h"]
        st = hg.get("anchor", hg["start"])         # 境の線は辺上の起点から測る
        px, py = self._to_paper(e.x, e.y)
        dx, dy = px - st[0], py - st[1]
        cur_dx, cur_dy = hg["end"][0] - st[0], hg["end"][1] - st[1]
        az = math.degrees(math.atan2(dx, dy)) % 360 if not d["ctrl"] else math.degrees(math.atan2(cur_dx, cur_dy)) % 360
        if d["ctrl"]:          # 向きはそのまま：今の向きへの投影を長さにする
            t = math.radians(az)
            mm = dx * math.sin(t) + dy * math.cos(t)
        elif d["shift"]:
            mm = math.hypot(cur_dx, cur_dy)
        else:
            mm = math.hypot(dx, dy)
        # 用紙上の向き → 方位角（図形を回しているときはその分を足す）
        az = (az + (self.res.rot if self.res else 0.0)) % 360
        return round(az * 2) / 2, max(1.0, round(mm * 2) / 2)

    def _on_double(self, e):
        dv = self._div_at(e.x, e.y)
        if dv:
            self.edit_divider(dv["idx"])
            return
        hg = self._hige_at(e.x, e.y)
        if hg:
            self.edit_hige(hg)
        else:
            self.edit_label()

    def edit_hige(self, hg):
        ov = self.pj.hige_overrides.get(hg["key"]) or {}
        d = EditDialog(self, f"ヒゲ線（筆界点 {hg['at']}）", [
            ("長さ mm（空欄＝基本情報の長さ）", f"{ov['mm']:.1f}" if ov.get("mm") else "", None),
            ("方位 度（北から時計回り。空欄＝地図・図面の向き）", f"{ov['az']:.1f}" if ov.get("az") is not None else "", None),
            ("", "このまま", ["このまま", "元に戻す"])])
        if not d.result:
            return
        if d.result[2] == "元に戻す":
            self.pj.hige_overrides.pop(hg["key"], None)
        else:
            try:
                mm = float(d.result[0]) if d.result[0] else None
                az = float(d.result[1]) % 360 if d.result[1] else None
            except ValueError:
                messagebox.showerror(APP, "長さと方位は数値で入れてください。")
                return
            if mm is not None and not 0.5 <= mm <= 60:
                messagebox.showerror(APP, "長さは 0.5〜60mm で入れてください。")
                return
            if mm is None and az is None:
                self.pj.hige_overrides.pop(hg["key"], None)
            else:
                self.pj.hige_overrides[hg["key"]] = dict(mm=mm, az=az)
        self.run_build()

    def _context_menu(self, e):
        m = tk.Menu(self, tearoff=0)
        dv = self._div_at(e.x, e.y)
        hg = None if dv else self._hige_at(e.x, e.y)
        if dv:
            m.add_command(label="隣接地の境の線の向き・長さを入力…", command=lambda: self.edit_divider(dv["idx"]))
            m.add_command(label="この境の線を消す",
                          command=lambda: (self.pj.dividers.pop(dv["idx"]), self.run_build()))
        elif hg:
            m.add_command(label=f"ヒゲ線（{hg['at']}）の長さ・向きを入力…", command=lambda: self.edit_hige(hg))
            if hg["edited"]:
                m.add_command(label="このヒゲ線を元に戻す",
                              command=lambda: (self.pj.hige_overrides.pop(hg["key"], None), self.run_build()))
        else:
            p = self._to_paper(e.x, e.y)
            hit = None
            for lab in (self.res.labels if self.res and self.page_idx == 0 else []):
                if self._inside(p, lab["box"]) and (hit is None or lab["h"] < hit["h"]):
                    hit = lab
            if not hit:
                if self.res and self.res.tf:
                    m.add_command(label="ここに隣接地どうしの境の線を足す（辺に当てない）",
                                  command=lambda: self.add_divider_at(e))
                    m.tk_popup(e.x_root, e.y_root)
                    m.grab_release()
                return
            self.sel_key = hit["key"]
            self._show_sel()
            self.draw_preview()
            m.add_command(label="引出線を外す" if hit["leader"] else "引出線で外へ出す", command=self.toggle_leader)
            m.add_command(label="編集…", command=self.edit_label)
            m.add_command(label="この注記を元に戻す", command=self.reset_sel)
        if self.pj.hige_overrides:
            m.add_separator()
            m.add_command(label=f"手で直したヒゲ線 {len(self.pj.hige_overrides)} 本をすべて元に戻す",
                          command=lambda: (self.pj.hige_overrides.clear(), self.run_build()))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def toggle_leader(self):
        """選んだ注記に引出線を付けて空いている所へ出す（付いていれば外して対象のそばへ戻す）"""
        lab = self._sel_label()
        if not lab:
            self.status.set("引出線にする注記（辺長など）をクリックして選んでください")
            return
        self.run_build(place=(lab["key"], not lab["leader"]))
        self._show_sel()
        new = self._sel_label()
        if new and new["leader"]:
            self.status.set(f"「{lab['text']}」を引出線で外へ出しました（ドラッグで位置を変えられます）")

    def _nudge(self, d, step):
        if self._sel_label():
            self.adjust_sel(move=(d[0] * step, d[1] * step))
        return "break"

    # ------------------------------------------------------------ 注記の手動調整
    def _to_paper(self, cx, cy):
        return ((cx - self._vox) / self._vk, render.PAPER_H - (cy - self._voy) / self._vk)

    def _sel_label(self):
        if not (self.res and self.sel_key):
            return None
        return next((l for l in self.res.labels if l["key"] == self.sel_key), None)

    @staticmethod
    def _inside(pt, poly):
        x, y = pt
        n, inside = len(poly), False
        for i in range(n):
            (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % n]
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                inside = not inside
        return inside

    def _on_press(self, e):
        self.canvas.focus_set()
        if not self.pages:
            return
        dv = self._div_at(e.x, e.y)
        if dv:
            self._hdrag = dict(h=dv, x=e.x, y=e.y, shift=bool(e.state & 0x0001), ctrl=bool(e.state & 0x0004), div=True)
            self.status.set("隣接地の境の線：ドラッグで長さと向き（Shift＝向きだけ、Ctrl＝長さだけ）、ダブルクリックで数値入力")
            return
        hg = self._hige_at(e.x, e.y)
        if hg:
            self._hdrag = dict(h=hg, x=e.x, y=e.y, shift=bool(e.state & 0x0001), ctrl=bool(e.state & 0x0004))
            self.status.set("ヒゲ線：ドラッグで長さと向き（Shift＝向きだけ、Ctrl＝長さだけ）、ダブルクリックで数値入力")
            return
        hit = None
        if self.res and self.page_idx == 0:
            p = self._to_paper(e.x, e.y)
            for lab in self.res.labels:      # 小さい注記を優先して拾う
                if self._inside(p, lab["box"]) and (hit is None or lab["h"] < hit["h"]):
                    hit = lab
        if hit is None:                      # 何もない所の左ドラッグはパン（選択は解除しない）
            self._pan_start(e)
            return
        p = self._to_paper(e.x, e.y)
        self.sel_key = hit["key"]
        self._drag = (e.x, e.y, p) if hit else None
        self._show_sel()
        self.draw_preview()

    def _on_drag(self, e):
        if self._hdrag:
            az, mm = self._hige_drag_value(e)
            hg = self._hdrag["h"]
            k = self._vk
            st = hg.get("anchor", hg["start"])
            sx, sy = self._vox + st[0] * k, self._voy + (render.PAPER_H - st[1]) * k
            t = math.radians(az - (self.res.rot if self.res else 0.0))
            ex, ey = sx + math.sin(t) * mm * k, sy - math.cos(t) * mm * k
            self.canvas.delete("rubber")
            self.canvas.create_line(sx, sy, ex, ey, fill="#e65100", width=2, tags="rubber")
            self.status.set(f"ヒゲ線　長さ {mm:.1f}mm　方位 {az:.1f}°")
        elif self._pan:
            self._pan_move(e)
        elif self._drag:
            x0, y0, _ = self._drag
            self.canvas.move("sel", e.x - x0, e.y - y0)
            self._drag = (e.x, e.y, self._drag[2])

    def _on_release(self, e):
        if self._hdrag:
            d, self._hdrag = self._hdrag, None
            self.canvas.delete("rubber")
            if abs(e.x - d["x"]) < 3 and abs(e.y - d["y"]) < 3:
                return          # クリックだけ
            self._hdrag = d
            az, mm = self._hige_drag_value(e)
            self._hdrag = None
            if d.get("div"):
                dv = self.pj.dividers[d["h"]["idx"]]
                if not d["ctrl"]:
                    dv["az"] = az
                if not d["shift"]:
                    dv["len_mm"] = max(1.0, round(mm - float(dv.get("gap_mm", 1.0)), 1))
                dv["auto"] = False            # 手で直したものは隣接地の取り直しで消さない
                self.run_build()
                self.status.set(f"隣接地の境の線を {dv['len_mm']:.1f}mm、方位 {dv['az']:.1f}° にしました")
                return
            ov = dict(self.pj.hige_overrides.get(d["h"]["key"]) or {})
            if not d["ctrl"]:
                ov["az"] = az
            if not d["shift"]:
                ov["mm"] = mm
            self.pj.hige_overrides[d["h"]["key"]] = ov
            self.run_build()
            self.status.set(f"ヒゲ線（{d['h']['at']}）を {ov.get('mm') or self.pj.header.hige_mm:.1f}mm"
                            + (f"、方位 {ov['az']:.1f}°" if ov.get("az") is not None else "") + " にしました")
            return
        if self._pan:
            self._pan_end(e)
            return
        if not self._drag:
            return
        p0 = self._drag[2]
        p1 = self._to_paper(e.x, e.y)
        self._drag = None
        du, dv = p1[0] - p0[0], p1[1] - p0[1]
        if abs(du) < 0.3 and abs(dv) < 0.3:
            return      # クリックだけ
        self.adjust_sel(move=(du, dv))

    def _show_sel(self):
        lab = self._sel_label()
        if not lab:
            self.v_sel.set("注記をクリックで選択、ドラッグで移動")
            return
        kind = {"pt": "点名", "dist": "辺長", "chiban": "地番", "nb": "隣接地番", "ctrl": "基準点名", "kokyu": "恒久的地物名"}
        st = "（手動）" if lab["pinned"] else ""
        self.v_sel.set(f"選択中：{kind.get(lab['kind'], '')}「{lab['text']}」 {lab['h']:.1f}mm{st}")

    def adjust_sel(self, move=None, dh=0.0, toggle_leader=False):
        lab = self._sel_label()
        if not lab:
            return
        ov = dict(du=lab["pos"][0] - lab["anchor"][0], dv=lab["pos"][1] - lab["anchor"][1],
                  h=lab["h"], rot=lab["rot"], base=lab["base"], leader=lab["leader"])
        if move:
            ov["du"] += move[0]
            ov["dv"] += move[1]
        if dh:
            ov["h"] = round(min(6.0, max(1.0, ov["h"] + dh)), 2)
        if toggle_leader:
            ov["leader"] = not ov["leader"]
        ov["du"], ov["dv"] = round(ov["du"], 2), round(ov["dv"], 2)
        self.pj.label_overrides[lab["key"]] = ov
        self.run_build()
        self._show_sel()

    def edit_label(self):
        """選んだ注記を数値で編集。隣接地番は地番・符号・書く文字・削除も"""
        lab = self._sel_label()
        if not lab:
            self.status.set("編集する注記をプレビューでクリックして選んでください")
            return
        pc = None
        if lab["kind"] == "nb":
            pc = next((p for p in self.pj.parcels if p.role == "隣接" and core.nb_label_key(p) == lab["key"]), None)
        fields = []
        if pc:
            fields += [("地番", pc.chiban, None), ("符号（4字以内）", pc.fugou, None),
                       ("図面に書く文字（空欄＝地番どおり。例：道路、水路。28字まで）", pc.label_text, None)]
        fields += [("文字の高さ mm", f"{lab['h']:.1f}", None), ("回転 度（左回り）", f"{lab['rot']:.1f}", None)]
        if pc:
            fields += [("この隣接地", "残す", ["残す", "削除する"])]
        kind = {"pt": "点名", "dist": "辺長", "chiban": "地番", "nb": "隣接地番", "ctrl": "基準点名", "kokyu": "恒久的地物名"}
        d = EditDialog(self, f"{kind.get(lab['kind'], '注記')}「{lab['text']}」の編集", fields)
        if not d.result:
            return
        r = d.result
        if pc and r[-1] == "削除する":
            if not messagebox.askyesno(APP, f"隣接地「{lab['text']}」とそのヒゲ線を図面から削除しますか？"):
                return
            self._record_nb_edit(pc, deleted=True)
            self.pj.label_overrides.pop(lab["key"], None)
            self.pj.parcels.remove(pc)
            self._drop_unused_dirs()
            self.sel_key = None
            self.refresh_parcels()
            self.refresh_points()
            self.run_build()
            self._show_sel()
            return
        hr = r[3:5] if pc else r[0:2]
        try:
            h_new = round(min(6.0, max(1.0, float(hr[0]))), 2)
            rot_new = float(hr[1]) % 360
        except ValueError:
            messagebox.showerror(APP, "文字の高さと回転は数値で入れてください。")
            return
        key = lab["key"]
        if pc:
            if not r[0] and not r[2]:
                messagebox.showerror(APP, "地番か図面に書く文字のどちらかは入れてください。")
                return
            if len(r[1]) > 4:
                messagebox.showerror(APP, "符号は4字以内です。")
                return
            pc.chiban, pc.fugou, pc.label_text = r[0], r[1], r[2]
            self._after_nb_edit(pc, key)
            key = core.nb_label_key(pc)
            self.refresh_parcels()
        if abs(h_new - lab["h"]) > 1e-6 or abs(rot_new - lab["rot"] % 360) > 1e-6:
            ov = self.pj.label_overrides.get(key) or dict(
                du=round(lab["pos"][0] - lab["anchor"][0], 2), dv=round(lab["pos"][1] - lab["anchor"][1], 2),
                h=lab["h"], rot=lab["rot"], base=lab["base"], leader=lab["leader"])
            ov["h"], ov["rot"] = h_new, rot_new
            self.pj.label_overrides[key] = ov
        self.sel_key = key
        self.run_build()
        self._show_sel()

    def reset_sel(self):
        if self.sel_key and self.sel_key in self.pj.label_overrides:
            del self.pj.label_overrides[self.sel_key]
            self.run_build()
            self._show_sel()

    def auto_fix(self):
        res = self.run_build(resolve="store")
        if res:
            self.status.set(f"重なっていた注記を {res.moved} 件動かしました（位置はプロジェクトに保存）")
            self._show_sel()

    def clear_overrides(self):
        if self.pj.label_overrides and messagebox.askyesno(
                APP, f"手で調整した注記 {len(self.pj.label_overrides)} 件をすべて既定の位置に戻しますか？"):
            self.pj.label_overrides.clear()
            self.run_build()
            self._show_sel()

    def save_png(self):
        if not self.pages:
            return
        p = filedialog.asksaveasfilename(defaultextension=".png", filetypes=[("PNG", "*.png")])
        if p:
            try:
                outs = render.to_png(self.pages, os.path.splitext(p)[0])
                self.status.set("PNG：" + "、".join(outs))
            except ImportError:
                messagebox.showerror(APP, "PNG 保存には Pillow が必要です（pip install pillow）")


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
