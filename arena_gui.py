#!/usr/bin/env python3
"""arena_gui.py - watch two chess bots fight on a real board (window).

Put this file in the SAME folder as arena.py, bestmoveag.py (and bestmove.py for the old style).
Run:
    python arena_gui.py
    python arena_gui.py "C:\\path\\to\\stockfish.exe"
"""
import math
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

import arena                      # reuses Player, helpers (needs bestmoveag.py)

ag = arena.ag
SQ = 64                           # square size in pixels
LIGHT, DARK = "#f0d9b5", "#b58863"
HILITE = "#f7ec74"
GLYPH = {"K": "\u265a", "Q": "\u265b", "R": "\u265c", "B": "\u265d", "N": "\u265e", "P": "\u265f"}


# ------------------------------------------------------------ background game thread
def run_match(exe, cfg, games, book, adj, q, ctl):
    a = b = None
    try:
        threads = max(1, (os.cpu_count() or 2) // 2)
        a = arena.Player(threads=threads, exe=exe, **cfg[0])
        b = arena.Player(threads=threads, exe=exe, **cfg[1])
        pgn = os.path.join(arena.HERE, "arena_games.pgn")
        for g in range(games):
            if ctl["stop"].is_set():
                break
            white, black = (a, b) if g % 2 == 0 else (b, a)
            result, reason, sans = play(white, black, g + 1, games, book, adj, q, ctl)
            if result == "1-0":
                white.score += 1; white.w += 1; black.l += 1
                msg = "%s (White) wins" % white.name
            elif result == "0-1":
                black.score += 1; black.w += 1; white.l += 1
                msg = "%s (Black) wins" % black.name
            elif result == "*":
                msg = "Stopped"
            else:
                white.score += .5; black.score += .5; white.d += 1; black.d += 1
                msg = "Draw"
            if result != "*":
                arena.save_pgn(pgn, white, black, result, reason, sans, g + 1)
            q.put(("over", "Game %d: %s  [%s]" % (g + 1, msg, reason),
                   [(p.name, p.score, p.w, p.d, p.l) for p in (a, b)]))
            if result == "*":
                break
            time.sleep(1.5)
    except Exception as e:                      # show errors in the window
        q.put(("error", str(e)))
    finally:
        for p in (a, b):
            if p:
                p.close()
        q.put(("done",))


def play(white, black, gno, gtotal, book_plies, adjudicate, q, ctl, max_plies=400):
    board = ag.Board()
    start_fen = ag.START_FEN
    ucis, sans = [], []
    seen = {arena.pos_key(board): 1}
    big_run, big_side = 0, 0
    white.new_game()
    black.new_game()
    q.put(("start", gno, gtotal, white.name, black.name, white.info(), black.info()))
    q.put(("board", board.sq[:], None, sans[:], "", 0))
    while True:
        while ctl["pause"].is_set() and not ctl["stop"].is_set():
            time.sleep(0.1)
        if ctl["stop"].is_set():
            return "*", "stopped", sans
        legal = board.legal()
        mover = white if board.white else black
        if not legal:
            if board.in_check():
                return ("0-1" if board.white else "1-0"), "checkmate", sans
            return "1/2-1/2", "stalemate", sans
        if board.half >= 100:
            return "1/2-1/2", "50-move rule", sans
        if seen[arena.pos_key(board)] >= 3:
            return "1/2-1/2", "threefold repetition", sans
        if arena.insufficient(board):
            return "1/2-1/2", "not enough pieces", sans
        if len(ucis) >= max_plies:
            return "1/2-1/2", "too long", sans

        q.put(("think", "%s (%s) is thinking..." % ("White" if board.white else "Black", mover.name)))
        best, infos, pick_k, note = mover.choose(board, start_fen, ucis, len(ucis), book_plies)
        move = next((m for m in legal if board.uci(m) == best), None)
        if move is None:
            move = legal[0]
            best = board.uci(move)
        num, txt = arena.white_view(infos.get(pick_k, infos.get(1, "")), board.white)
        san = board.san(move)
        sans.append(san)
        ucis.append(best)
        board.push(move)
        key = arena.pos_key(board)
        seen[key] = seen.get(key, 0) + 1
        text = "%s: %s   eval %s%s" % (mover.name, san, txt, ("   [" + note + "]") if note else "")
        q.put(("board", board.sq[:], (move[0], move[1]), sans[:], text, num))
        time.sleep(ctl["delay"][0])

        if adjudicate:
            side = 1 if num >= 1000 else (-1 if num <= -1000 else 0)
            if side != 0 and side == big_side:
                big_run += 1
            else:
                big_side, big_run = side, (1 if side != 0 else 0)
            if big_run >= 8:
                return ("1-0" if side > 0 else "0-1"), "adjudicated (huge advantage)", sans


# ------------------------------------------------------------ window
class App:
    def __init__(self, root, exe):
        self.root, self.exe = root, exe
        self.q = queue.Queue()
        self.ctl = None
        self.worker = None
        root.title("Chess Arena")
        root.configure(bg="#2b2b2b")
        self.sq = [None] * 64
        self.last = None

        left = tk.Frame(root, bg="#2b2b2b")
        left.grid(row=0, column=0, padx=10, pady=10)
        self.top_name = tk.Label(left, text="Black", fg="white", bg="#2b2b2b", font=("Arial", 12, "bold"))
        self.top_name.grid(row=0, column=1, sticky="w")
        self.bar = tk.Canvas(left, width=18, height=SQ * 8, bg="#444", highlightthickness=0)
        self.bar.grid(row=1, column=0, padx=(0, 6))
        self.cv = tk.Canvas(left, width=SQ * 8, height=SQ * 8, highlightthickness=0)
        self.cv.grid(row=1, column=1)
        self.bot_name = tk.Label(left, text="White", fg="white", bg="#2b2b2b", font=("Arial", 12, "bold"))
        self.bot_name.grid(row=2, column=1, sticky="w")
        self.status = tk.Label(left, text="Set the bots on the right, then press Start.",
                               fg="#ddd", bg="#2b2b2b", wraplength=SQ * 8, justify="left")
        self.status.grid(row=3, column=1, sticky="w", pady=(4, 0))

        right = tk.Frame(root, bg="#2b2b2b")
        right.grid(row=0, column=1, padx=(0, 10), pady=10, sticky="n")
        self.vars = []
        aggr_choices = ["off"] + (["old"] if arena.old is not None else []) + [str(i) for i in range(1, 11)]
        for i, (title, defaults) in enumerate((("Bot A", ("New aggr 5", "5", 0, 0)),
                                               ("Bot B", ("Old aggr" if arena.old else "Normal",
                                                          "old" if arena.old else "off", 0, 0)))):
            box = tk.LabelFrame(right, text=title, fg="white", bg="#2b2b2b", padx=6, pady=4)
            box.pack(fill="x", pady=3)
            v = dict(name=tk.StringVar(value=defaults[0]), aggr=tk.StringVar(value=defaults[1]),
                     mist=tk.StringVar(value=str(defaults[2])), elo=tk.StringVar(value=str(defaults[3])))
            for r, (lab, widget) in enumerate((
                    ("Name", ttk.Entry(box, textvariable=v["name"], width=16)),
                    ("Aggressive", ttk.Combobox(box, textvariable=v["aggr"], values=aggr_choices,
                                                width=6, state="readonly")),
                    ("Mistake %", ttk.Spinbox(box, from_=0, to=100, textvariable=v["mist"], width=6)),
                    ("Elo (0=full)", ttk.Spinbox(box, from_=0, to=3190, increment=100,
                                                 textvariable=v["elo"], width=6)))):
                tk.Label(box, text=lab, fg="#ddd", bg="#2b2b2b").grid(row=r, column=0, sticky="w")
                widget.grid(row=r, column=1, sticky="w", padx=4, pady=1)
            self.vars.append(v)

        opt = tk.LabelFrame(right, text="Match", fg="white", bg="#2b2b2b", padx=6, pady=4)
        opt.pack(fill="x", pady=3)
        self.secs = tk.StringVar(value="0.5")
        self.games = tk.StringVar(value="2")
        self.book = tk.StringVar(value="6")
        self.adj = tk.BooleanVar(value=True)
        for r, (lab, var, lo, hi) in enumerate((("Sec per move", self.secs, 0.1, 30),
                                                ("Games", self.games, 1, 100),
                                                ("Random opening plies", self.book, 0, 20))):
            tk.Label(opt, text=lab, fg="#ddd", bg="#2b2b2b").grid(row=r, column=0, sticky="w")
            ttk.Spinbox(opt, from_=lo, to=hi, increment=0.1 if lo < 1 else 1,
                        textvariable=var, width=6).grid(row=r, column=1, padx=4, pady=1)
        tk.Checkbutton(opt, text="Stop early if hugely ahead", variable=self.adj, fg="#ddd",
                       bg="#2b2b2b", selectcolor="#444", activebackground="#2b2b2b",
                       activeforeground="#ddd").grid(row=3, column=0, columnspan=2, sticky="w")
        tk.Label(opt, text="Watch delay (sec)", fg="#ddd", bg="#2b2b2b").grid(row=4, column=0, sticky="w")
        self.delay = tk.Scale(opt, from_=0, to=3, resolution=0.1, orient="horizontal", length=110,
                              bg="#2b2b2b", fg="#ddd", highlightthickness=0)
        self.delay.set(0.4)
        self.delay.grid(row=4, column=1)

        btns = tk.Frame(right, bg="#2b2b2b")
        btns.pack(fill="x", pady=4)
        self.b_start = ttk.Button(btns, text="Start", command=self.start)
        self.b_pause = ttk.Button(btns, text="Pause", command=self.pause, state="disabled")
        self.b_stop = ttk.Button(btns, text="Stop", command=self.stop, state="disabled")
        for b in (self.b_start, self.b_pause, self.b_stop):
            b.pack(side="left", padx=2)

        self.score = tk.Label(right, text="Score: -", fg="#9f9", bg="#2b2b2b", justify="left",
                              font=("Consolas", 10))
        self.score.pack(anchor="w", pady=2)
        self.moves = tk.Text(right, width=34, height=9, bg="#1e1e1e", fg="#ddd", wrap="word",
                             font=("Consolas", 10), state="disabled")
        self.moves.pack(pady=2)

        self.draw()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(50, self.poll)

    # ---- drawing
    def draw(self, num=0):
        c = self.cv
        c.delete("all")
        for r in range(8):
            for f in range(8):
                i = r * 8 + f
                x, y = f * SQ, (7 - r) * SQ
                col = LIGHT if (r + f) % 2 == 1 else DARK
                if self.last and i in self.last:
                    col = HILITE
                c.create_rectangle(x, y, x + SQ, y + SQ, fill=col, outline=col)
                p = self.sq[i]
                if p:
                    fill = "#ffffff" if p.isupper() else "#111111"
                    edge = "#111111" if p.isupper() else "#dddddd"
                    cx, cy = x + SQ // 2, y + SQ // 2 + 2
                    font = ("Segoe UI Symbol", 36)
                    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
                        c.create_text(cx + dx, cy + dy, text=GLYPH[p.upper()], font=font, fill=edge)
                    c.create_text(cx, cy, text=GLYPH[p.upper()], font=font, fill=fill)
        for f in range(8):
            c.create_text(f * SQ + SQ - 7, SQ * 8 - 8, text="abcdefgh"[f], fill="#555", font=("Arial", 8))
        for r in range(8):
            c.create_text(7, (7 - r) * SQ + 8, text=str(r + 1), fill="#555", font=("Arial", 8))
        # eval bar (white share from the bottom)
        share = 1 / (1 + math.exp(-max(-3000, min(3000, num)) / 250.0))
        h = SQ * 8
        self.bar.delete("all")
        self.bar.create_rectangle(0, 0, 18, h, fill="#222", outline="")
        self.bar.create_rectangle(0, h * (1 - share), 18, h, fill="#eee", outline="")

    def set_moves(self, sans):
        parts = []
        for i, s in enumerate(sans):
            parts.append(("%d. " % (i // 2 + 1) if i % 2 == 0 else "") + s)
        self.moves.configure(state="normal")
        self.moves.delete("1.0", "end")
        self.moves.insert("end", " ".join(parts))
        self.moves.see("end")
        self.moves.configure(state="disabled")

    # ---- events from the game thread
    def poll(self):
        try:
            while True:
                ev = self.q.get_nowait()
                kind = ev[0]
                if kind == "start":
                    _, g, gt, wn, bn, wi, bi = ev
                    self.bot_name.configure(text="White: %s  (%s)" % (wn, wi))
                    self.top_name.configure(text="Black: %s  (%s)" % (bn, bi))
                    self.root.title("Chess Arena - game %d of %d" % (g, gt))
                elif kind == "board":
                    _, self.sq, self.last, sans, text, num = ev
                    self.draw(num)
                    self.set_moves(sans)
                    if text:
                        self.status.configure(text=text)
                elif kind == "think":
                    self.status.configure(text=self.status.cget("text").split("\n")[0] + "\n" + ev[1])
                elif kind == "over":
                    self.status.configure(text=ev[1])
                    self.score.configure(text="\n".join(
                        "%-18s %4.1f pts (W%d D%d L%d)" % (n[:18], s, w, d, l) for n, s, w, d, l in ev[2]))
                elif kind == "error":
                    messagebox.showerror("Arena error", ev[1])
                elif kind == "done":
                    self.b_start.configure(state="normal")
                    self.b_pause.configure(state="disabled", text="Pause")
                    self.b_stop.configure(state="disabled")
        except queue.Empty:
            pass
        if self.ctl:
            self.ctl["delay"][0] = float(self.delay.get())
        self.root.after(50, self.poll)

    # ---- buttons
    def read_cfg(self):
        cfg = []
        for v in self.vars:
            a = v["aggr"].get()
            aggr = a if a in ("off", "old") else int(a)
            cfg.append(dict(name=v["name"].get() or "Bot", aggr=aggr,
                            mistake=float(v["mist"].get() or 0), elo=int(float(v["elo"].get() or 0)),
                            secs=float(self.secs.get())))
        return cfg

    def start(self):
        try:
            cfg = self.read_cfg()
            games, book = int(float(self.games.get())), int(float(self.book.get()))
        except ValueError:
            messagebox.showerror("Settings", "Please check the numbers.")
            return
        self.ctl = dict(stop=threading.Event(), pause=threading.Event(), delay=[float(self.delay.get())])
        self.score.configure(text="Score: -")
        self.status.configure(text="Starting engines...")
        self.b_start.configure(state="disabled")
        self.b_pause.configure(state="normal", text="Pause")
        self.b_stop.configure(state="normal")
        self.worker = threading.Thread(target=run_match, daemon=True,
                                       args=(self.exe, cfg, games, book, self.adj.get(), self.q, self.ctl))
        self.worker.start()

    def pause(self):
        if not self.ctl:
            return
        if self.ctl["pause"].is_set():
            self.ctl["pause"].clear()
            self.b_pause.configure(text="Pause")
        else:
            self.ctl["pause"].set()
            self.b_pause.configure(text="Resume")

    def stop(self):
        if self.ctl:
            self.ctl["stop"].set()
            self.ctl["pause"].clear()
            self.status.configure(text="Stopping after this move...")

    def close(self):
        self.stop()
        self.root.after(300, self.root.destroy)


def main():
    exe = ag.find_stockfish(sys.argv[1] if len(sys.argv) > 1 else None)
    if not exe:
        print('Could not find Stockfish. Run:  python arena_gui.py "C:\\path\\to\\stockfish.exe"')
        return 1
    root = tk.Tk()
    App(root, exe)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
