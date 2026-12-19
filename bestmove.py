#!/usr/bin/env python3
"""
bestmove.py - paste chess moves, get Stockfish's best move.

No extra packages needed (pure Python 3.8+).

Usage (Windows, in the folder with this file):
    python bestmove.py
    python bestmove.py "C:\\path\\to\\stockfish.exe"

It asks if you are White or Black. Then you only type your OPPONENT's moves;
it works out and prints YOUR move each time.

Commands:  new   = start a fresh game
           me <move> = you played a different move than the engine's; replaces it
           undo  = take back the last move
           fen <fen> = start from a position
           quit  = exit
Pasting a whole game again from move 1 also works (it restarts automatically).
"""
import os
import re
import subprocess
import shutil
import sys
import threading
import queue
import random

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
FILES = "abcdefgh"

class Board:
    """Minimal chess rules: legal moves, SAN in/out. Squares 0..63, a1=0."""

    def __init__(self, fen=START_FEN):
        self.set_fen(fen)

    def set_fen(self, fen):
        parts = fen.split()
        if len(parts) < 4:
            raise ValueError("bad FEN")
        self.sq = [None] * 64
        rows = parts[0].split("/")
        if len(rows) != 8:
            raise ValueError("bad FEN")
        for r, row in enumerate(rows):
            f = 0
            for ch in row:
                if ch.isdigit():
                    f += int(ch)
                else:
                    self.sq[(7 - r) * 8 + f] = ch
                    f += 1
        self.white = parts[1] == "w"
        self.castle = set(parts[2]) - {"-"}
        self.ep = None if parts[3] == "-" else self._sqi(parts[3])
        self.half = int(parts[4]) if len(parts) > 4 else 0
        self.full = int(parts[5]) if len(parts) > 5 else 1

    @staticmethod
    def _sqi(name):
        return FILES.index(name[0]) + 8 * (int(name[1]) - 1)

    @staticmethod
    def name(i):
        return FILES[i % 8] + str(i // 8 + 1)

    def copy(self):
        b = Board.__new__(Board)
        b.sq = self.sq[:]
        b.white = self.white
        b.castle = set(self.castle)
        b.ep = self.ep
        b.half = self.half
        b.full = self.full
        return b

    def is_mine(self, p):
        return p is not None and p.isupper() == self.white

    def attacked(self, target, by_white):
        tf, tr = target % 8, target // 8
        # pawns
        pr = tr - 1 if by_white else tr + 1
        for df in (-1, 1):
            f = tf + df
            if 0 <= f < 8 and 0 <= pr < 8:
                if self.sq[pr * 8 + f] == ("P" if by_white else "p"):
                    return True
        # knights
        n = "N" if by_white else "n"
        for df, dr in ((1, 2), (2, 1), (-1, 2), (-2, 1), (1, -2), (2, -1), (-1, -2), (-2, -1)):
            f, r = tf + df, tr + dr
            if 0 <= f < 8 and 0 <= r < 8 and self.sq[r * 8 + f] == n:
                return True
        # king
        k = "K" if by_white else "k"
        for df in (-1, 0, 1):
            for dr in (-1, 0, 1):
                if df or dr:
                    f, r = tf + df, tr + dr
                    if 0 <= f < 8 and 0 <= r < 8 and self.sq[r * 8 + f] == k:
                        return True
        # sliders
        rook = ("R", "Q") if by_white else ("r", "q")
        bish = ("B", "Q") if by_white else ("b", "q")
        for dirs, pieces in (((1, 0), (-1, 0), (0, 1), (0, -1)), rook), (((1, 1), (1, -1), (-1, 1), (-1, -1)), bish):
            for df, dr in dirs:
                f, r = tf + df, tr + dr
                while 0 <= f < 8 and 0 <= r < 8:
                    p = self.sq[r * 8 + f]
                    if p is not None:
                        if p in pieces:
                            return True
                        break
                    f += df
                    r += dr
        return False

    def king_sq(self, white):
        k = "K" if white else "k"
        return self.sq.index(k)

    def in_check(self, white=None):
        if white is None:
            white = self.white
        return self.attacked(self.king_sq(white), not white)

    def pseudo(self):
        moves = []
        for i, p in enumerate(self.sq):
            if not self.is_mine(p):
                continue
            f, r = i % 8, i // 8
            t = p.upper()
            if t == "P":
                d = 1 if self.white else -1
                start = 1 if self.white else 6
                last = 7 if self.white else 0
                r1 = r + d
                if 0 <= r1 < 8 and self.sq[r1 * 8 + f] is None:
                    self._pawn_add(moves, i, r1 * 8 + f, r1 == last)
                    if r == start and self.sq[(r + 2 * d) * 8 + f] is None:
                        moves.append((i, (r + 2 * d) * 8 + f, None))
                for df in (-1, 1):
                    nf = f + df
                    if 0 <= nf < 8 and 0 <= r1 < 8:
                        to = r1 * 8 + nf
                        tp = self.sq[to]
                        if (tp is not None and not self.is_mine(tp)) or to == self.ep:
                            self._pawn_add(moves, i, to, r1 == last)
            elif t in "NK":
                steps = ((1, 2), (2, 1), (-1, 2), (-2, 1), (1, -2), (2, -1), (-1, -2), (-2, -1)) if t == "N" else \
                    tuple((a, b) for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b)
                for df, dr in steps:
                    nf, nr = f + df, r + dr
                    if 0 <= nf < 8 and 0 <= nr < 8:
                        to = nr * 8 + nf
                        if not self.is_mine(self.sq[to]):
                            moves.append((i, to, None))
                if t == "K":
                    self._castles(moves, i)
            else:
                dirs = []
                if t in "RQ":
                    dirs += [(1, 0), (-1, 0), (0, 1), (0, -1)]
                if t in "BQ":
                    dirs += [(1, 1), (1, -1), (-1, 1), (-1, -1)]
                for df, dr in dirs:
                    nf, nr = f + df, r + dr
                    while 0 <= nf < 8 and 0 <= nr < 8:
                        to = nr * 8 + nf
                        tp = self.sq[to]
                        if tp is None:
                            moves.append((i, to, None))
                        else:
                            if not self.is_mine(tp):
                                moves.append((i, to, None))
                            break
                        nf += df
                        nr += dr
        return moves

    @staticmethod
    def _pawn_add(moves, frm, to, promo):
        if promo:
            for pc in "qrbn":
                moves.append((frm, to, pc))
        else:
            moves.append((frm, to, None))

    def _castles(self, moves, i):
        w = self.white
        home = 4 if w else 60
        if i != home or self.in_check():
            return
        enemy = not w
        base = 0 if w else 56
        if ("K" if w else "k") in self.castle:
            if self.sq[base + 5] is None and self.sq[base + 6] is None and \
               self.sq[base + 7] == ("R" if w else "r") and \
               not self.attacked(base + 5, enemy) and not self.attacked(base + 6, enemy):
                moves.append((i, base + 6, None))
        if ("Q" if w else "q") in self.castle:
            if self.sq[base + 1] is None and self.sq[base + 2] is None and self.sq[base + 3] is None and \
               self.sq[base + 0] == ("R" if w else "r") and \
               not self.attacked(base + 3, enemy) and not self.attacked(base + 2, enemy):
                moves.append((i, base + 2, None))

    def legal(self):
        out = []
        for m in self.pseudo():
            b = self.copy()
            b._apply(m)
            if not b.in_check(self.white):
                out.append(m)
        return out

    def _apply(self, m):
        frm, to, promo = m
        p = self.sq[frm]
        cap = self.sq[to]
        t = p.upper()
        new_ep = None
        if t == "P" and to == self.ep and cap is None and frm % 8 != to % 8:
            self.sq[to + (-8 if self.white else 8)] = None
        if t == "P" and abs(to - frm) == 16:
            new_ep = (frm + to) // 2
        if t == "K" and abs(to - frm) == 2:
            base = frm - 4
            if to > frm:
                self.sq[base + 5], self.sq[base + 7] = self.sq[base + 7], None
            else:
                self.sq[base + 3], self.sq[base + 0] = self.sq[base + 0], None
        self.sq[to] = (promo.upper() if self.white else promo) if promo else p
        self.sq[frm] = None
        # castling rights
        if t == "K":
            self.castle -= set("KQ" if self.white else "kq")
        for s, c in ((0, "Q"), (7, "K"), (56, "q"), (63, "k")):
            if frm == s or to == s:
                self.castle.discard(c)
        self.half = 0 if (t == "P" or cap is not None) else self.half + 1
        if not self.white:
            self.full += 1
        self.white = not self.white
        self.ep = new_ep

    def push(self, m):
        self._apply(m)

    def uci(self, m):
        return self.name(m[0]) + self.name(m[1]) + (m[2] or "")

    def san(self, m):
        frm, to, promo = m
        p = self.sq[frm]
        t = p.upper()
        if t == "K" and abs(to - frm) == 2:
            s = "O-O" if to > frm else "O-O-O"
        else:
            capture = self.sq[to] is not None or (t == "P" and frm % 8 != to % 8)
            if t == "P":
                s = (FILES[frm % 8] + "x" if capture else "") + self.name(to)
                if promo:
                    s += "=" + promo.upper()
            else:
                s = t
                others = [o for o in self.legal() if o[1] == to and o[0] != frm and self.sq[o[0]] == p]
                if others:
                    if all(o[0] % 8 != frm % 8 for o in others):
                        s += FILES[frm % 8]
                    elif all(o[0] // 8 != frm // 8 for o in others):
                        s += str(frm // 8 + 1)
                    else:
                        s += self.name(frm)
                s += ("x" if capture else "") + self.name(to)
        b = self.copy()
        b.push(m)
        if b.in_check():
            s += "#" if not b.legal() else "+"
        return s

    def describe(self, m):
        """Plain English, e.g. 'Knight from b1 to c3 (captures pawn)'."""
        frm, to, promo = m
        names = {"P": "Pawn", "N": "Knight", "B": "Bishop", "R": "Rook", "Q": "Queen", "K": "King"}
        t = self.sq[frm].upper()
        if t == "K" and abs(to - frm) == 2:
            side = "kingside" if to > frm else "queenside"
            return "Castle %s: King %s to %s, Rook moves too" % (side, self.name(frm), self.name(to))
        s = "%s from %s to %s" % (names[t], self.name(frm), self.name(to))
        victim = self.sq[to]
        if victim is not None:
            s += " (captures %s)" % names[victim.upper()].lower()
        elif t == "P" and frm % 8 != to % 8:
            s += " (captures pawn en passant)"
        if promo:
            s += " (promotes to %s)" % names[promo.upper()].lower()
        return s

    def _exact_san(self, text):
        """Only an exact SAN/UCI match, no guessing. None if not found."""
        clean = text.strip().replace("0", "O").rstrip("+#!?").replace("\u2013", "-")
        clean = re.sub(r"e\.p\.$", "", clean)
        if not clean:
            return None
        legal = self.legal()
        if re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", clean):
            for m in legal:
                if self.uci(m) == clean:
                    return m
        want = clean.replace("=", "")
        for m in legal:
            if self.san(m).rstrip("+#").replace("=", "") == want:
                return m
        return None

    def parse_san(self, text):
        # 1) exact move as typed, 2) lowercase piece letter fixed (bc6 -> Bc6,
        # nf3 -> Nf3), 3) only then the loose guessing.
        m = self._exact_san(text)
        if m:
            return m
        t = text.strip()
        if re.fullmatch(r"[nrqkb][a-h]?[1-8]?x?[a-h][1-8]", t):
            m = self._exact_san(t[0].upper() + t[1:])
            if m:
                return m
        if t.lower() in ("o-o", "o-o-o", "0-0", "0-0-0"):
            m = self._exact_san(t.upper().replace("0", "O"))
            if m:
                return m
        try:
            return self._parse_san_core(text)
        except ValueError as first:
            t = text.strip()
            variants = []
            if re.match(r"[nrqkb][a-h]?[1-8]?x?[a-h][1-8]", t):   # nf6, bc4, nbd2, qxd5
                variants.append(t[0].upper() + t[1:])
            if t.lower().startswith("o-o"):
                variants.append(t.upper())
            for v in variants:
                try:
                    return self._parse_san_core(v)
                except ValueError:
                    pass
            raise first


    def parse_san_candidates(self, text):
        """Return all legal interpretations, including moves with missing piece icons."""
        clean = text.strip().replace("0", "O").rstrip("+#!?")
        clean = re.sub(r"e\.p\.$", "", clean).replace("\u2013", "-")
        legal = self.legal()
        if not clean:
            return []

        if re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", clean):
            return [m for m in legal if self.uci(m) == clean]

        if clean in ("O-O", "O-O-O"):
            return [m for m in legal if self.sq[m[0]].upper() == "K" and abs(m[1] - m[0]) == 2
                    and (("O-O" if m[1] > m[0] else "O-O-O") == clean)]

        piece = None
        dis = ""
        capture = False
        promo = None
        dest_name = None
        pawn_file = None

        match = re.fullmatch(r"([KQRBN])([a-h]?[1-8]?)(x?)([a-h][1-8])(?:=?([QRBN]))?", clean)
        if match:
            piece, dis, capture, dest_name, promo = match.groups()
            piece = piece.upper()
            capture = bool(capture)
            promo = promo.lower() if promo else None
        else:
            match = re.fullmatch(r"([a-h])x([a-h][1-8])(?:=?([QRBN]))?", clean, re.I)
            if match:
                pawn_file, dest_name, promo = match.groups()
                capture = True
                promo = promo.lower() if promo else None
            else:
                match = re.fullmatch(r"x([a-h][1-8])(?:=?([QRBN]))?", clean, re.I)
                if match:
                    dest_name, promo = match.groups()
                    capture = True
                    promo = promo.lower() if promo else None
                else:
                    match = re.fullmatch(r"([a-h][1-8])(?:=?([QRBN]))?", clean, re.I)
                    if match:
                        dest_name, promo = match.groups()
                        promo = promo.lower() if promo else None
                    else:
                        return []

        dest = self._sqi(dest_name)
        found = []
        for move in legal:
            frm, to, promotion = move
            moving_piece = self.sq[frm].upper()
            is_capture = self.sq[to] is not None or (
                moving_piece == "P" and frm % 8 != to % 8
            )
            if to != dest:
                continue
            if piece and moving_piece != piece:
                continue
            if pawn_file and (moving_piece != "P" or frm % 8 != FILES.index(pawn_file.lower())):
                continue
            if dis and dis not in self.name(frm):
                continue
            if capture and not is_capture:
                continue
            if promo and (promotion or "").lower() != promo:
                continue
            if not promo and promotion:
                continue
            found.append(move)
        return found

    def _parse_san_core(self, text):
        clean = text.strip().replace("0", "O").rstrip("+#!?")
        clean = re.sub(r"e\.p\.$", "", clean)
        clean = clean.replace("\u2013", "-")
        legal = self.legal()
        if not clean:
            raise ValueError("empty move")
        # accept raw UCI too (e2e4, e7e8q)
        if re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", clean):
            for m in legal:
                if self.uci(m) == clean:
                    return m
        want = clean.replace("=", "")
        for m in legal:
            s = self.san(m).rstrip("+#").replace("=", "")
            if s == want:
                return m
        #lenient/missing disambiguation
        norm = lambda x: x.replace("x", "").replace("-", "")
        cands = [m for m in legal if norm(self.san(m).rstrip("+#").replace("=", "")) == norm(want)]
        if len(cands) == 1:
            return cands[0]
        #"xe5", "f3" (knight), "Nbd2" "bd2"
        mm = re.fullmatch(r"([a-h]?[1-8]?)(x?)([a-h][1-8])(?:=?([QRBNqrbn]))?", clean)
        if mm:
            dis, is_cap, dest, promo = mm.group(1), bool(mm.group(2)), self._sqi(mm.group(3)), mm.group(4)
            found = []
            for m in legal:
                if m[1] != dest:
                    continue
                if promo and (m[2] or "") != promo.lower():
                    continue
                if is_cap and self.sq[dest] is None and not (self.sq[m[0]].upper() == "P" and dest == self.ep):
                    continue
                fn = self.name(m[0])
                if dis and dis not in fn:
                    continue
                found.append(m)
            if len(found) == 1:
                return found[0]
            if len(found) > 1:
                opts = ", ".join(self.san(m).rstrip("+#") for m in found)
                raise ValueError("'%s' could be several moves (%s) - type the one that was played" % (text, opts))
        raise ValueError("illegal or unreadable move: " + text)


SAN_PIECE = r"(?:O-O-O|O-O|[KQRBN][a-h]?[1-8]?x?[a-h][1-8]|[a-h](?:x[a-h])?[1-8](?:=[QRBN])?)[+#]?"


def ambiguous_moves(board, tok):
    """If a token written WITHOUT a piece letter could be a pawn move AND a piece move
    (e.g. 'f3' = pawn f3 or Nf3, 'bxc7' = pawn or Bxc7), return all those legal moves.
    Otherwise return []. The program must never silently pick one of them."""
    t = tok.strip().rstrip("+#!?")
    legal = board.legal()
    pawn, other = [], []
    if re.fullmatch(r"[a-h][1-8]", t):
        dest = board._sqi(t)
        for m in legal:
            if m[1] != dest or board.sq[dest] is not None:
                continue
            (pawn if board.sq[m[0]].upper() == "P" else other).append(m)
    elif re.fullmatch(r"b[x][a-h][1-8]", t):
        dest = board._sqi(t[2:])
        for m in legal:
            if m[1] != dest:
                continue
            pc = board.sq[m[0]].upper()
            if pc == "P" and board.name(m[0])[0] == "b":
                pawn.append(m)
            elif pc == "B":
                other.append(m)
    return pawn + other if (pawn and other) else []


def split_glued(tok):
    """'d4d5' -> ['d4','d5'], 'Nf3Nc6' -> ['Nf3','Nc6']. None if not glued moves."""
    if re.fullmatch(SAN_PIECE, tok):
        return None
    parts, pos = [], 0
    while pos < len(tok):
        m = re.compile(SAN_PIECE).match(tok, pos)
        if not m:
            return None
        parts.append(m.group(0))
        pos = m.end()
    return parts if len(parts) > 1 else None


def tokenize(text):
    text = re.sub(r"\{[^}]*\}", " ", text)          
    text = re.sub(r"\([^)]*\)", " ", text)        
    text = re.sub(r"\[[^\]]*\]", " ", text)       
    text = re.sub(r"\$\d+", " ", text)         
    pieces = re.split(r"(?<![A-Za-z0-9])(\d+)\s*(\.\.\.|\.)", text)
    segs = []
    if pieces[0].strip():
        segs.append((0, 0, pieces[0]))
    for i in range(1, len(pieces) - 2, 3):
        segs.append((int(pieces[i]), 1 if pieces[i + 1] == "..." else 0, pieces[i + 2]))
    keys = [(n, d) for n, d, _ in segs]
    if keys != sorted(keys):
        segs.sort(key=lambda x: (x[0], x[1]))
    filler = {"then", "and", "next", "->", "=>", ">", "-", "&"}
    toks = []
    for _, _, seg in segs:
        for t in seg.replace(",", " ").replace(";", " ").split():
            if t.lower() in filler or t in ("1-0", "0-1", "1/2-1/2", "*"):
                continue
            toks.append(t)
    return toks


def parse_numbered_game(start_board, tokens, node_limit=20000):
    """Resolve a full numbered game by trying legal interpretations of icon-stripped moves."""
    expanded = []
    for token in tokens:
        glued = split_glued(token)
        expanded.extend(glued if glued else [token])

    solutions = []
    visited = 0

    # If the paste has normal piece letters (Nf3, Bc4...), the icons were NOT
    # stripped, so a bare 'd3' means the pawn. Try that exact reading first and
    # only fall back to the loose "missing icon" reading if it fails.
    icons_present = any(re.match(r"[KQRBN][a-h1-8x]", t) or t.startswith("O-O") for t in expanded)

    def strict_candidates(board, token):
        want = token.strip().replace("0", "O").rstrip("+#!?").replace("=", "")
        if re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", want):
            return [m for m in board.legal() if board.uci(m) == want]
        return [m for m in board.legal()
                if board.san(m).rstrip("+#").replace("=", "") == want]

    strict_mode = [icons_present]

    def step_candidates(board, token):
        if strict_mode[0]:
            return strict_candidates(board, token)
        return board.parse_san_candidates(token)

    def walk(board, index, line):
        nonlocal visited
        if len(solutions) >= 2:
            return
        visited += 1
        if visited > node_limit:
            return
        if index >= len(expanded):
            solutions.append(line[:])
            return

        for move in step_candidates(board, expanded[index]):
            next_board = board.copy()
            next_board.push(move)
            walk(next_board, index + 1, line + [move])
            if len(solutions) >= 2:
                return

    walk(start_board.copy(), 0, [])
    if not solutions and strict_mode[0]:
        strict_mode[0] = False        # fall back to the loose reading
        visited = 0
        walk(start_board.copy(), 0, [])
    if not solutions:
        if visited > node_limit:
            raise ValueError("too many ambiguous move possibilities; paste a smaller section")
        raise ValueError("the pasted move list does not form a fully legal game")
    if visited > node_limit and len(solutions) == 1:
        raise ValueError("the move list is too ambiguous to verify safely; paste a shorter section")

    if len(solutions) > 1:
        # Keep only the portion that every valid interpretation agrees on.
        common = []
        for moves_at_index in zip(*solutions):
            if all(move == moves_at_index[0] for move in moves_at_index[1:]):
                common.append(moves_at_index[0])
            else:
                break
        board = start_board.copy()
        for move in common:
            board.push(move)
        ambiguous_token = expanded[len(common)] if len(common) < len(expanded) else "?"
        options = [board.san(move) for move in board.parse_san_candidates(ambiguous_token)]
        detail = "move '%s' is ambiguous (%s)" % (ambiguous_token, ", ".join(options))
        return common, detail

    return solutions[0], None


class Engine:
    def __init__(self, path):
        self.p = subprocess.Popen([path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                  cwd=os.path.dirname(os.path.abspath(path)) or None)
        self.q = queue.Queue()
        threading.Thread(target=self._reader, daemon=True).start()
        self.name = "unknown engine"
        self.send("uci")
        while True:
            line = self.q.get()
            if line is None:
                raise RuntimeError("engine exited - is this really a Stockfish .exe?")
            if line.startswith("id name"):
                self.name = line[8:].strip()
            if line.startswith("uciok"):
                break
        self.send("isready")
        self.wait_for("readyok")

    def _reader(self):
        for line in self.p.stdout:
            self.q.put(line.strip())
        self.q.put(None)

    def send(self, s):
        self.p.stdin.write(s + "\n")
        self.p.stdin.flush()

    def wait_for(self, prefix):
        while True:
            line = self.q.get()
            if line is None:
                raise RuntimeError("engine exited")
            if line.startswith(prefix):
                return line

    def set_option(self, name, value):
        self.send(f"setoption name {name} value {value}")

    def best(self, start_fen, ucimoves, movetime_ms, multipv=1):
        self.send("isready")
        self.wait_for("readyok")
        pos = "position fen " + start_fen
        if ucimoves:
            pos += " moves " + " ".join(ucimoves)
        self.send(pos)
        self.send(f"go movetime {movetime_ms}")
        infos = {}
        while True:
            line = self.q.get()
            if line is None:
                raise RuntimeError("engine exited")
            if line.startswith("info") and " pv " in line and " score " in line:
                m = re.search(r"multipv (\d+)", line)
                k = int(m.group(1)) if m else 1
                infos[k] = line
                pvm = re.search(r" pv (.*)$", line)
                if k == 1 and pvm and len(pvm.group(1).split()) >= 2:
                    infos["pv2"] = line          # latest line with a 2+ move line (for prediction)
            if line.startswith("bestmove"):
                return line.split()[1], infos

    def close(self):
        try:
            self.send("quit")
            self.p.wait(timeout=2)
        except Exception:
            self.p.kill()


def pick_aggressive(board, best, infos, margin=60):
    """Among the engine's top lines that are within `margin` centipawns of the best one,
    prefer the most attacking move (checks, then captures). Never gives up a forced mate."""
    cands = []
    for k in range(1, 5):
        info = infos.get(k)
        if not info:
            continue
        sc = re.search(r"score (cp|mate) (-?\d+)", info)
        pv = re.search(r" pv (\S+)", info)
        if not sc or not pv:
            continue
        if sc.group(1) == "mate":
            if int(sc.group(2)) > 0:
                if k == 1:
                    return best, 1          # we have a forced mate: just play it
                cands.append((k, 100000 - int(sc.group(2)), pv.group(1)))
            continue
        cands.append((k, int(sc.group(2)), pv.group(1)))
    if not cands or cands[0][0] != 1:
        return best, 1
    top = cands[0][1]
    legal = {board.uci(m): m for m in board.legal()}
    chosen, chosen_val = (best, 1), None
    for k, cp, uci in cands:
        m = legal.get(uci)
        if m is None or top - cp > margin:
            continue
        gives_check = False
        nb = board.copy()
        nb.push(m)
        try:
            gives_check = nb.in_check()
        except Exception:
            pass
        is_capture = board.sq[m[1]] is not None or (board.sq[m[0]].upper() == "P" and m[0] % 8 != m[1] % 8)
        val = (cp - top) / 10.0 + (4 if gives_check else 0) + (3 if is_capture else 0)
        if chosen_val is None or val > chosen_val:
            chosen, chosen_val = (uci, k), val
    return chosen


def pick_mistake(board, best, infos, lo=40, hi=400):
    """Pick one of the engine's other top lines that is a bit worse than the best
    (loses between lo and hi centipawns). Returns (uci, k, loss_cp) or None."""
    lines = []
    for k in range(1, 5):
        info = infos.get(k)
        sc = re.search(r"score (cp|mate) (-?\d+)", info or "")
        pv = re.search(r" pv (\S+)", info or "")
        if not sc or not pv:
            continue
        lines.append((k, sc.group(1), int(sc.group(2)), pv.group(1)))
    if not lines or lines[0][0] != 1 or lines[0][1] == "mate":
        return None                     # never throw away a forced mate
    top = lines[0][2]
    legal = {board.uci(m) for m in board.legal()}
    ok = [(k, u, top - cp) for k, kind, cp, u in lines[1:]
          if kind == "cp" and u in legal and lo <= top - cp <= hi]
    if not ok:
        return None
    k, u, loss = random.choice(ok)
    return u, k, loss


def format_score(info, white_to_move):
    m = re.search(r"score (cp|mate) (-?\d+)", info)
    if not m:
        return "?"
    kind, v = m.group(1), int(m.group(2))
    if kind == "mate":
        return ("mate in %d" % v) if v > 0 else ("getting mated in %d" % -v)
    return "%+.2f" % (v / 100.0)


def find_stockfish(arg):
    """Find Stockfish from an explicit path, PATH, or nearby project folders."""
    if arg:
        candidate = os.path.expandvars(os.path.expanduser(arg.strip().strip('"')))
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)

    # Optional environment override.
    env_path = os.environ.get("STOCKFISH_EXECUTABLE")
    if env_path:
        candidate = os.path.expandvars(os.path.expanduser(env_path.strip().strip('"')))
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)

    # Find an executable registered in Windows PATH.
    for name in ("stockfish.exe", "stockfish"):
        found = shutil.which(name)
        if found and os.path.isfile(found):
            return os.path.abspath(found)

    here = os.path.dirname(os.path.abspath(__file__))
    cwd = os.path.abspath(os.getcwd())

    # Search the script folder, current folder, and a few project parents.
    roots = []
    for initial in (here, cwd):
        current = initial
        for _ in range(5):
            if current not in roots:
                roots.append(current)
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent

    seen = set()
    skip_dirs = {".git", ".venv", "venv", "__pycache__", "node_modules"}

    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d.lower() not in skip_dirs]
            for filename in filenames:
                lower = filename.lower()
                if lower.startswith("stockfish") and lower.endswith(".exe"):
                    full = os.path.abspath(os.path.join(dirpath, filename))
                    if full not in seen:
                        seen.add(full)
                        return full
    return None

_lines = queue.Queue()


def _stdin_reader():
    while True:
        line = sys.stdin.readline()
        if not line:
            _lines.put(None)
            return
        _lines.put(line.rstrip("\r\n"))


def read_block(quiet=0.35, paste_quiet=2.0):
    """One move typed, or many lines pasted at once: everything that arrives
    within a fraction of a second is treated as ONE input."""
    print("> ", end="", flush=True)
    first = _lines.get()
    if first is None:
        return None
    lines = [first]
    # A typed move is quick. Anything that looks like numbered game text
    # ("1. e4 e5", "8. Be3") gets a longer wait so a slow paste is not cut off.
    wait = quiet
    if re.search(r"(?<![A-Za-z0-9])\d+\s*\.", first):
        wait = paste_quiet
    while True:
        try:
            line = _lines.get(timeout=wait)
        except queue.Empty:
            break
        if line is None:
            _lines.put(None)
            break
        lines.append(line)
    return "\n".join(lines)


def main():
    exe = find_stockfish(sys.argv[1] if len(sys.argv) > 1 else None)
    if not exe:
        print("Could not find Stockfish. Run:  python bestmove.py \"C:\\path\\to\\stockfish.exe\"")
        return 1
    print("Using engine:", exe)
    eng = Engine(exe)
    print("Engine reports:", eng.name)
    cores = os.cpu_count() or 2
    for name, value in (("Threads", cores),          
                        ("Hash", 1024),                
                        ("Skill Level", 20),           
                        ("UCI_LimitStrength", "false"),
                        ("Ponder", "false")):
        try:
            eng.set_option(name, value)
        except Exception:
            pass
    try:
        eng.set_option("MultiPV", 4)
    except Exception:
        pass
    print("Settings: max strength, %d threads, 1024 MB hash, 1s per move. Type fast (0.5s) for quicker or deep (10s) for stronger" % cores)

    state = {"movetime": 1000, "start_fen": START_FEN, "board": Board(START_FEN), "history": [], "me_white": True}
    pending_pgn = {"tokens": None}

    # ---- prediction ("ponder"): guess the opponent's reply and pre-compute my answer ----
    state["predict"] = True
    state["mistakes"] = 0.15    # chance per move that the engine plays a deliberately weaker move
    state["aggr"] = True        # attacking style
    state["qg"] = True          # always open with the Queen's Gambit when playing White
    ponder = {"thread": None, "pred": None, "result": None}
    try:
        eng2 = Engine(exe)
        for name, value in (("Threads", max(1, cores // 2)), ("Hash", 256), ("Ponder", "false"), ("MultiPV", 4)):
            try:
                eng2.set_option(name, value)
            except Exception:
                pass
    except Exception:
        eng2 = None
        state["predict"] = False
        print("  (Prediction is off: could not start a second engine.)")

    def stop_ponder():
        t = ponder["thread"]
        while t is not None and t.is_alive() and eng2 is not None:
            try:
                eng2.send("stop")
            except Exception:
                break
            t.join(0.05)
        ponder.update(thread=None, pred=None, result=None)

    def make_prediction(infos, board, best):
        if not state["predict"] or eng2 is None:
            return
        mm = re.search(r" pv (.*)$", infos.get("pv2", ""))
        if not mm:
            return
        pv = mm.group(1).split()
        if len(pv) < 2 or pv[0] != best:
            return
        pm = next((x for x in board.legal() if board.uci(x) == pv[1]), None)
        if not pm:
            return
        san = board.san(pm)
        base = list(state["history"])
        ucis = [Board.name(m[0]) + Board.name(m[1]) + (m[2] or "") for m in base] + [pv[1]]
        ponder.update(pred={"base": base, "move": pm, "san": san}, result=None)
        print("  Predicted reply: %s   (type the real move. If it matches, my answer is ready instantly. If not, I drop the prediction.)" % san)
        fen0, mt = state["start_fen"], state["movetime"]

        def work():
            try:
                ponder["result"] = eng2.best(fen0, ucis, mt)
            except Exception:
                ponder["result"] = None
        t = threading.Thread(target=work, daemon=True)
        ponder["thread"] = t
        t.start()

    def rebuild():
        b = Board(state["start_fen"])
        for m in state["history"]:
            b.push(m)
        state["board"] = b

    def my_turn():
        return state["board"].white == state["me_white"]

    def think_and_play(pre=None):
        """Engine picks the move for YOUR side and adds it to the game."""
        board = state["board"]
        side = "White" if board.white else "Black"
        ucis = [Board.name(m[0]) + Board.name(m[1]) + (m[2] or "") for m in state["history"]]
        book = None
        if (state["qg"] and state["me_white"] and board.white
                and state["start_fen"] == START_FEN):
            if len(state["history"]) == 0:
                book = "d2d4"
            elif len(state["history"]) == 2 and ucis[0] == "d2d4":
                book = "c2c4"
            if book and not any(board.uci(m) == book for m in board.legal()):
                book = None
        if book:
            stop_ponder()
            best, infos = book, {}
        elif pre is None:
            stop_ponder()
            print(f"  Thinking for {side}...", end="", flush=True)
            best, infos = eng.best(state["start_fen"], ucis, state["movetime"])
            print("\r" + " " * 40 + "\r", end="")
        else:
            best, infos = pre
        pick_k = 1
        slip = None
        if state["mistakes"] > 0 and not book and random.random() < state["mistakes"]:
            slip = pick_mistake(board, best, infos)
        if slip:
            best, pick_k, loss = slip
        elif state["aggr"] and not book:
            best, pick_k = pick_aggressive(board, best, infos)
        bm = next((m for m in board.legal() if board.uci(m) == best), None)
        if not bm:
            print("  Engine said:", best)
            return
        score = "book move (Queen's Gambit)" if book else format_score(infos.get(pick_k, infos.get(1, "")), board.white)
        san = board.san(bm)
        what = board.describe(bm)
        state["history"].append(bm)
        board.push(bm)
        if len(state["history"]) == 1:
            print("  (Start of the game - this is your opening move. If you already have moves, just paste them.)")
        print(f"  >>> PLAY: {what}")
        print(f"      notation: {san}   ({best})   eval {score}")
        if slip:
            print("      (deliberate mistake: about %.1f pawns worse than my best move)" % (slip[2] / 100.0))
        if not board.legal():
            print("  Game over:", "checkmate!" if board.in_check() else "stalemate.")
        else:
            other = "White" if board.white else "Black"
            print(f"  Now type {other}'s reply.")
            make_prediction(infos, board, best)

    def after_input(pre=None):
        board = state["board"]
        if not board.legal():
            print("  Game over:", "checkmate." if board.in_check() else "stalemate.")
        elif my_turn():
            think_and_play(pre)
        else:
            print("  Waiting for", "White" if board.white else "Black", "- type their move.")

    def pick_side(white):
        pending_pgn["tokens"] = None
        state.update(start_fen=START_FEN, history=[], me_white=white)
        state["board"] = Board(START_FEN)
        print("You are %s. New game." % ("White" if white else "Black"))
        after_input()

    print("\nbestmove.py - type the OPPONENT's moves, I tell you yours.")
    print("Commands: white, black, new, undo (undo 2 = take back 2), fen <fen>, fast / normal / deep, time <seconds>, quit")
    print("Override: if you played a different move than my suggestion, type   me <your move>   (example: me Nf6)")
    print("Then type the opponent's reply as normal. Paste 1 move or many at once.\n")
    ans = input("Are you playing White or Black? [W/b]: ").strip().lower()
    threading.Thread(target=_stdin_reader, daemon=True).start()
    pick_side(not ans.startswith("b"))

    while True:
        try:
            raw = read_block()
        except KeyboardInterrupt:
            break
        if raw is None:
            break
        text = raw.strip()
        if not text:
            continue
        low = text.lower()

        # Combined correction command, e.g. "undo 2 then Nf6".
        # Undo first, rebuild the board, then process the supplied move normally.
        combined_undo = re.match(r"^undo(?:\s+(\d+))?\s+then\s+(.+)$", text, re.I | re.S)
        if combined_undo:
            pending_pgn["tokens"] = None
            n = int(combined_undo.group(1) or 1)
            if state["history"]:
                removed = min(n, len(state["history"]))
                for _ in range(removed):
                    state["history"].pop()
                rebuild()
                b = state["board"]
                print("  Took back %d move(s)." % removed,
                      "White" if b.white else "Black", "to move.")
                text = combined_undo.group(2).strip()
                low = text.lower()
            else:
                print("  Nothing to undo.")
                continue

        if low in ("quit", "exit", "q"):
            break
        if low == "white":
            pick_side(True)
            continue
        if low == "black":
            pick_side(False)
            continue
        if low == "new":
            pick_side(state["me_white"])
            continue
        if low == "undo" or (low.startswith("undo ") and low.split()[1].isdigit()):
            pending_pgn["tokens"] = None
            n = int(low.split()[1]) if " " in low else 1
            if state["history"]:
                for _ in range(min(n, len(state["history"]))):
                    state["history"].pop()
                rebuild()
                b = state["board"]
                print("  Took back %d move(s)." % n, "White" if b.white else "Black", "to move - type the move that was actually played.")
            else:
                print("  Nothing to undo.")
            continue
        if low.startswith("fen "):
            pending_pgn["tokens"] = None
            try:
                fen = text[4:].strip()
                state["board"] = Board(fen)
                state.update(start_fen=fen, history=[])
            except Exception as e:
                print("  Bad FEN:", e)
                continue
            after_input()
            continue
        # Override: replace the move the engine just played with the one YOU played.
        #   me Nf6   |   played Nf6   |   override Nf6
        ov = re.match(r"^(?:me|i|played|override|mine)\s+(\S+)$", text, re.I)
        if ov:
            pending_pgn["tokens"] = None
            hist = state["history"]
            if not hist:
                print("  No move to replace yet. Just type the moves.")
                continue
            last_mover_white = not state["board"].white      # side that moved last
            if last_mover_white != state["me_white"]:
                print("  My last move was already replaced or you typed the reply. "
                      "Use 'undo' first, then try again.")
                continue
            b = Board(state["start_fen"])
            for m in hist[:-1]:
                b.push(m)
            try:
                mine = b.parse_san(ov.group(1))
            except ValueError as e:
                print("  ", e, "- nothing changed.")
                continue
            was = state["board"]
            state["history"] = hist[:-1] + [mine]
            rebuild()
            nb = state["board"]
            print("  OK, your move instead: %s" % b.describe(mine))
            print("      notation: %s" % b.san(mine))
            if not nb.legal():
                print("  Game over:", "checkmate!" if nb.in_check() else "stalemate.")
            else:
                print("  Now type %s's reply." % ("White" if nb.white else "Black"))
            continue
        mm_ = re.fullmatch(r"mistakes?\s+(on|off|\d{1,3})", low)
        if mm_:
            v = mm_.group(1)
            state["mistakes"] = 0.15 if v == "on" else 0.0 if v == "off" else min(100, int(v)) / 100.0
            print("  Deliberate mistakes: %s" % ("OFF" if state["mistakes"] == 0 else "about %d%% of my moves" % round(state["mistakes"] * 100)))
            continue
        if low in ("aggr on", "aggr off", "aggressive on", "aggressive off"):
            state["aggr"] = low.endswith("on")
            print("  Aggressive style:", "ON" if state["aggr"] else "OFF")
            continue
        if low in ("qg on", "qg off", "gambit on", "gambit off"):
            state["qg"] = low.endswith("on")
            print("  Queen's Gambit opening (as White):", "ON" if state["qg"] else "OFF")
            continue
        if low in ("predict on", "predict off", "predict"):
            if eng2 is None:
                print("  Prediction is not available (second engine did not start).")
                continue
            state["predict"] = (low != "predict off")
            if not state["predict"]:
                stop_ponder()
            print("  Prediction is", "ON" if state["predict"] else "OFF")
            continue
        if low in ("fast", "normal", "deep"):
            state["movetime"] = {"fast": 500, "normal": 1000, "deep": 10000}[low]
            print("  Speed '%s': %.1fs per move" % (low, state["movetime"] / 1000))
            continue
        if low.startswith("time "):
            try:
                state["movetime"] = int(float(low.split()[1]) * 1000)
                print("  Thinking time: %.1fs" % (state["movetime"] / 1000))
            except Exception:
                print("  Usage: time 5")
            continue

        toks = tokenize(text)
        if not toks:
            continue

        # A complete PGN-style paste beginning at move 1 is replayed from
        # the initial position. If a move is ambiguous, retain the remainder
        # and resume it after the user clarifies that move.
        is_full_game_paste = bool(re.match(r"^\s*1\s*\.", text))
        if is_full_game_paste:
            pending_pgn["tokens"] = None
            try:
                replayed, ambiguity = parse_numbered_game(Board(START_FEN), toks)
            except ValueError as e:
                print("  Could not read full game:", e)
                continue
            expanded = []
            for token in toks:
                glued = split_glued(token)
                expanded.extend(glued if glued else [token])
            state["start_fen"] = START_FEN
            state["history"] = replayed
            rebuild()
            print("  Read %d move(s) from the pasted game." % len(replayed))
            if ambiguity:
                # The first unresolved token and every token after it remain queued.
                pending_pgn["tokens"] = expanded[len(replayed):]
                print("  Stopped safely: %s. Enter the exact move that was played; the rest of the pasted game will then resume." % ambiguity)
                continue
            after_input()
            continue

        # Resolve a queued ambiguous PGN move, then replay the saved remainder.
        # Work on a copy so a bad clarification never corrupts the live game.
        if pending_pgn["tokens"]:
            queued = pending_pgn["tokens"]
            b2 = state["board"].copy()
            added = []
            try:
                clarified = b2.parse_san(text)
                expected = queued[0]
                # Require the clarification to be a legal interpretation of the
                # exact pending token, rather than accepting an unrelated move.
                candidates = b2.parse_san_candidates(expected) + ambiguous_moves(b2, expected)
                if clarified not in candidates:
                    raise ValueError("please clarify '%s' using one of: %s" %
                                     (expected, ", ".join(b2.san(m) for m in candidates)))
                added.append(clarified)
                b2.push(clarified)
                remaining = queued[1:]
                while remaining:
                    token = remaining[0]
                    if ambiguous_moves(b2, token):
                        break
                    try:
                        move = b2.parse_san(token)
                    except ValueError as e:
                        # Pause again at the next ambiguous/unreadable token.
                        if b2.parse_san_candidates(token):
                            break
                        raise ValueError("move '%s': %s" % (token, e))
                    added.append(move)
                    b2.push(move)
                    remaining = remaining[1:]
            except ValueError as e:
                print("  Could not resume pasted game:", e)
                continue

            state["board"] = b2
            state["history"].extend(added)
            pending_pgn["tokens"] = remaining if remaining else None
            if remaining:
                token = remaining[0]
                opts = [b2.san(m) for m in (ambiguous_moves(b2, token) or b2.parse_san_candidates(token))]
                print("  Resumed pasted game through %d additional move(s)." % len(added))
                print("  Stopped safely: move '%s' is ambiguous (%s). Enter the exact move that was played to continue." %
                      (token, ", ".join(opts)))
            else:
                print("  Finished replaying the pasted game (%d total plies)." % len(state["history"]))
                after_input()
            continue

        class Ambiguous(Exception):
            def __init__(self, index, token, opts):
                self.index, self.token, self.opts = index, token, opts

        def run(b, toks_):
            added = []
            for i, t in enumerate(toks_):
                amb = ambiguous_moves(b, t)
                if amb:
                    raise Ambiguous(i, t, [b.san(m).rstrip("+#") for m in amb])
                moves = None
                pieces = split_glued(t)
                if pieces:
                    bb = b.copy()
                    try:
                        moves = []
                        for p_ in pieces:
                            m = bb.parse_san(p_)
                            moves.append(m)
                            bb.push(m)
                    except ValueError:
                        moves = None
                if moves is None:
                    moves = [b.parse_san(t)]
                for m in moves:
                    added.append(m)
                    b.push(m)
            return added

        hist = state["history"]
        b2 = state["board"].copy()
        try:
            added = run(b2, toks)
        except Ambiguous as a:
            # Keep the moves before the unclear one, queue the rest, and ASK.
            done = []
            bt = state["board"].copy()
            for t_ in toks[:a.index]:
                try:
                    pieces = split_glued(t_) or [t_]
                    for p_ in pieces:
                        m_ = bt.parse_san(p_)
                        done.append(m_)
                        bt.push(m_)
                except ValueError:
                    pass
            state["board"] = bt
            state["history"] = hist + done
            pending_pgn["tokens"] = toks[a.index:]
            print("  STOP: '%s' is unclear. It could be: %s" % (a.token, "  or  ".join(a.opts)))
            print("  Type the exact move that was played (example: %s). The rest of your paste will continue after that." % a.opts[-1])
            continue
        except ValueError as e:
            # Do not search older positions or silently rewrite game history.
            # An invalid move leaves the current board and history untouched.
            b = state["board"]
            print("  ", e, "-", "White" if b.white else "Black", "is to move.")
            continue

        if not added:
            continue

        state["board"] = b2
        state["history"] = hist + added

        pre = None
        pr = ponder["pred"]
        if pr is not None:
            if len(added) == 1 and hist == pr["base"] and added[0] == pr["move"] and ponder["thread"] is not None:
                ponder["thread"].join()
                pre = ponder["result"]
                if pre:
                    print("  [OK] Predicted correctly (%s). Reply was already prepared." % pr["san"])
            elif hist == pr["base"]:
                print("  [X] Prediction (%s) was wrong. Dropped, thinking normally." % pr["san"])
            if pre is None:
                stop_ponder()
            else:
                ponder.update(thread=None, pred=None, result=None)
        after_input(pre)

    stop_ponder()
    if eng2 is not None:
        eng2.close()
    eng.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
