#!/usr/bin/env python3
"""
bestmove.py - type your opponent's chess moves, get Stockfish's best reply.

No extra packages needed (pure Python 3.8+).

    python bestmove.py
    python bestmove.py "C:\\path\\to\\stockfish.exe"

After each of my moves I guess the opponent's reply and show my answer to it.
Press Enter on an empty line = guess right (instant). Type a different move =
guess tossed, fresh answer.

Commands: white / black / new / undo [n] / undo n then <move> / me <move> /
          fen <fen> / aggr <0-10> / elo <1320-3190|off> / mistakes <0-100> /
          qg on|off / predict on|off / fast / normal / deep / time <s> / quit

File layout: Board (rules + move parsing) -> Engine (Stockfish link) ->
             move-choice helpers -> Settings -> Bot (the game loop).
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

# ---------- output helpers (keep all console layout in one place) ----------
WIDTH = 34


def rule(ch="-"):
    print(ch * WIDTH)


def row(label, text):
    """One aligned 'Label:   text' line."""
    print("  %-11s %s" % (label + ":", text))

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

    def _is_capture(self, m):
        frm, to, _ = m
        return self.sq[to] is not None or (self.sq[frm].upper() == "P" and frm % 8 != to % 8)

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
            cap = re.search(r"x([a-h][1-8])", t)
            if cap and self.sq[self._sqi(cap.group(1))] is None and self.ep != self._sqi(cap.group(1)):
                raise ValueError("'%s': there is nothing to capture on %s - my board and the real game "
                                 "may be out of sync (use undo / me / fen)" % (text, cap.group(1)))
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
        cands = [m for m in legal if norm(self.san(m).rstrip("+#").replace("=", "")) == norm(want)
                 and ("x" not in want or self._is_capture(m))]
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


def move_label(board, m):
    """SAN, with pawn moves marked so 'c5' (pawn) can't be mistaken for Nc5/Bc5."""
    san = board.san(m).rstrip("+#")
    return ("pawn " + san) if board.sq[m[0]].upper() == "P" else san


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


PIECE_VAL = {"P": 1, "N": 3, "B": 3, "R": 5, "Q": 9, "K": 0}


def _king_zone(board, king_white):
    """Squares around (and 1 step in front of) the given king."""
    k = board.king_sq(king_white)
    kf, kr = k % 8, k // 8
    fwd = 1 if king_white else -1          # direction of the king's pawn shield
    zone = set()
    for df in (-1, 0, 1):
        for dr in (-1, 0, 1, 2 * fwd):
            f, r = kf + df, kr + dr
            if 0 <= f < 8 and 0 <= r < 8:
                zone.add(r * 8 + f)
    return zone


def _king_pressure(board, my_white, zone):
    """How many of my piece moves (not king) land in the enemy king zone."""
    b = board.copy()
    b.white = my_white
    b.ep = None
    n = 0
    for fr, to, _ in b.pseudo():
        if to in zone and b.sq[fr].upper() != "K":
            n += 1
    return n


def attack_score(board, m):
    """How 'attacking' a move is. Returns (score, [reasons]). Higher = more aggressive."""
    w = board.white
    fr, to = m[0], m[1]
    piece = board.sq[fr]
    t = piece.upper()
    target = board.sq[to]
    is_ep = t == "P" and fr % 8 != to % 8 and target is None
    captured = target.upper() if target else ("P" if is_ep else None)
    score, why = 0.0, []

    zone = _king_zone(board, not w)
    before = _king_pressure(board, w, zone)
    nb = board.copy()
    nb.push(m)
    after = _king_pressure(nb, w, zone)
    delta = after - before
    if delta > 0:
        score += min(delta, 6) * 0.8
        why.append("more pressure on the enemy king")
    elif delta < 0:
        score += max(delta, -6) * 0.4

    try:
        if nb.in_check():
            score += 3
            why.append("gives check")
    except Exception:
        pass

    if captured:
        defended = nb.attacked(to, not w)
        gain = PIECE_VAL[captured] - (PIECE_VAL[t] if defended else 0)
        if gain >= 0 and (not defended or PIECE_VAL[captured] > PIECE_VAL[t]):
            score += 2
            why.append("wins material")
        elif defended and abs(PIECE_VAL[captured] - PIECE_VAL[t]) <= 0:
            score -= 2                      # an even trade calms the game down
            if captured == "Q" and t == "Q":
                score -= 3
                why.append("(queen trade, discouraged)")

    # advancing toward the enemy side
    step = (to // 8 - fr // 8) * (1 if w else -1)
    if t != "K":
        score += 0.5 * step
        if step > 0 and t != "P":
            why.append("pushes forward")
    # pawn storm: pawn moves next to the enemy king's files, past the middle
    ek = board.king_sq(not w)
    if t == "P" and abs(to % 8 - ek % 8) <= 1 and step > 0:
        rank_from_me = to // 8 if w else 7 - to // 8
        if rank_from_me >= 3:
            score += 1.5
            why.append("pawn storm")
    # castling to the attacked side's king is ignored; just avoid pointless king walks
    if t == "K" and abs(to - fr) != 2:
        score -= 1.5
    return score, why


def pick_aggressive(board, best, infos, level=5):
    """Among the engine's top lines within a safety margin of the best one, play the one
    with the highest attack score (king pressure, checks, winning material, pushing forward,
    pawn storms; discourages even trades, especially queen trades).
    level 1..10: margin = 12 cp per level (never gives up a forced mate) and a stronger attack weight.
    level 5 = 60 cp margin."""
    margin = level * 12
    scale = level / 5.0
    pick_aggressive.note = ""
    cands = []
    for k in range(1, 7):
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
    chosen, chosen_val, chosen_why = (best, 1), None, []
    for k, cp, uci in cands:
        m = legal.get(uci)
        if m is None or top - cp > margin:
            continue
        try:
            att, why = attack_score(board, m)
        except Exception:
            att, why = 0.0, []
        val = (cp - top) / 10.0 + scale * att
        if chosen_val is None or val > chosen_val:
            chosen, chosen_val, chosen_why = (uci, k), val, why
    if chosen[0] != best:
        pick_aggressive.note = ", ".join(chosen_why) or "more active"
    return chosen


pick_aggressive.note = ""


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


def line_for(infos, uci):
    """MultiPV line number whose first move is `uci` (None if it is not among them)."""
    for k in range(1, 7):
        pv = re.search(r" pv (\S+)", infos.get(k) or "")
        if pv and pv.group(1) == uci:
            return k
    return None


def format_score(info, white_to_move):
    m = re.search(r"score (cp|mate) (-?\d+)", info)
    if not m:
        return "?"
    kind, v = m.group(1), int(m.group(2))
    if kind == "mate":
        return ("+M%d" % v) if v > 0 else ("-M%d" % -v)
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


# =====================================================================
#  SETTINGS  (one place for every option: value, validator, summary)
# =====================================================================
class Settings:
    def __init__(self):
        self.movetime = 1000     # ms the engine thinks per move
        self.elo = 0             # 0 = full strength, else 1320-3190
        self.aggr = 5            # attacking style: 0 = off ... 10 = all-out
        self.mistakes = 0.15     # chance per move of a deliberate weaker move
        self.qg = True           # open with the Queen's Gambit as White
        self.predict = True      # guess the opponent's reply in advance

    def summary(self):
        return ("aggressive %s | elo %s | mistakes %d%% | %gs/move | Queen's Gambit %s | predict %s" % (
            self.aggr if self.aggr else "off",
            self.elo if self.elo else "full",
            round(self.mistakes * 100),
            self.movetime / 1000.0,
            "on" if self.qg else "off",
            "on" if self.predict else "off"))


AGGR_NAMES = {0: "off (pure best move)", 1: "very calm", 2: "calm", 3: "a little active",
              4: "active", 5: "attacking (default)", 6: "very attacking", 7: "aggressive",
              8: "very aggressive", 9: "reckless", 10: "all-out attack"}


def parse_aggr(r):
    r = r.lower()
    if r in ("off", "no"):
        return 0
    if r == "on":
        return 5
    if not r.isdigit() or not 0 <= int(r) <= 10:
        raise ValueError("Type a number from 0 to 10 (0 = off).")
    return int(r)


def parse_elo(r):
    r = r.lower()
    if r in ("off", "0", "no"):
        return 0
    if not r.isdigit() or not 1320 <= int(r) <= 3190:
        raise ValueError("Type 1320-3190, or off for full strength.")
    return int(r)


def parse_mistakes(r):
    """Returns a fraction 0..1."""
    r = r.lower()
    if r in ("off", "no"):
        return 0.0
    if r == "on":
        return 0.15
    if not r.isdigit() or not 0 <= int(r) <= 100:
        raise ValueError("Type a number from 0 to 100 (0 = off).")
    return int(r) / 100.0


def parse_seconds(r):
    r = r.lower()
    names = {"fast": 0.5, "normal": 1.0, "deep": 10.0}
    if r in names:
        return names[r]
    try:
        v = float(r)
    except ValueError:
        raise ValueError("Type fast, normal, deep, or seconds like 2.")
    if not 0.1 <= v <= 120:
        raise ValueError("Type seconds from 0.1 to 120.")
    return v


def parse_yes_no(r):
    if r in ("y", "yes", "on"):
        return True
    if r in ("n", "no", "off"):
        return False
    raise ValueError("Type y or n.")


# =====================================================================
#  SMALL HELPERS
# =====================================================================
def uci_str(m):
    return Board.name(m[0]) + Board.name(m[1]) + (m[2] or "")


def side_name(white):
    return "White" if white else "Black"


class Ambiguous(Exception):
    """A pasted move could mean more than one legal move."""
    def __init__(self, index, token, opts):
        Exception.__init__(self)
        self.index, self.token, self.opts = index, token, opts


def replay_tokens(board, tokens):
    """Play tokens on `board` (modified in place). Returns the moves played."""
    added = []
    for i, tok in enumerate(tokens):
        amb = ambiguous_moves(board, tok)
        if amb:
            raise Ambiguous(i, tok, [move_label(board, m) for m in amb])
        moves = None
        pieces = split_glued(tok)           # 'Nf3Nc6' -> two moves
        if pieces:
            trial = board.copy()
            try:
                moves = []
                for p in pieces:
                    m = trial.parse_san(p)
                    moves.append(m)
                    trial.push(m)
            except ValueError:
                moves = None
        if moves is None:
            moves = [board.parse_san(tok)]
        for m in moves:
            added.append(m)
            board.push(m)
    return added


# =====================================================================
#  THE BOT
# =====================================================================
class Bot:
    def __init__(self, exe):
        self.cfg = Settings()
        self.start_fen = START_FEN
        self.history = []                    # list of moves played so far
        self.board = Board(START_FEN)
        self.me_white = True
        self.pending = None                  # leftover tokens of an ambiguous paste
        self.suggested = {}                  # ply index -> uci I recommended
        self.ponder = {"thread": None, "pred": None, "result": None}

        print("Using engine:", exe)
        self.eng = Engine(exe)
        print("Engine reports:", self.eng.name)
        cores = os.cpu_count() or 2
        self._configure(self.eng, [("Threads", cores), ("Hash", 1024), ("Skill Level", 20),
                                   ("UCI_LimitStrength", "false"), ("Ponder", "false"),
                                   ("MultiPV", 6)])
        print("Engine: max strength, %d threads, 1024 MB hash." % cores)

        # Second engine = the predictor (works out my answer to the guessed reply).
        try:
            self.eng2 = Engine(exe)
            self._configure(self.eng2, [("Threads", max(1, cores // 2)), ("Hash", 256),
                                        ("Ponder", "false"), ("MultiPV", 4)])
        except Exception:
            self.eng2 = None
            self.cfg.predict = False
            print("  (Prediction is off: could not start a second engine.)")

        # command table: (regex, handler). Matched against the whole input line.
        self.commands = [
            (r"white", lambda m: self.new_game(True)),
            (r"black", lambda m: self.new_game(False)),
            (r"new", lambda m: self.new_game(self.me_white)),
            (r"undo(?:\s+(\d+))?", self.cmd_undo),
            (r"fen\s+(.+)", self.cmd_fen),
            (r"(?:me|i|played|override|mine)\s+(\S+)", self.cmd_override),
            (r"mistakes?(?:\s+(on|off|\d{1,3}))?", self.cmd_mistakes),
            (r"elo(?:\s+(off|\d{1,4}))?", self.cmd_elo),
            (r"aggr(?:essive)?(?:\s+(on|off|\d{1,2}))?", self.cmd_aggr),
            (r"(?:qg|gambit)(?:\s+(on|off))?", self.cmd_qg),
            (r"predict(?:\s+(on|off))?", self.cmd_predict),
            (r"(fast|normal|deep)", self.cmd_speed),
            (r"time\s+(\S+)", self.cmd_time),
        ]

    # ---------- engine plumbing ----------
    @staticmethod
    def _configure(engine, options):
        for name, value in options:
            try:
                engine.set_option(name, value)
            except Exception:
                pass

    def set_limit(self, e, limited):
        if limited and self.cfg.elo:
            self._configure(e, [("UCI_LimitStrength", "true"), ("UCI_Elo", self.cfg.elo)])
        else:
            self._configure(e, [("UCI_LimitStrength", "false")])

    def apply_strength(self):
        """Push the Elo setting to both engines (the ONE place this happens)."""
        for e in (self.eng, self.eng2):
            if e is not None:
                self.set_limit(e, True)

    def close(self):
        self.stop_ponder()
        if self.eng2 is not None:
            self.eng2.close()
        self.eng.close()

    # ---------- game state ----------
    def rebuild(self):
        b = Board(self.start_fen)
        for m in self.history:
            b.push(m)
        self.board = b

    def my_turn(self):
        return self.board.white == self.me_white

    def new_game(self, white):
        self.stop_ponder()
        self.pending = None
        self.start_fen, self.history, self.me_white = START_FEN, [], white
        self.suggested = {}
        self.board = Board(START_FEN)
        print("You are %s. New game." % side_name(white))
        self.after_input()

    def after_input(self, pre=None):
        b = self.board
        if not b.legal():
            print("  Game over:", "checkmate." if b.in_check() else "stalemate.")
        elif self.my_turn():
            self.play_my_move(pre)
        else:
            print("  Waiting for %s." % side_name(b.white))

    # ---------- choosing my move ----------
    def book_move(self, board, hist):
        """Queen's Gambit book move for White, or None."""
        if not (self.cfg.qg and self.me_white and board.white and self.start_fen == START_FEN):
            return None
        book = None
        if len(hist) == 0:
            book = "d2d4"
        elif len(hist) == 2 and uci_str(hist[0]) == "d2d4":
            book = "c2c4"
        if book and not any(board.uci(m) == book for m in board.legal()):
            book = None
        return book

    def decide(self, board, best, infos, book=None):
        """Apply book / deliberate-mistake / aggressive choice ONCE and return
        everything needed to print and play the move."""
        pick_k, slip, note = 1, None, ""
        if book:
            best, infos = book, {}
        else:
            if self.cfg.mistakes > 0 and random.random() < self.cfg.mistakes:
                slip = pick_mistake(board, best, infos)
            if slip:
                best, pick_k, _loss = slip
            elif self.cfg.aggr:
                best, pick_k = pick_aggressive(board, best, infos, self.cfg.aggr)
                note = pick_aggressive.note
        move = next((m for m in board.legal() if board.uci(m) == best), None)
        if not book:
            pick_k = line_for(infos, best) or 0       # score of the move REALLY played
        return {"best": best, "k": pick_k, "slip": slip, "note": note,
                "book": bool(book), "infos": infos, "move": move}

    @staticmethod
    def score_text(d, board):
        if d["book"]:
            return "book"
        return format_score(d["infos"].get(d["k"], ""), board.white)

    def play_my_move(self, pre=None):
        """Pick my move (or use the prepared one), print it, add it to the game."""
        board = self.board
        side = side_name(board.white)
        if pre is None:
            self.stop_ponder()
            book = self.book_move(board, self.history)
            if book:
                raw = (book, {})
            else:
                print("  Thinking for %s..." % side, end="", flush=True)
                raw = self.eng.best(self.start_fen, [uci_str(m) for m in self.history],
                                    self.cfg.movetime)
                print("\r" + " " * 40 + "\r", end="")
            d = self.decide(board, raw[0], raw[1], book)
        else:
            d = pre
        bm, best, slip = d["move"], d["best"], d["slip"]
        if not bm:
            print("  Engine said:", best)
            return
        score, san, what, move_no = self.score_text(d, board), board.san(bm), board.describe(bm), board.full
        self.suggested[len(self.history)] = best
        self.history.append(bm)
        board.push(bm)

        print()
        rule("=")
        print("  %s %d:  %s" % (side, move_no, san))
        rule("=")
        row("Play", what)
        row("Notation", "%s   (%s)" % (san, best))
        row("Eval", score)
        if slip:
            row("Note", "mistake (-%.1f)" % (slip[2] / 100.0))
        elif d["note"]:
            row("Note", d["note"])
        if not board.legal():
            rule("-")
            print("  Game over:", "checkmate!" if board.in_check() else "stalemate.")
        else:
            self.predict_reply(d["infos"], best)
        rule("=")

    # ---------- prediction ----------
    def stop_ponder(self):
        t = self.ponder["thread"]
        while t is not None and t.is_alive() and self.eng2 is not None:
            try:
                self.eng2.send("stop")
            except Exception:
                break
            t.join(0.05)
        self.ponder.update(thread=None, pred=None, result=None)

    def predict_reply(self, infos, best):
        """Guess the opponent's reply, work out my answer to it, and print both."""
        if not self.cfg.predict or self.eng2 is None:
            return
        board = self.board
        base = list(self.history)
        my_ucis = [uci_str(m) for m in base]

        # 1) Free guess: the reply from the engine's own line (valid if I played its best move).
        pm = None
        mm = re.search(r" pv (.*)$", infos.get("pv2", ""))
        if mm:
            pv = mm.group(1).split()
            if len(pv) >= 2 and pv[0] == best:
                pm = next((x for x in board.legal() if board.uci(x) == pv[1]), None)

        # 2) Otherwise ask the predictor for their best reply to the move I really played.
        if pm is None:
            print("  Predicting...", end="", flush=True)
            try:
                self.set_limit(self.eng2, False)      # the opponent's likely move: real best move,
                reply, _ = self.eng2.best(self.start_fen, my_ucis, min(self.cfg.movetime, 1000))
                pm = next((x for x in board.legal() if board.uci(x) == reply), None)
            except Exception:
                pm = None
            finally:
                self.set_limit(self.eng2, True)       # ...but MY answer keeps the Elo limit
            print("\r" + " " * 40 + "\r", end="")
        if pm is None:
            return

        san = board.san(pm)
        after = board.copy()
        after.push(pm)
        if not after.legal():
            return
        self.ponder.update(pred={"base": base, "move": pm, "san": san}, result=None)
        fen0, mt, ucis = self.start_fen, self.cfg.movetime, my_ucis + [uci_str(pm)]

        def work():
            try:
                book = self.book_move(after, base + [pm])
                raw = (book, {}) if book else self.eng2.best(fen0, ucis, mt)
                self.ponder["result"] = self.decide(after, raw[0], raw[1], book)
            except Exception:
                self.ponder["result"] = None

        t = threading.Thread(target=work, daemon=True)
        self.ponder["thread"] = t
        t.start()

        print("  Predicting...", end="", flush=True)     # wait so the answer prints in one piece
        t.join()
        print("\r" + " " * 40 + "\r", end="")
        d = self.ponder["result"]
        if not d or not d["move"]:
            self.ponder.update(thread=None, pred=None, result=None)
            return
        rule("-")
        row("Guess", "%s  ->  I play %s  (%s)" % (san, after.san(d["move"]), self.score_text(d, after)))
        print("  (Enter = guess right)")

    def drop_prediction(self, why):
        if self.ponder["pred"] is not None:
            self.stop_ponder()
            print("  (Guess cleared: %s.)" % why)

    # ---------- the opponent moves ----------
    def commit(self, hist, new_board, added):
        """Apply the opponent's move(s) and judge the guess: right = instant answer,
        wrong = toss it and think fresh."""
        self.board = new_board
        self.history = hist + added

        pre = None
        pr = self.ponder["pred"]
        if pr is not None:
            print()
            hit = (len(added) == 1 and hist == pr["base"] and added[0] == pr["move"]
                   and self.ponder["thread"] is not None)
            if hit:
                self.ponder["thread"].join()
                pre = self.ponder["result"]
                if pre:
                    print("  [OK] Guess right (%s)" % pr["san"])
                else:
                    print("  [X]  Guess right (%s), answer failed. Recalculating." % pr["san"])
            else:
                actual = "several moves at once"
                if len(added) == 1 and hist == pr["base"]:
                    try:
                        before = Board(self.start_fen)
                        for m in hist:
                            before.push(m)
                        actual = before.san(added[0])
                    except Exception:
                        actual = "a different move"
                if actual == "several moves at once":
                    print("  [X]  Guess dropped (%s; you entered several moves at once)." % pr["san"])
                else:
                    print("  [X]  Guess wrong (%s, not %s). Discarded." % (pr["san"], actual))
            if pre is None:
                self.stop_ponder()
            else:
                self.ponder.update(thread=None, pred=None, result=None)
        self.after_input(pre)

    def note_differences(self, hist, added):
        """Tell the user when a pasted move on MY side is not what I recommended."""
        b = Board(self.start_fen)
        for m in hist:
            b.push(m)
        for j, m in enumerate(added):
            want = self.suggested.get(len(hist) + j)
            if want is not None and want != uci_str(m):
                print("  Note: you played %s, not my %s - I follow YOUR game from here." % (
                    b.san(m), next((b.san(x) for x in b.legal() if b.uci(x) == want), want)))
            b.push(m)

    def accept_guess(self):
        """Empty Enter = the guess was right."""
        pr = self.ponder["pred"]
        if pr is None or pr["base"] != self.history or self.pending:
            return
        nb = self.board.copy()
        nb.push(pr["move"])
        self.commit(list(self.history), nb, [pr["move"]])

    def handle_moves(self, text):
        toks = tokenize(text)
        if not toks:
            return
        if re.match(r"^\s*1\s*\.", text):
            return self.paste_full_game(toks)       # whole game from move 1
        if self.pending:
            return self.resume_pending(text)        # answer to "which move did you mean?"
        self.enter_moves(toks)

    def paste_full_game(self, toks):
        self.stop_ponder()
        self.pending = None
        try:
            replayed, ambiguity = parse_numbered_game(Board(START_FEN), toks)
        except ValueError as e:
            print("  Could not read full game:", e)
            return
        expanded = []
        for t in toks:
            glued = split_glued(t)
            expanded.extend(glued if glued else [t])
        self.start_fen, self.history = START_FEN, replayed
        self.rebuild()
        print("  Read %d move(s) from the pasted game." % len(replayed))
        if ambiguity:
            self.pending = expanded[len(replayed):]
            print("  STOP: %s. Type the exact move; the rest will continue." % ambiguity)
            return
        self.after_input()

    def resume_pending(self, text):
        """Resolve a queued ambiguous move, then replay the rest. Works on a copy,
        so a bad answer never corrupts the live game."""
        queued = self.pending
        b2 = self.board.copy()
        added = []
        try:
            expected = queued[0]
            candidates = b2.parse_san_candidates(expected) + ambiguous_moves(b2, expected)
            text = text.strip()
            mp = re.fullmatch(r"(?:pawn|p)\s+(\S+)", text, re.I)
            if mp:
                text = mp.group(1)
            elif len(set(candidates)) > 1 and text.rstrip("+#!?") == expected.rstrip("+#!?"):
                raise ValueError("'%s' is the same unclear text again, so I will not guess. Type the piece "
                                 "letter (%s) or 'pawn %s'." % (text, ", ".join(
                                     b2.san(m).rstrip("+#") for m in dict.fromkeys(candidates)
                                     if b2.sq[m[0]].upper() != "P"), expected))
            clarified = b2.parse_san(text)
            if clarified not in candidates:
                raise ValueError("please clarify '%s' using one of: %s" %
                                 (expected, ", ".join(b2.san(m) for m in candidates)))
            added.append(clarified)
            b2.push(clarified)
            remaining = queued[1:]
            while remaining:
                tok = remaining[0]
                if ambiguous_moves(b2, tok):
                    break
                try:
                    move = b2.parse_san(tok)
                except ValueError as e:
                    if b2.parse_san_candidates(tok):
                        break
                    raise ValueError("move '%s': %s" % (tok, e))
                added.append(move)
                b2.push(move)
                remaining = remaining[1:]
        except ValueError as e:
            print("  Could not resume pasted game:", e)
            return

        self.board = b2
        self.history.extend(added)
        self.pending = remaining if remaining else None
        if remaining:
            tok = remaining[0]
            opts = [move_label(b2, m) for m in (ambiguous_moves(b2, tok) or b2.parse_san_candidates(tok))]
            print("  Resumed %d move(s). STOP: '%s' is unclear (%s). Type the exact move." %
                  (len(added), tok, ", ".join(opts)))
        else:
            print("  Finished the pasted game (%d moves)." % len(self.history))
            self.after_input()

    def enter_moves(self, toks):
        """Normal case: the opponent's move(s) typed or pasted."""
        hist = self.history
        b2 = self.board.copy()
        try:
            added = replay_tokens(b2, toks)
        except Ambiguous as a:
            # keep the moves before the unclear one, queue the rest, and ask
            done, bt = [], self.board.copy()
            for t in toks[:a.index]:
                try:
                    for p in (split_glued(t) or [t]):
                        m = bt.parse_san(p)
                        done.append(m)
                        bt.push(m)
                except ValueError:
                    pass
            self.board, self.history = bt, hist + done
            self.pending = toks[a.index:]
            print("  STOP: '%s' is unclear: %s" % (a.token, "  or  ".join(a.opts)))
            print("  Type the piece letter (example: %s) or 'pawn <move>'. The rest continues after." % a.opts[-1])
            return
        except ValueError as e:
            # an invalid move leaves the game untouched
            print("  %s - %s is to move." % (e, side_name(self.board.white)))
            return
        if added:
            self.note_differences(hist, added)
            self.commit(hist, b2, added)

    # ---------- commands ----------
    def cmd_undo(self, m, then=None):
        self.stop_ponder()
        self.pending = None
        n = int(m.group(1) or 1)
        if not self.history:
            print("  Nothing to undo.")
            return False
        removed = min(n, len(self.history))
        del self.history[-removed:]
        self.suggested = {k: v for k, v in self.suggested.items() if k < len(self.history)}
        self.rebuild()
        print("  Took back %d half-move(s) (1 = one side's move). %s to move." % (removed, side_name(self.board.white)))
        return True

    def cmd_fen(self, m):
        self.stop_ponder()
        self.pending = None
        fen = m.group(1).strip()
        try:
            board = Board(fen)
        except Exception as e:
            print("  Bad FEN:", e)
            return
        self.board, self.start_fen, self.history = board, fen, []
        self.suggested = {}
        self.after_input()

    def cmd_override(self, m):
        """I played something other than the engine's move: replace it."""
        self.pending = None
        if not self.history:
            print("  No move to replace yet. Just type the moves.")
            return
        if (not self.board.white) != self.me_white:
            print("  My last move was already replaced, or you typed the reply. Use 'undo' first.")
            return
        self.stop_ponder()
        before = Board(self.start_fen)
        for mv in self.history[:-1]:
            before.push(mv)
        try:
            mine = before.parse_san(m.group(1))
        except ValueError as e:
            print("  %s - nothing changed." % e)
            return
        self.history = self.history[:-1] + [mine]
        self.rebuild()
        print("  OK, your move instead: %s   (%s)" % (before.describe(mine), before.san(mine)))
        if not self.board.legal():
            print("  Game over:", "checkmate!" if self.board.in_check() else "stalemate.")
        else:
            print("  Now type %s's reply." % side_name(self.board.white))

    def cmd_mistakes(self, m):
        if m.group(1):
            self.cfg.mistakes = parse_mistakes(m.group(1))
            self.drop_prediction("setting changed")
        v = self.cfg.mistakes
        print("  Deliberate mistakes: %s" % ("off" if v == 0 else "about %d%% of my moves" % round(v * 100)))

    def cmd_elo(self, m):
        v = m.group(1)
        if v is not None:
            try:
                self.cfg.elo = parse_elo(v)
            except ValueError as e:
                print("  %s Example: elo 1800" % e)
                return
            self.apply_strength()
            self.drop_prediction("setting changed")
        print("  Strength: %s" % ("full" if not self.cfg.elo else "about Elo %d" % self.cfg.elo))
        if v is None:
            print("  Change it:  elo 1320-3190   (or 'elo off')")

    def cmd_aggr(self, m):
        v = m.group(1)
        if v is not None:
            try:
                self.cfg.aggr = parse_aggr(v)
            except ValueError as e:
                print("  %s Example: aggr 7" % e)
                return
            self.drop_prediction("setting changed")
        print("  Aggression: %d/10 - %s" % (self.cfg.aggr, AGGR_NAMES[self.cfg.aggr]))
        if v is None:
            print("  Change it:  aggr 0-10")

    def cmd_qg(self, m):
        if m.group(1):
            self.cfg.qg = m.group(1) == "on"
            self.drop_prediction("setting changed")
        print("  Queen's Gambit as White:", "on" if self.cfg.qg else "off")

    def cmd_predict(self, m):
        if self.eng2 is None:
            print("  Prediction unavailable (second engine did not start).")
            return
        if m.group(1):
            self.cfg.predict = m.group(1) == "on"
            if not self.cfg.predict:
                self.stop_ponder()
        print("  Prediction:", "on" if self.cfg.predict else "off")

    def cmd_speed(self, m):
        self.cmd_time_value(parse_seconds(m.group(1)))

    def cmd_time(self, m):
        try:
            self.cmd_time_value(parse_seconds(m.group(1)))
        except ValueError as e:
            print("  %s" % e)

    def cmd_time_value(self, seconds):
        self.cfg.movetime = int(seconds * 1000)
        self.drop_prediction("setting changed")
        print("  Thinking time: %gs per move" % seconds)

    def handle_command(self, text):
        """Run a command if the line is one. Returns True if it was."""
        for pattern, handler in self.commands:
            m = re.fullmatch(pattern, text, re.I | re.S)
            if m:
                try:
                    handler(m)
                except ValueError as e:
                    print("  %s" % e)
                return True
        return False

    # ---------- startup ----------
    @staticmethod
    def _ask(prompt, default, parse):
        while True:
            raw = input("  %s [%s]: " % (prompt, default)).strip().lower()
            if raw == "":
                return None
            try:
                return parse(raw)
            except ValueError as e:
                print("    ", e)

    def setup_wizard(self):
        c = self.cfg
        print()
        if input("Set up the bot first? (aggressive, elo, mistakes, time) [Y/n]: ").strip().lower().startswith("n"):
            return
        print("  Press Enter on any question to keep the value in [ ].")
        v = self._ask("Aggressive 0-10 (0 = off)", c.aggr, parse_aggr)
        if v is not None:
            c.aggr = v
        v = self._ask("Elo 1320-3190 (0 = full strength)", c.elo, parse_elo)
        if v is not None:
            c.elo = v
        v = self._ask("Deliberate mistakes % (0 = off)", int(round(c.mistakes * 100)), parse_mistakes)
        if v is not None:
            c.mistakes = v
        v = self._ask("Time per move: fast / normal / deep / seconds", "%gs" % (c.movetime / 1000.0), parse_seconds)
        if v is not None:
            c.movetime = int(v * 1000)
        v = self._ask("Queen's Gambit as White? y/n", "y" if c.qg else "n", parse_yes_no)
        if v is not None:
            c.qg = v
        self.apply_strength()

    @staticmethod
    def print_help():
        print()
        rule("=")
        print("  bestmove.py  -  type the OPPONENT's moves, I tell you yours")
        rule("=")
        print("  Commands:")
        print("    white / black        pick your side (starts a new game)")
        print("    new                  restart the game")
        print("    undo [n]             take back n half-moves (default 1)")
        print("    undo 2 then Nf6      take back, then enter a move")
        print("    me <move>            you played something other than my move")
        print("    fen <fen>            start from a position")
        print("    fast / normal / deep / time <seconds>   thinking time")
        print("    aggr <0-10>   elo <1320-3190>   mistakes <0-100>")
        print("    qg on/off            Queen's Gambit as White")
        print("    predict on/off       guess the opponent's reply in advance")
        print("    Enter (empty line)   your guess was right")
        print("    quit")
        print("  Paste one move or many at once.")
        rule("-")

    # ---------- main loop ----------
    def run(self):
        self.setup_wizard()
        print("  Settings: " + self.cfg.summary())
        print("  (Change later: aggr, elo, mistakes, fast/normal/deep, time <s>, qg, predict)")
        self.print_help()
        ans = input("Are you playing White or Black? [W/b]: ").strip().lower()
        threading.Thread(target=_stdin_reader, daemon=True).start()
        self.new_game(not ans.startswith("b"))

        while True:
            try:
                raw = read_block()
            except KeyboardInterrupt:
                break
            if raw is None:
                break
            text = raw.strip()
            if not text:
                self.accept_guess()
                continue
            if text.lower() in ("quit", "exit", "q"):
                break

            # "undo 2 then Nf6": take back first, then process the move normally
            combo = re.match(r"^undo(?:\s+(\d+))?(?:\s+then)?\s+(?!\d)(.+)$", text, re.I | re.S)
            if combo:
                if not self.cmd_undo(combo):
                    continue
                text = combo.group(2).strip()

            if not self.handle_command(text):
                self.handle_moves(text)


def main():
    exe = find_stockfish(sys.argv[1] if len(sys.argv) > 1 else None)
    if not exe:
        print("Could not find Stockfish. Run:  python bestmove.py \"C:\\path\\to\\stockfish.exe\"")
        return 1
    bot = Bot(exe)
    try:
        bot.run()
    finally:
        bot.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
