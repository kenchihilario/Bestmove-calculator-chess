#!/usr/bin/env python3
"""arena.py - make two chess bots fight each other (bot vs bot).

Put this file in the SAME folder as:
    bestmoveag.py   (new aggressive style, level 1-10)   <- needed
    bestmove.py     (old aggressive style)               <- optional

Run:
    python arena.py
    python arena.py "C:\\path\\to\\stockfish.exe"

Each bot has its own settings: style (aggr), deliberate mistakes, Elo limit, time per move.
Press Ctrl+C any time to stop and see the score.
"""
import importlib.util
import os
import random
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def load(fname, modname):
    path = os.path.join(HERE, fname)
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ag = load("bestmoveag.py", "bestmoveag_mod")
old = load("bestmove.py", "bestmove_old_mod")
if ag is None:
    print("Missing bestmoveag.py. Put arena.py in the same folder as bestmoveag.py.")
    sys.exit(1)

BIG = 100000


# ---------------------------------------------------------------- helpers
def parse_score(info):
    """Score from the side-to-move view -> (centipawn-like number, mate or None)."""
    m = re.search(r"score (cp|mate) (-?\d+)", info or "")
    if not m:
        return 0, None
    v = int(m.group(2))
    if m.group(1) == "mate":
        return (BIG - abs(v)) * (1 if v > 0 else -1), v
    return v, None


def white_view(info, white_to_move):
    """Return (number, text) from White's point of view."""
    cp, mate = parse_score(info)
    sign = 1 if white_to_move else -1
    if mate is not None:
        s = sign * (1 if mate > 0 else -1)
        return s * (BIG - abs(mate)), ("+" if s > 0 else "-") + "M%d" % abs(mate)
    return sign * cp, "%+.2f" % (sign * cp / 100.0)


def pos_key(b):
    return ("".join(p or "." for p in b.sq), b.white, "".join(sorted(b.castle)), b.ep)


def insufficient(b):
    pieces = [p for p in b.sq if p and p.upper() != "K"]
    return not pieces or (len(pieces) == 1 and pieces[0].upper() in "NB")


def book_pick(board, infos, window=35):
    """Random opening: pick any top line within `window` centipawns of the best."""
    legal = {board.uci(m) for m in board.legal()}
    lines = []
    for k in range(1, 7):
        info = infos.get(k)
        pv = re.search(r" pv (\S+)", info or "")
        cp, mate = parse_score(info)
        if pv and mate is None and pv.group(1) in legal:
            lines.append((k, cp, pv.group(1)))
    if not lines:
        return None
    top = lines[0][1]
    ok = [(k, u) for k, cp, u in lines if top - cp <= window]
    k, u = random.choice(ok)
    return u, k


# ---------------------------------------------------------------- player
class Player:
    def __init__(self, name, exe, aggr="off", mistake=0, elo=0, secs=0.5, threads=1):
        self.name = name
        self.aggr = aggr                 # "off", "old", or 1..10 (new style)
        self.mistake = mistake / 100.0
        self.elo = elo
        self.ms = int(secs * 1000)
        self.score = 0.0
        self.w = self.d = self.l = 0
        self.eng = ag.Engine(exe)
        for n, v in (("Threads", threads), ("Hash", 256), ("Ponder", "false"),
                     ("MultiPV", 6), ("Skill Level", 20)):
            try:
                self.eng.set_option(n, v)
            except Exception:
                pass
        try:
            if elo:
                self.eng.set_option("UCI_LimitStrength", "true")
                self.eng.set_option("UCI_Elo", max(1320, min(3190, elo)))
            else:
                self.eng.set_option("UCI_LimitStrength", "false")
        except Exception:
            pass

    def info(self):
        bits = []
        bits.append("aggr " + str(self.aggr))
        bits.append("mistake %d%%" % round(self.mistake * 100))
        if self.elo:
            bits.append("elo %d" % self.elo)
        bits.append("%.1fs" % (self.ms / 1000.0))
        return ", ".join(bits)

    def new_game(self):
        try:
            self.eng.send("ucinewgame")
        except Exception:
            pass

    def choose(self, board, start_fen, ucis, ply, book_plies):
        """Returns (uci, infos, pick_k, note)."""
        best, infos = self.eng.best(start_fen, ucis, self.ms, 6)
        pick_k, note = 1, ""
        if ply < book_plies:
            alt = book_pick(board, infos)
            if alt:
                best, pick_k = alt
                note = "random opening"
            return best, infos, pick_k, note
        slip = None
        if self.mistake and random.random() < self.mistake:
            slip = ag.pick_mistake(board, best, infos)
        if slip:
            best, pick_k, loss = slip
            note = "mistake, about %.1f pawns worse" % (loss / 100.0)
        elif self.aggr == "old" and old is not None:
            before = best
            best, pick_k = old.pick_aggressive(board, best, infos)
            if best != before:
                note = "aggressive (old)"
        elif isinstance(self.aggr, int) and self.aggr > 0:
            before = best
            best, pick_k = ag.pick_aggressive(board, best, infos, self.aggr)
            if best != before:
                note = "aggressive: " + (ag.pick_aggressive.note or "more active")
        return best, infos, pick_k, note

    def close(self):
        self.eng.close()


# ---------------------------------------------------------------- display
LIVE = True


def clear():
    if LIVE:
        sys.stdout.write("\033[H\033[2J")


def render(board, white, black, gno, gtotal, sans, last_text):
    clear()
    print("=" * 52)
    print(" ARENA   game %d of %d" % (gno, gtotal))
    print(" White: %s  (%s)" % (white.name, white.info()))
    print(" Black: %s  (%s)" % (black.name, black.info()))
    print("=" * 52)
    for r in range(7, -1, -1):
        print("  %d  " % (r + 1) + " ".join(board.sq[r * 8 + f] or "." for f in range(8)))
    print("\n     a b c d e f g h\n")
    if sans:
        recent = []
        start = max(0, len(sans) - 8)
        for i in range(start, len(sans)):
            recent.append(("%d. " % (i // 2 + 1) if i % 2 == 0 else "") + sans[i])
        print(" Moves: " + " ".join(recent))
    if last_text:
        print(" Last : " + last_text)
    print()


# ---------------------------------------------------------------- one game
def play_game(white, black, gno, gtotal, book_plies, adjudicate, max_plies=400):
    board = ag.Board()
    start_fen = ag.START_FEN
    ucis, sans = [], []
    seen = {pos_key(board): 1}
    big_run, big_side = 0, 0
    white.new_game()
    black.new_game()
    last_text = ""
    render(board, white, black, gno, gtotal, sans, last_text)

    while True:
        legal = board.legal()
        mover = white if board.white else black
        if not legal:
            if board.in_check():
                res = "0-1" if board.white else "1-0"
                return res, "checkmate", sans
            return "1/2-1/2", "stalemate", sans
        if board.half >= 100:
            return "1/2-1/2", "50-move rule", sans
        if seen[pos_key(board)] >= 3:
            return "1/2-1/2", "threefold repetition", sans
        if insufficient(board):
            return "1/2-1/2", "not enough pieces", sans
        if len(ucis) >= max_plies:
            return "1/2-1/2", "too long (%d plies)" % max_plies, sans

        if LIVE:
            print(" %s (%s) is thinking..." % ("White" if board.white else "Black", mover.name),
                  flush=True)
        best, infos, pick_k, note = mover.choose(board, start_fen, ucis, len(ucis), book_plies)
        move = next((m for m in legal if board.uci(m) == best), None)
        if move is None:
            move = legal[0]
            best = board.uci(move)
            note = "engine gave a bad move, random legal move used"

        num, txt = white_view(infos.get(pick_k, infos.get(1, "")), board.white)
        san = board.san(move)
        was_white = board.white
        sans.append(san)
        ucis.append(best)
        board.push(move)
        seen[pos_key(board)] = seen.get(pos_key(board), 0) + 1

        last_text = "%s played %s   eval %s (White view)%s" % (
            mover.name, san, txt, ("   [" + note + "]") if note else "")
        if LIVE:
            render(board, white, black, gno, gtotal, sans, last_text)
        else:
            movenum = (len(sans) + 1) // 2
            print("%s%s %-8s %-22s eval %-7s %s" % (
                ("%3d. " % movenum) if was_white else "     ", "W" if was_white else "B",
                san, mover.name[:22], txt, ("[" + note + "]") if note else ""), flush=True)

        # adjudication: one side is way ahead for a long time
        if adjudicate:
            side = 1 if num >= 1000 else (-1 if num <= -1000 else 0)
            if side != 0 and side == big_side:
                big_run += 1
            else:
                big_side, big_run = side, (1 if side != 0 else 0)
            if big_run >= 8:
                return ("1-0" if side > 0 else "0-1"), "adjudicated (huge advantage)", sans


# ---------------------------------------------------------------- pgn
def save_pgn(path, white, black, result, reason, sans, gno):
    lines = ['[Event "Arena game %d"]' % gno,
             '[Date "%s"]' % time.strftime("%Y.%m.%d"),
             '[White "%s"]' % white.name,
             '[Black "%s"]' % black.name,
             '[Result "%s"]' % result,
             '[Termination "%s"]' % reason, ""]
    text = []
    for i, s in enumerate(sans):
        if i % 2 == 0:
            text.append("%d." % (i // 2 + 1))
        text.append(s)
    text.append(result)
    out, cur = [], ""
    for tok in text:
        if len(cur) + len(tok) + 1 > 80:
            out.append(cur)
            cur = tok
        else:
            cur = (cur + " " + tok).strip()
    out.append(cur)
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines + out) + "\n\n")


# ---------------------------------------------------------------- setup
def ask(prompt, default, cast=str):
    while True:
        raw = input("%s [%s]: " % (prompt, default)).strip()
        if raw == "":
            return default
        try:
            return cast(raw)
        except Exception:
            print("  Please type a valid value.")


def ask_aggr(prompt, default):
    while True:
        raw = input("%s [%s]: " % (prompt, default)).strip().lower()
        if raw == "":
            return default
        if raw in ("off", "0", "no"):
            return "off"
        if raw == "old":
            if old is None:
                print("  bestmove.py not found next to arena.py, so 'old' is not available.")
                continue
            return "old"
        if raw.isdigit() and 1 <= int(raw) <= 10:
            return int(raw)
        print("  Type off, old, or a number 1-10.")


def get_setup():
    print("Pick a fight:")
    print("  1) NEW aggressive (bestmoveag.py, level 5)  vs  OLD aggressive (bestmove.py)")
    print("  2) Aggressive (level 5)  vs  Normal (aggr off)")
    print("  3) Perfect  vs  Makes mistakes (30%)")
    print("  4) Custom (set everything yourself)")
    choice = ask("Choice", "1")
    old_ok = old is not None
    if choice == "1":
        a = ["bestmoveag (new, aggr 5)", 5, 0, 0]
        b = ["bestmove (old aggr)" if old_ok else "plain", "old" if old_ok else "off", 0, 0]
        if not old_ok:
            print("  bestmove.py not found, so Bot B is plain instead.")
    elif choice == "2":
        a = ["Aggressive 5", 5, 0, 0]
        b = ["Normal", "off", 0, 0]
    elif choice == "3":
        a = ["Perfect", "off", 0, 0]
        b = ["Mistakes 30%", "off", 30, 0]
    else:
        a = b = None
    secs = ask("Seconds per move for both bots", 0.5, float)
    players = []
    for tag, preset in (("A", a), ("B", b)):
        if preset is None:
            print("\n--- Bot %s ---" % tag)
            name = ask("Name", "Bot " + tag)
            aggr = ask_aggr("Aggressive: off / old / 1-10", 5 if tag == "A" else "off")
            mist = ask("Deliberate mistakes % (0-100)", 0, float)
            elo = ask("Elo limit (0 = full strength, else 1320-3190)", 0, int)
            s = ask("Seconds per move", secs, float)
            players.append(dict(name=name, aggr=aggr, mistake=mist, elo=elo, secs=s))
        else:
            players.append(dict(name=preset[0], aggr=preset[1], mistake=preset[2],
                                elo=preset[3], secs=secs))
    print()
    games = ask("How many games (colors swap each game)", 2, int)
    book = ask("Random opening plies (0 = none, more = different games)", 6, int)
    live = ask("Live board? (y/n)", "y").lower().startswith("y")
    adj = ask("Stop early when one side is hugely ahead? (y/n)", "y").lower().startswith("y")
    return players, games, book, live, adj


# ---------------------------------------------------------------- main
def scoreboard(a, b, played):
    print("\n" + "=" * 52)
    print(" SCORE after %d game(s)" % played)
    for p in (a, b):
        print("  %-26s %4.1f pts   (W %d  D %d  L %d)" % (p.name, p.score, p.w, p.d, p.l))
    print("=" * 52)


def main():
    global LIVE
    exe = ag.find_stockfish(sys.argv[1] if len(sys.argv) > 1 else None)
    if not exe:
        print('Could not find Stockfish. Run:  python arena.py "C:\\path\\to\\stockfish.exe"')
        return 1
    if os.name == "nt":
        os.system("")          # turn on ANSI colors/clear in Windows terminal
    print("Using engine:", exe)
    cfg, games, book, LIVE, adj = get_setup()
    threads = max(1, (os.cpu_count() or 2) // 2)
    a = Player(threads=threads, **{**cfg[0]}, exe=exe)
    b = Player(threads=threads, **{**cfg[1]}, exe=exe)
    pgn = os.path.join(HERE, "arena_games.pgn")
    played = 0
    try:
        for g in range(games):
            white, black = (a, b) if g % 2 == 0 else (b, a)
            result, reason, sans = play_game(white, black, g + 1, games, book, adj)
            played += 1
            if result == "1-0":
                white.score += 1; white.w += 1; black.l += 1
                msg = "%s (White) wins" % white.name
            elif result == "0-1":
                black.score += 1; black.w += 1; white.l += 1
                msg = "%s (Black) wins" % black.name
            else:
                white.score += .5; black.score += .5; white.d += 1; black.d += 1
                msg = "Draw"
            save_pgn(pgn, white, black, result, reason, sans, g + 1)
            print(" GAME %d OVER: %s  [%s]   %s" % (g + 1, result, reason, msg))
            scoreboard(a, b, played)
            time.sleep(1.5 if LIVE else 0)
    except KeyboardInterrupt:
        print("\nStopped.")
        scoreboard(a, b, played)
    finally:
        a.close()
        b.close()
    if played:
        print("Games saved to", pgn)
    return 0


if __name__ == "__main__":
    sys.exit(main())
