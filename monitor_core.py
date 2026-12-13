"""Pure helpers for the real time monitoring page (no Flask / database imports, so they are easy to test)."""

def pct(a, b):
    return round(a * 100 / b, 2) if b else 0.0

def tone(p):
    """Progress colour class: strong progress / middling / low."""
    return "good" if p >= 70 else "mid" if p >= 30 else "low"

def _row(name, reg, sc, day, dup):
    p = min(pct(sc, reg), 100.0)
    un = max(reg - sc, 0)
    return dict(name=name, reg=reg, sc=sc, day=day, un=un, dup=dup, pct=p, upct=pct(un, reg), tone=tone(p))

def _order(name):
    return (name == "-", name.casefold(), name)      # alphabetical, unknown ("-") last

def build(reg, sc, day, dup):
    """Each argument maps (municipality, barangay) -> count.
    Returns (municipalities, barangays_by_municipality, totals); everything sorted alphabetically."""
    by = {}
    for m, b in set(reg) | set(sc) | set(day) | set(dup):
        by.setdefault(m, []).append(b)
    munis, brg = [], {}
    for m in sorted(by, key=_order):
        rows = [_row(b, reg.get((m, b), 0), sc.get((m, b), 0), day.get((m, b), 0), dup.get((m, b), 0)) for b in sorted(by[m], key=_order)]
        brg[m] = rows
        t = _row(m, *(sum(r[k] for r in rows) for k in ("reg", "sc", "day", "dup")))
        t["barangays"] = len(rows)
        munis.append(t)
    tot = _row("TOTAL", *(sum(m[k] for m in munis) for k in ("reg", "sc", "day", "dup")))
    return munis, brg, tot
