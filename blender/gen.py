"""plan JSON -> furnished 3D house -> baked lighting -> web model (house.glb + lightmaps + meta.json).
Run: blender -b --factory-startup -P planto3d/blender/gen.py -- plan.json OUTDIR [--quality draft|high] [--no-bake]
Progress lines: 'PROGRESS <0-100> <message>' on stdout (read by the server)."""
import json, math, os, shutil, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..")]
argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
PLAN, JOB = os.path.abspath(argv[0]), os.path.abspath(argv[1])
QUALITY = argv[argv.index("--quality") + 1] if "--quality" in argv else "high"
BAKE = "--no-bake" not in argv
os.makedirs(JOB, exist_ok=True)

import bpy  # noqa: E402
from lib import *  # noqa: E402,F401
import lib  # noqa: E402
import furnish  # noqa: E402
from quantities import FLOOR_MAT, TILE_H, opening_heights, zone_at  # noqa: E402  (shared with the quantities sheet)
import themes  # noqa: E402
from mathutils import Vector  # noqa: E402


def progress(p, msg):
    print(f"PROGRESS {int(p)} {msg}", flush=True)


plan = json.load(open(PLAN))
H, SLAB = plan.get("floor_height", 10.0), plan.get("slab", 0.5)
FFH = H + SLAB
lib.WALL_H = H
floors = plan["floors"]
NF = len(floors)
T = themes.load(plan.get("theme"))       # furniture, decor, colours and floors of the interior theme
progress(2, "building walls")

mat("tile", tex="large_floor_tiles_02", tile=1.5)
mat("pavers", tex="herringbone_pavement", tile=1.6)
mat("asphalt", tex="asphalt_02", tile=4.0)
mat("footpath", tex="square_concrete_pavers", tile=1.5)
mat("pebbles", tex="dry_river_pebbles", tile=0.8)
mat("terrace", tex="concrete_tiles", tile=1.5)
mat("turf", tex="leafy_grass", tile=1.0, tint=(0.5, 0.75, 0.35))
mat("exterior", (0.93, 0.91, 0.87), 0.9, tex="white_plaster_02", tile=2.5, albedo=False)
mat("cushion", rough=0.95, tex="caban", tile=0.5, tint=(0.55, 0.45, 0.35))

OPEN_SKY = {"open", "garden", "yard"}      # no slab above these
FINISHES = themes.FINISHES                 # the walkthrough can swap these


def linear(hexc):                          # "#rrggbb" (sRGB) -> Blender's linear colour values
    return tuple(v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in (int(hexc[i:i + 2], 16) / 255 for i in (1, 3, 5)))


wall_hex = plan.get("wall_color") or T["wall"]     # picked on the review page, else the theme's; absent = lib's warm white
if wall_hex:
    MATS["wall"].node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (*linear(wall_hex), 1)


# ------------------------------------------------------------------ helpers
def window_parts(windows):
    """frame + glass boxes for (x0,x1,y0,y1,sill,head) given at exact wall thickness."""
    out = []
    for x0, x1, y0, y1, s, h in windows:
        fr = 0.18
        if (x1 - x0) > (y1 - y0):
            ym = (y0 + y1) / 2
            t0, t1 = ym - 0.1, ym + 0.1
            out += [(x0, x1, t0, t1, s, s + fr, "frame"), (x0, x1, t0, t1, h - fr, h, "frame"),
                    (x0, x0 + fr, t0, t1, s, h, "frame"), (x1 - fr, x1, t0, t1, s, h, "frame")]
            n = max(1, round((x1 - x0) / 2.5))
            out += [(x0 + (x1 - x0) * i / n - fr / 2, x0 + (x1 - x0) * i / n + fr / 2, t0, t1, s, h, "frame") for i in range(1, n)]
            out.append((x0, x1, ym - 0.01, ym + 0.01, s, h, "glass"))
        else:
            xm = (x0 + x1) / 2
            t0, t1 = xm - 0.1, xm + 0.1
            out += [(t0, t1, y0, y1, s, s + fr, "frame"), (t0, t1, y0, y1, h - fr, h, "frame"),
                    (t0, t1, y0, y0 + fr, s, h, "frame"), (t0, t1, y1 - fr, y1, s, h, "frame")]
            n = max(1, round((y1 - y0) / 2.5))
            out += [(t0, t1, y0 + (y1 - y0) * i / n - fr / 2, y0 + (y1 - y0) * i / n + fr / 2, s, h, "frame") for i in range(1, n)]
            out.append((xm - 0.01, xm + 0.01, y0, y1, s, h, "glass"))
    return out


def bbox_of(rs):
    return (min(r[0] for r in rs), max(r[1] for r in rs), min(r[2] for r in rs), max(r[3] for r in rs))


def boxes_minus(base, holes):
    return disjoint(subtract_all([base], holes))


CURTAIN_ROOMS = {"bedroom", "living", "dining", "study", "room", "dress", "puja"}


def curtains(f, items):
    """linen curtains on a brass rod at each full-size window of a living room or bedroom, on the room side.
    Floor length, unless furniture stands in front of the window: then they stop above the sill."""
    for o in f["openings"]:
        if o["type"] != "window":
            continue
        sill, head = opening_heights(f, o)
        if sill >= 5:                        # high ventilator or bathroom window
            continue
        x0, x1, y0, y1 = o["rect"]
        along_x = o["axis"] == "x"
        a0, a1 = (x0, x1) if along_x else (y0, y1)
        for side in (-1, 1):
            face = (y0 if side < 0 else y1) if along_x else (x0 if side < 0 else x1)
            probe = (((x0 + x1) / 2, face + side), (face + side, (y0 + y1) / 2))[not along_x]
            zn = zone_at(f, *probe)
            if not zn or zn["type"] not in CURTAIN_ROOMS:
                continue
            plane = face + side * 0.3
            strip = (a0 - 0.6, a1 + 0.6, *sorted((face, face + side * 1.2)))
            if not along_x:
                strip = (strip[2], strip[3], strip[0], strip[1])
            blocked = any(it.get("box") and overlap((*strip, 0, 1), (*it["box"], 0, 1)) for it in items)
            bottom = sill - 0.3 if blocked else 0.1
            rod = min(head + 0.6, lib.WALL_H - 0.3)
            c = (a0 + a1) / 2
            # past the window edge by 0.6 ft, unless a door or another window is right there
            line = lambda q: (q["rect"][2] + q["rect"][3]) / 2 if along_x else (q["rect"][0] + q["rect"][1]) / 2
            near = [(q["rect"][0], q["rect"][1]) if along_x else (q["rect"][2], q["rect"][3]) for q in f["openings"]
                    if q is not o and q["axis"] == o["axis"] and abs(line(q) - line(o)) < 0.3]     # same wall
            ext = [0.05 if any(a0 - 0.8 <= e <= a0 + 0.01 for _, e in near) else 0.6,
                   0.05 if any(a1 - 0.01 <= e <= a1 + 0.8 for e, _ in near) else 0.6]
            r = item("curtain", c if along_x else plane, plane if along_x else c, 0 if along_x else 90)
            lo, hi = a0 - ext[0] - c, a1 + ext[1] - c           # rod ends, local x
            p_cyl(r, "curtain_rod", 0.05, 0.05, hi - lo + 0.2, "brass", (lo - 0.1, 0, rod), rot=(0, 90, 0), segs=12)
            for e in (lo - 0.1, hi + 0.1):
                p_cyl(r, "rod_end", 0.1, 0.1, 0.12, "brass", (e - 0.06, 0, rod), rot=(0, 90, 0), segs=12)
            pw = max(1.3, (a1 - a0) * 0.3)
            for e, s_ in ((lo, 1), (hi, -1)):                 # each panel gathered at one end of the rod
                p_pleats(r, "curtain", pw, rod - bottom, "curtain", (e + s_ * pw / 2, 0, bottom))
            done(r, collide=False)


# ------------------------------------------------------------------ stairs
def stair_parts(f, rise):
    """flights + landing from the detected tread runs. The flight next to the UP word starts at floor level
    at its UP end; the next flight starts where the previous one ended (dog-leg). -> (boxes, meta)"""
    fl = [dict(s) for s in f["stairs"]]
    if not fl:
        return [], []
    up = [s for s in fl if s["up"]] or fl[:1]
    order = [up[0]] + [s for s in fl if s is not up[0]]
    boxes, meta = [], []
    z = 0.0
    prev_end = None
    per = rise / len(order)
    for k, s in enumerate(order):
        x0, x1, y0, y1 = s["rect"]
        ax = 0 if s["axis"] == "x" else 1      # direction of travel along x or y
        lo, hi = (x0, x1) if ax == 0 else (y0, y1)
        if k == 0:
            # start at the end nearest to the UP word
            w = next((p for p in s["words"] if p[0].startswith("UP")), None)
            pos = (w[1], w[2]) if w else ((x0 + x1) / 2, (y0 + y1) / 2)
            start = lo if abs(pos[ax] - lo) < abs(pos[ax] - hi) else hi
        else:
            start = lo if abs(prev_end - lo) < abs(prev_end - hi) else hi
        d = 1 if start == lo else -1
        n = max(3, s["steps"])
        run = (hi - lo) / n
        for i in range(n):
            a = start + d * i * run
            b = a + d * run
            a, b = min(a, b), max(a, b)
            zt = z + per * (i + 1) / n
            zb = max(0.0, z + per * i / n - 0.6)      # a 0.6 ft waist, not solid to the floor: the flight of the storey
            bx = (a, b, y0, y1, zb, zt) if ax == 0 else (x0, x1, a, b, zb, zt)     # above stands over this one
            boxes.append((*bx, "stair"))
        end = start + d * (hi - lo)
        meta.append(dict(rect=[x0, x1, y0, y1], axis=s["axis"], start=start, dir=d, z0=z, z1=z + per))
        z += per
        prev_end = end
        # landing beyond this flight's end, across the whole stair, if another flight follows
        if k + 1 < len(order):
            sb = bbox_of([q["rect"] for q in order])
            depth = (y1 - y0) if ax == 0 else (x1 - x0)
            if ax == 0:
                L = (end, end + d * depth) if d > 0 else (end + d * depth, end)
                lb = (max(L[0], sb[0] - depth), min(L[1], sb[1] + depth), sb[2], sb[3])
            else:
                L = (end, end + d * depth) if d > 0 else (end + d * depth, end)
                lb = (sb[0], sb[1], max(L[0], sb[2] - depth), min(L[1], sb[3] + depth))
            boxes.append((*lb, z - 0.5, z, "stair"))
            meta.append(dict(rect=list(lb), landing=True, z0=z, z1=z))
    return boxes, meta


# ------------------------------------------------------------------ procedural furniture not in lib
def nightstand(x, y, rot):
    group("nightstand", [(-0.75, 0.75, -0.7, 0.7, 0.2, 2.0, "teak"), (-0.7, 0.7, -0.75, -0.7, 1.15, 1.95, "laminate_w"),
                         (-0.2, 0.2, -0.82, -0.75, 1.5, 1.6, "brass")], x, y, rot, bevel=0.02)
    table_lamp(x, y, rot, 2.0)


def table_lamp(x, y, rot, z):
    r = item("table_lamp", x, y, rot, z=z)
    p_cyl(r, "lamp_base", 0.18, 0.12, 0.7, "ceramic")
    p_cyl(r, "lamp_shade", 0.45, 0.3, 0.6, "curtain", (0, 0, 0.7), solid=0.01)
    done(r, collide=False)


def sofa(x, y, rot, w=7.0, style="contemporary"):
    """velvet sofa: rounded arms and back, loose seat and back cushions, throw pillows, brass feet.
    style low: a low, square linen sofa on slim oak legs"""
    hw = w / 2
    r = item("sofa", x, y, rot)
    if style == "low":
        for sx in (-1, 1):
            for sy in (-1, 1):
                p_box(r, "sofa_leg", 0.12, 0.12, 0.4, "teak", (sx * (hw - 0.3), sy * 1.15, 0), bevel=0.01)
        p_soft(r, "sofa_base", w, 3.0, 0.5, "linen_sofa", (0, 0, 0.4), r=0.06)
        for s_ in (-1, 1):
            p_soft(r, "sofa_arm", 0.45, 3.0, 1.15, "linen_sofa", (s_ * (hw - 0.22), 0, 0.4), r=0.08)
        p_soft(r, "sofa_back", w - 0.9, 0.5, 1.6, "linen_sofa", (0, 1.25, 0.4), r=0.08)
        n = max(2, round((w - 0.9) / 2.6))
        cw = (w - 0.9) / n
        for i in range(n):
            cx = -hw + 0.45 + cw * (i + 0.5)
            p_soft(r, "seat_cushion", cw - 0.03, 2.45, 0.42, "linen_sofa", (cx, -0.2, 0.9), r=0.1)
            p_soft(r, "back_cushion", cw - 0.05, 0.5, 1.2, "linen_sofa", (cx, 0.78, 1.25), (-8, 0, 0), r=0.14)
        for s_, m in ((-1, "boucle"), (1, "jacquard")):
            p_soft(r, "throw_pillow", 1.25, 0.35, 1.25, m, (s_ * (hw - 1.3), 0.35, 1.38), (-18, 0, -s_ * 10), r=0.2)
        return done(r)
    for sx in (-1, 1):
        for sy in (-1, 1):
            p_cyl(r, "sofa_foot", 0.08, 0.05, 0.35, "brass", (sx * (hw - 0.35), sy * 1.2, 0), segs=16)
    p_soft(r, "sofa_base", w, 3.0, 0.9, "velvet", (0, 0, 0.35), r=0.12)
    for s_ in (-1, 1):
        p_soft(r, "sofa_arm", 0.62, 3.0, 1.9, "velvet", (s_ * (hw - 0.31), 0, 0.35), r=0.25)
    p_soft(r, "sofa_back", w - 1.2, 0.6, 1.55, "velvet", (0, 1.2, 1.2), r=0.2)
    n = max(2, round((w - 1.24) / 2.2))
    cw = (w - 1.24) / n
    for i in range(n):
        cx = -hw + 0.62 + cw * (i + 0.5)
        p_soft(r, "seat_cushion", cw - 0.04, 2.35, 0.55, "velvet", (cx, -0.3, 1.2), r=0.2)
        p_soft(r, "back_cushion", cw - 0.06, 0.55, 1.45, "velvet", (cx, 0.62, 1.68), (-12, 0, 0), r=0.24)
    for s_, m in ((-1, "jacquard"), (1, "boucle")):
        p_soft(r, "throw_pillow", 1.3, 0.38, 1.3, m, (s_ * (hw - 1.45), 0.2, 1.72), (-24, 0, -s_ * 12), r=0.22)
    return done(r)


def coffee_table(x, y, rot, style="contemporary"):
    """tea table: oval white marble top on a walnut base with a shelf; books and a bowl on top.
    style plank: a chunky reclaimed-plank table with a slatted shelf"""
    r = item("coffee_table", x, y, rot)
    if style == "plank":
        for k in range(3):
            p_box(r, "plank_top", 3.6, 0.64, 0.16, "raw_planks", (0, -0.66 + 0.66 * k, 1.29), bevel=0.02)
        for sx in (-1, 1):
            for sy in (-1, 1):
                p_box(r, "plank_leg", 0.3, 0.3, 1.29, "raw_planks", (sx * 1.5, sy * 0.68, 0), bevel=0.02)
            p_box(r, "plank_rail", 0.22, 1.6, 0.18, "raw_planks", (sx * 1.5, 0, 0.35), bevel=0.01)
        for k in range(4):
            p_box(r, "plank_shelf", 2.8, 0.34, 0.08, "raw_planks", (0, -0.6 + 0.4 * k, 0.45), bevel=0.01)
        p_box(r, "book", 0.9, 0.65, 0.1, "blue_accent", (-0.8, 0.05, 1.45), (0, 0, 8), bevel=0.01)
        p_bowl(r, "bowl", 0.4, 0.25, "ceramic", (0.7, 0.0, 1.7))
        return done(r)
    p_cyl(r, "table_top", 1.0, 1.0, 0.1, "marble_top", (0, 0, 1.35), sx=1.8, segs=64, bevel=0.03, seg=2)
    p_cyl(r, "table_apron", 0.92, 0.92, 0.18, "teak", (0, 0, 1.17), sx=1.82, segs=64)
    p_cyl(r, "table_shelf", 0.85, 0.85, 0.08, "teak", (0, 0, 0.35), sx=1.8, segs=64)
    for sx in (-1, 1):
        for sy in (-1, 1):
            p_cyl(r, "table_leg", 0.07, 0.1, 1.17, "teak", (sx * 1.05, sy * 0.48, 0), segs=16)
    p_box(r, "book", 0.9, 0.65, 0.1, "blue_accent", (-0.7, 0.05, 1.45), (0, 0, 8), bevel=0.01)
    p_box(r, "book", 0.8, 0.6, 0.08, "throw", (-0.68, 0.08, 1.55), (0, 0, -4), bevel=0.01)
    p_bowl(r, "bowl", 0.35, 0.22, "ceramic", (0.75, -0.05, 1.67))
    p_box(r, "tray", 1.0, 0.6, 0.05, "brass", (0.0, 0.0, 0.43), bevel=0.01)
    return done(r)


def tv_unit(x, y, rot):
    group("tv_unit", [(-2.5, 2.5, -0.7, 0.7, 0.5, 1.9, "teak"), (-2.4, 2.4, -0.72, -0.7, 0.7, 1.7, "laminate_w")],
          x, y, rot, bevel=0.02)
    r = math.radians(rot)                 # the unit's back (local +y, 0.7 ft) is on the wall: hang the TV 0.1 ft off it
    tv(x - 0.5 * math.sin(r), y + 0.5 * math.cos(r), rot, z=3.4)


def dining_set(x, y, rot, w=6.0, d=3.2, seats=6, style="contemporary", table=None, chairs=None):
    """table (style oak: slim top on tapered legs; classic: walnut with an apron and turned legs; table: a model
    piece fitted to w x d) and seats/2 chairs a side (chairs: the theme's chair piece)"""
    hw, hd = w / 2, d / 2
    a = math.radians(rot)
    if table:
        place_piece(table, (x - (hw if rot % 180 == 0 else hd), x + (hw if rot % 180 == 0 else hd),
                            y - (hd if rot % 180 == 0 else hw), y + (hd if rot % 180 == 0 else hw)), rot, "dining_set")
    elif style == "oak":
        r = item("dining_table", x, y, rot)
        p_box(r, "table_top", w, d, 0.12, "teak", (0, 0, 2.4), bevel=0.03)
        for sx in (-1, 1):
            for sy in (-1, 1):
                p_cyl(r, "table_leg", 0.06, 0.1, 2.4, "teak", (sx * (hw - 0.45), sy * (hd - 0.35), 0), segs=20)
        done(r)
    elif style == "classic":
        r = item("dining_table", x, y, rot)
        p_box(r, "table_top", w, d, 0.16, "teak", (0, 0, 2.36), bevel=0.04)
        p_box(r, "table_apron", w - 0.5, d - 0.5, 0.35, "teak", (0, 0, 2.01), bevel=0.02)
        for sx in (-1, 1):
            for sy in (-1, 1):                   # turned legs: a vase on a column on a foot
                lx, ly = sx * (hw - 0.4), sy * (hd - 0.4)
                p_cyl(r, "leg_foot", 0.13, 0.1, 0.25, "teak", (lx, ly, 0), segs=24)
                p_cyl(r, "leg_vase", 0.1, 0.19, 0.55, "teak", (lx, ly, 0.25), segs=24)
                p_cyl(r, "leg_vase", 0.19, 0.08, 0.5, "teak", (lx, ly, 0.8), segs=24)
                p_cyl(r, "leg_column", 0.08, 0.1, 0.71, "teak", (lx, ly, 1.3), segs=24)
                p_box(r, "leg_block", 0.28, 0.28, 0.35, "teak", (lx, ly, 2.01), bevel=0.02)
        done(r)
    else:
        group("dining_table", [(-hw, hw, -hd, hd, 2.35, 2.5, "teak"),
                               *[(sx * (hw - 0.4) - 0.12, sx * (hw - 0.4) + 0.12, sy * (hd - 0.4) - 0.12, sy * (hd - 0.4) + 0.12, 0, 2.35, "teak")
                                 for sx in (-1, 1) for sy in (-1, 1)]], x, y, rot, bevel=0.02)
    cw, cd = (themes.LIBRARY[chairs][1:3] if chairs in themes.LIBRARY else (1.6, 1.7))
    per = seats // 2
    for side in (-1, 1):
        for i in range(per):
            cx = -hw + w * (i + 0.5) / per
            cy = side * (hd + (cd / 2 - 0.25 if chairs in themes.LIBRARY or chairs == "upload" else 0.6))
            wx, wy = x + cx * math.cos(a) - cy * math.sin(a), y + cx * math.sin(a) + cy * math.cos(a)
            crot = rot + (180 if side < 0 else 0)          # backrest on the side away from the table
            if chairs in themes.LIBRARY or chairs == "upload":
                place_piece(chairs, (wx - cw / 2, wx + cw / 2, wy - cd / 2, wy + cd / 2) if crot % 180 == 0 else
                            (wx - cd / 2, wx + cd / 2, wy - cw / 2, wy + cw / 2), crot, "dining_chair")
            elif chairs == "@plain":
                plain_chair(wx, wy, crot)
            else:
                chair(wx, wy, crot)


def plain_chair(x, y, rot):
    """oak frame, linen seat pad, a gently curved two-rail back (front faces -y at rot 0, back on +y)"""
    r = item("chair", x, y, rot)
    for sx in (-1, 1):
        p_cyl(r, "chair_leg", 0.05, 0.065, 1.45, "teak", (sx * 0.62, -0.6, 0), segs=16)
        p_box(r, "chair_back_leg", 0.12, 0.12, 2.95, "teak", (sx * 0.62, 0.62, 0), (-6, 0, 0), bevel=0.02)
    p_box(r, "chair_seat", 1.5, 1.5, 0.12, "teak", (0, 0, 1.45), bevel=0.03)
    p_soft(r, "chair_pad", 1.38, 1.38, 0.14, "linen_sofa", (0, -0.02, 1.57), r=0.05)
    for z in (2.2, 2.65):
        p_box(r, "chair_rail", 1.36, 0.08, 0.22, "teak", (0, 0.7, z), bevel=0.02)
    return done(r, collide=False)


def chair(x, y, rot):
    """at rot 0 the backrest ends up on +y (drawn on -y, turned 180 by the group call)"""
    group("chair", [(-0.8, 0.8, -0.8, 0.8, 1.45, 1.6, "teak"), (-0.8, 0.8, -0.85, -0.7, 1.6, 3.2, "teak"),
                    *[(sx * 0.65 - 0.07, sx * 0.65 + 0.07, sy * 0.65 - 0.07, sy * 0.65 + 0.07, 0, 1.45, "teak")
                      for sx in (-1, 1) for sy in (-1, 1)],
                    (-0.7, 0.7, -0.7, 0.7, 1.6, 1.75, "cushion")], x, y, rot + 180, bevel=0.02, collide=False)


def car(x, y, rot):
    place("covered_car", x, y, rot, collide=False)


import bmesh, random  # noqa: E402

mat("foliage", rough=0.9, tex="leafy_grass", tile=0.6, tint=(0.35, 0.55, 0.25))
mat("bark", (0.25, 0.18, 0.12), 0.9)


def blob(root, name, r, loc, mn="foliage", sub=2, jitter=0.18, seed=0):
    """lumpy low-poly sphere (icosphere with random push) for foliage"""
    rnd = random.Random(seed)
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=sub, radius=r * lib.F)
    for v in bm.verts:
        v.co *= 1 + rnd.uniform(-jitter, jitter)
    return lib._mesh_obj(name, bm, mn, root, loc, smooth=60)


def tree(x, y, s=1.0, seed=0):
    """light procedural tree: tapered trunk + clustered canopy (~3k triangles)"""
    rnd = random.Random(seed)
    r = item("tree", x, y, 0)
    p_cyl(r, "trunk", 0.45 * s, 0.25 * s, 9 * s, "bark", segs=12)
    for k in range(6):
        a = rnd.uniform(0, 2 * math.pi)
        d = rnd.uniform(1.0, 3.2) * s
        blob(r, "canopy", rnd.uniform(2.6, 3.8) * s, (math.cos(a) * d, math.sin(a) * d, (9 + rnd.uniform(0, 4)) * s),
             sub=3, seed=seed * 10 + k)
    return done(r, collide=False)


def plant(x, y, rot):
    r = item("plant", x, y, rot)
    p_cyl(r, "pot", 0.55, 0.75, 1.5, "terracotta", segs=24)
    p_cyl(r, "soil", 0.68, 0.68, 0.05, "concrete", (0, 0, 1.4), segs=24)
    for k, (dx, dy, dz, rr) in enumerate(((0, 0, 2.6, 0.9), (0.4, 0.2, 3.3, 0.7), (-0.35, -0.2, 3.1, 0.65), (0, 0.1, 3.9, 0.55))):
        blob(r, "leaves", rr, (dx, dy, dz), sub=2, jitter=0.25, seed=int(rot) + k)
    return done(r, collide=False)


def outdoor_set(x, y, rot):
    place("outdoor_table_chair_set_01", x, y, rot, collide=False)


mat("rug_round", rough=1.0, tex="caban", tile=0.9, tint=(0.86, 0.83, 0.78))


def bathtub(x, y, rot, l=5.4, w=2.6, h=1.8):
    """built-in tub along a wall (long side on local x, back against +y)"""
    t, hl, hw = 0.25, l / 2, w / 2
    group("bathtub", [(-hl, hl, -hw, hw, 0, 0.35, "white_gloss"),
                      (-hl, hl, -hw, -hw + t, 0.35, h, "white_gloss"), (-hl, hl, hw - t, hw, 0.35, h, "white_gloss"),
                      (-hl, -hl + t, -hw + t, hw - t, 0.35, h, "white_gloss"), (hl - t, hl, -hw + t, hw - t, 0.35, h, "white_gloss"),
                      (-hl + 0.4, -hl + 0.55, hw - 0.5, hw - 0.3, h, h + 0.6, "chrome"),
                      (-hl + 0.4, -hl + 0.95, hw - 0.42, hw - 0.36, h + 0.5, h + 0.58, "chrome")], x, y, rot, bevel=0.04)


def round_rug(x, y, r=4.0):
    root = item("round_rug", x, y, 0)
    p_cyl(root, "rug", r, r, 0.05, "rug_round", segs=72)
    done(root, collide=False)


def model(name, x, y, rot=0, z=0.0, scale=1.0):
    place(name, x, y, rot, z=z, scale=scale, collide=False)


UPLOADS, BOUNDS = {}, {}


def protos(piece, slot):
    """the template objects of a theme piece (imported once, then copied per use: glTF instancing), or None"""
    if piece in themes.LIBRARY:
        return lib.load_model(piece)
    key = themes.upload_path(T["id"], slot)
    if key not in UPLOADS:
        before = set(bpy.data.objects)
        try:
            bpy.ops.import_scene.gltf(filepath=key)
        except RuntimeError as e:                    # a broken file: the built-in piece stands in for it
            print("UPLOADED MODEL FAILED", slot, e, flush=True)
        new = [o for o in bpy.data.objects if o not in before]
        for o in new:
            for c in list(o.users_collection):
                c.objects.unlink(o)
            for m in {sl.material for sl in o.material_slots if sl.material and sl.material.use_nodes} if o.type == "MESH" else ():
                lib.glass_from_transmission(m)
        UPLOADS[key] = new if any(o.type == "MESH" for o in new) else None
    return UPLOADS[key]


def place_piece(piece, box, rot, slot, z=0.0):
    """a model piece fitted into box (feet; its front facing the way rot says), standing z ft above the floor.
    -> its height in feet as placed, or None if there is no model to place"""
    objs = protos(piece, slot)
    if not objs:
        return None
    if id(objs) not in BOUNDS:
        bpy.context.view_layer.update()
        pts = [o.matrix_world @ Vector(c) for o in objs if o.type == "MESH" for c in o.bound_box]
        BOUNDS[id(objs)] = (Vector([min(p[i] for p in pts) for i in range(3)]), Vector([max(p[i] for p in pts) for i in range(3)]))
    lo, hi = BOUNDS[id(objs)]
    turn = themes.LIBRARY[piece][4] if piece in themes.LIBRARY else 0
    mw, md = (hi.y - lo.y, hi.x - lo.x) if turn % 180 == 90 else (hi.x - lo.x, hi.y - lo.y)
    x0, x1, y0, y1 = box
    bw, bd = (y1 - y0, x1 - x0) if round(rot) % 180 == 90 else (x1 - x0, y1 - y0)
    s = min(bw * lib.F / max(mw, 1e-6), bd * lib.F / max(md, 1e-6))
    root = bpy.data.objects.new(f"{slot}_{piece}", None)
    collection("furniture").objects.link(root)
    copies = {}
    for o in objs:
        c = o.copy()                                 # shares the mesh
        copies[o] = c
        collection("furniture").objects.link(c)
    for o, c in copies.items():
        if o.parent in copies:
            c.parent = copies[o.parent]
        else:
            c.parent = root
            c.location = o.location - Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))   # centred, standing on z
    root.scale = (s, s, s)
    root.rotation_euler = (0, 0, math.radians(rot + turn))
    root.location = ((x0 + x1) / 2 * lib.F, (y0 + y1) / 2 * lib.F, (lib.LEVEL + z) * lib.F)
    return (hi.z - lo.z) * s / lib.F


def build(it):
    """one furniture item in the theme's piece for its slot: a model fitted to the item's box, or a built-in piece"""
    kw = dict(it["kw"])
    fn, piece = it["fn"], kw.pop("piece", None) or T["slots"].get(it["fn"])
    x, y, rot = it["args"][:3] if len(it["args"]) >= 3 else (0, 0, 0)
    if fn == "dining_set":
        chairs = T["slots"]["dining_chair"]
        if piece in themes.LIBRARY or piece == "upload":
            return dining_set(*it["args"], **{k: v for k, v in kw.items() if k in ("w", "d", "seats")}, table=piece, chairs=chairs)
        return dining_set(*it["args"], **kw, chairs=chairs, **({"style": piece[1:]} if piece and piece != "@contemporary" else {}))
    if piece in themes.LIBRARY or piece == "upload":
        h = place_piece(piece, it["box"], rot, fn, z=kw.get("z", 0.0))
        if h is not None:
            if fn == "nightstand":
                table_lamp(x, y, rot, h)
            if fn == "tv_unit" and T["tv"]:              # the TV on top, against the wall behind the unit
                b, r = it["box"], math.radians(rot)
                back = ((b[3] - b[2]) if round(rot) % 180 == 0 else (b[1] - b[0])) / 2
                tv(x - (back - 0.2) * math.sin(r), y + (back - 0.2) * math.cos(r), rot, z=h + 0.4)
            return
        piece = None                                     # (an upload that failed: the built-in piece)
    if fn not in CALLS:                                  # decor of a theme no longer chosen
        return
    if piece and piece.startswith("@") and piece != "@contemporary" and fn in STYLED:
        kw["style"] = piece[1:]
    kw.pop("z", None)
    CALLS[fn](*it["args"], **kw)


def hang_light(piece, cx, cy):
    """a theme's ceiling light over (cx, cy): hung from the ceiling, its bottom no lower than 7.2 ft"""
    w, d, h = themes.LIBRARY[piece][1:4] if piece in themes.LIBRARY else (2.0, 2.0, 2.5)
    s = min(1.0, max(0.3, (H - 7.2) / h))
    place_piece(piece, (cx - w * s / 2, cx + w * s / 2, cy - d * s / 2, cy + d * s / 2), 0, "light", z=H - h * s)


CALLS = dict(bathtub=bathtub, round_rug=round_rug, model=model, bed=bed, nightstand=nightstand, wardrobe=wardrobe, desk=desk, wc2=wc2, vanity=vanity,
             shower2=lambda x, y, rot: shower2(x, y, rot), geyser=lambda x, y, rot: geyser(x, y, rot),
             kitchen_run=kitchen_run, chimney=chimney, wall_cab2=wall_cab2, fridge2=fridge2, washer2=washer2,
             puja_mandir=puja_mandir, sofa=sofa, coffee_table=coffee_table, rug=rug, tv_unit=tv_unit,
             dining_set=dining_set, car=car, plant=plant, outdoor_set=outdoor_set)
CALLS.update(light=lambda x, y, rot, z=0.0: ceiling_light(x, y, 0.7),          # (only the Themes page's preview row
             dining_chair=lambda x, y, rot, style=None: (plain_chair if style == "plain" else chair)(x, y, rot))   # has these)
STYLED = {"bed", "wardrobe", "sofa", "coffee_table", "dining_chair"}     # builders that take style= (dining_set: see build)
LIGHT_ROOMS = {"living", "dining", "bedroom", "study", "dress", "passage"}      # where a theme hangs its own light


# ------------------------------------------------------------------ the theme's colours on the built-in pieces
PAINT = dict(wood=("teak", "wall_accent"), cabinet=("laminate_w", "painted_wood"), fabric=("velvet", "velvet_head", "cushion", "linen_sofa"),
             curtain=("curtain",), rug=("rug", "rug_round"), accent=("jacquard", "throw", "quilt"))
for key, names in PAINT.items():
    if T["colours"].get(key):
        rgb = linear(T["colours"][key])
        for n in names:                     # made again in the theme's colour (and texture), keeping the weave or grain
            sp = dict(lib.SPEC[n], **({"tex": T["tex"][key]} if key in T.get("tex", {}) else {}))
            if sp["tex"] and sp["albedo"]:
                sp.update(grey=True, tint=tuple(min(1.0, c / 0.8) for c in rgb))     # (the grey photo averages 0.8)
            else:
                sp["color"] = rgb
            mat(n, **sp)


# ------------------------------------------------------------------ build each storey
COLLIDERS, META_FLOORS, LAMPS = [], [], []
by_floor = {}


def new_objects(before):
    return [o for o in bpy.data.objects if o not in before]


bboxes = [bbox_of([w[:4] for w in f["walls"]]) for f in floors]
stair_box_prev = None
for k, f in enumerate(floors):
    z = k * FFH
    set_level(z)
    before = set(bpy.data.objects)
    low_h = 5.0 if k == 0 else 3.5
    cuts, wins, door_list = [], [], []
    for o in f["openings"]:
        x0, x1, y0, y1 = o["rect"]
        s, hd = opening_heights(f, o)
        if o["axis"] == "x":
            c = (x0, x1, y0 - 0.06, y1 + 0.06, s, hd)
        else:
            c = (x0 - 0.06, x1 + 0.06, y0, y1, s, hd)
        cuts.append(c)
        if o["type"] == "window":
            wins.append((x0, x1, y0, y1, s, hd))
        else:
            door_list.append(o)
    walls_f = [list(w) for w in f["walls"]]
    # a wall standing in a doorway (a double line in the drawing) blocks the door: cut the door's path through it
    path = [(r[0] - 1.5, r[1] + 1.5, r[2] + 0.15, r[3] - 0.15, -1, 2) if o["axis"] == "y" else
            (r[0] + 0.15, r[1] - 0.15, r[2] - 1.5, r[3] + 1.5, -1, 2) for o in f["openings"] if o["type"] != "window" for r in [o["rect"]]]
    walls_f = [[*b[:4], w[4]] for w in walls_f for b in subtract_all([(*w[:4], 0, 1)], path)
               if b[1] - b[0] > 0.05 and b[3] - b[2] > 0.05]
    if f["stairs"]:
        fb = bbox_of([s["rect"] for s in f["stairs"]])
        ax = f["stairs"][0]["axis"]
        for w in walls_f:      # low walls in the stair band (mid wall, landing edges) stop where the flights stop
            cx, cy = (w[0] + w[1]) / 2, (w[2] + w[3]) / 2
            in_band = (fb[2] - 0.2 <= cy <= fb[3] + 0.2 and fb[0] - 6 <= cx <= fb[1] + 6) if ax == "x" else \
                      (fb[0] - 0.2 <= cx <= fb[1] + 0.2 and fb[2] - 6 <= cy <= fb[3] + 6)
            if w[4] and in_band:
                if ax == "x":
                    w[0], w[1] = max(w[0], fb[0]), min(w[1], fb[1])
                else:
                    w[2], w[3] = max(w[2], fb[2]), min(w[3], fb[3])
        walls_f = [w for w in walls_f if w[1] - w[0] > 0.05 and w[3] - w[2] > 0.05]
        # a mid wall drawn dashed comes in pieces: join low pieces on one line with small gaps
        merged = True
        while merged:
            merged = False
            for a in walls_f:
                for b in walls_f:
                    if a is b or not (a[4] and b[4]):
                        continue
                    if ax == "x" and abs(a[2] - b[2]) < 0.1 and abs(a[3] - b[3]) < 0.1 and -0.05 < b[0] - a[1] < 1.0:
                        a[1] = b[1]; walls_f.remove(b); merged = True; break
                    if ax == "y" and abs(a[0] - b[0]) < 0.1 and abs(a[1] - b[1]) < 0.1 and -0.05 < b[2] - a[3] < 1.0:
                        a[3] = b[3]; walls_f.remove(b); merged = True; break
                if merged:
                    break
    f["walls"] = walls_f
    wb = [(*w[:4], 0, (low_h if w[4] else H)) for w in f["walls"]]
    # detected openings are gaps between walls: fill the wall below the sill and above the head (lintel)
    for o, c in zip(f["openings"], cuts):
        r = o["rect"]
        touching = [w for w in f["walls"] if w[0] <= r[1] + 0.3 and r[0] <= w[1] + 0.3 and w[2] <= r[3] + 0.3 and r[2] <= w[3] + 0.3]
        top = H if any(not w[4] for w in touching) or not touching else low_h
        if c[4] > 0:
            wb.append((*r, 0, c[4]))
        if c[5] < top:
            wb.append((*r, c[5], top))
    wb = disjoint(subtract_all(wb, cuts))
    mesh_from_boxes(f"walls_{k}", [(*b, "wall") for b in wb])
    parts = window_parts(wins)
    mesh_from_boxes(f"window_frames_{k}", [b for b in parts if b[6] == "frame"], bevel=0.005)
    mesh_from_boxes(f"glass_{k}", [b for b in parts if b[6] == "glass"])
    # door frames only: leaves of neighbouring doors swing into each other and hide side doors
    frames = []
    for o in door_list:
        x0, x1, y0, y1 = o["rect"]
        t = 0.25
        if o["axis"] == "x":
            frames += [(x0, x0 + t, y0, y1, 0, 7, "teak"), (x1 - t, x1, y0, y1, 0, 7, "teak"), (x0, x1, y0, y1, 7 - t, 7, "teak")]
        else:
            frames += [(x0, x1, y0, y0 + t, 0, 7, "teak"), (x0, x1, y1 - t, y1, 0, 7, "teak"), (x0, x1, y0, y1, 7 - t, 7, "teak")]
    mesh_from_boxes(f"door_frames_{k}", frames, bevel=0.004)
    # floors per zone (none over the stairwell coming up from below)
    fl = []
    well = [(*stair_box_prev, -9, 99)] if stair_box_prev else []
    for i, zn in enumerate(f["rooms"]):
        m = zn.get("floor") or T["floors"].get(zn["type"]) or FLOOR_MAT.get(zn["type"], "tile")   # review page, theme, type
        if m in FINISHES:      # the room's own copy, so the walkthrough can change this floor alone (it finds it by name)
            MATS[f"floor_{k}_{i}"] = MATS[m].copy()
            MATS[f"floor_{k}_{i}"].name = f"floor_{k}_{i}"
            MATS[f"floor_{k}_{i}"]["finish"], m = m, f"floor_{k}_{i}"
        fl += [(*b[:4], -0.02, 0.0, m) for r in zn["rects"] for b in subtract_all([(*r, -0.02, 0.0)], well)]
    mesh_from_boxes(f"floor_{k}", fl)
    # wall tiles to TILE_H (7 ft) in toilets
    # (the room's cells stop a little short of the wall face, so door holes are widened across for the tiles,
    # and edges shared by two slices of the same room are not walls)
    tiles = []
    door_holes = [(c[0] - 0.6, c[1] + 0.6, c[2], c[3], c[4], c[5]) if o["axis"] == "y" else
                  (c[0], c[1], c[2] - 0.6, c[3] + 0.6, c[4], c[5]) for o, c in zip(f["openings"], cuts)]
    for zn in f["rooms"]:
        if zn["type"] != "toilet":
            continue
        for r in zn["rects"]:
            x0, x1, y0, y1 = r
            tt = 0.03
            own = [(q[0] - 0.05, q[1] + 0.05, q[2] - 0.05, q[3] + 0.05, -1, 99) for q in zn["rects"] if q is not r]
            tiles += subtract_all([(x0, x1, y0, y0 + tt, 0, TILE_H), (x0, x1, y1 - tt, y1, 0, TILE_H),
                                   (x0, x0 + tt, y0, y1, 0, TILE_H), (x1 - tt, x1, y0, y1, 0, TILE_H)], own)
    if tiles:
        mesh_from_boxes(f"toilet_tiles_{k}", [(*b, "walltile") for b in disjoint(subtract_all(tiles, door_holes))])
    # slab under this storey (k >= 1): the plan outline minus open-to-sky zones and the stairwell below
    bb = bboxes[k]
    holes = [(*r, -9, 99) for zn in f["rooms"] if zn["type"] in OPEN_SKY for r in zn["rects"]]
    if k == 0:
        mesh_from_boxes("plinth", [(bb[0] - 0.2, bb[1] + 0.2, bb[2] - 0.2, bb[3] + 0.2, -0.6, -0.02, "concrete")])
    else:
        prev = floors[k - 1]
        holes += [(*r, -9, 99) for zn in prev["rooms"] if zn["type"] in OPEN_SKY for r in zn["rects"]]
        sb = stair_box_prev
        if sb:
            holes.append((*sb, -9, 99))
        mesh_from_boxes(f"slab_{k}", [(*b[:4], -SLAB, -0.02, "ceiling") for b in boxes_minus((*bb, -SLAB, -0.02), holes)])
    # stairs rising from this storey
    sboxes, smeta = stair_parts(f, FFH)
    if sboxes:
        mesh_from_boxes(f"stairs_{k}", sboxes)
        stair_box_prev = bbox_of([b[:4] for b in sboxes])
        stair_top = [q for q in smeta if not q.get("landing")][-1]
    else:
        stair_box_prev = None
    items = furnish.floor_items(plan, f)
    for it in items:
        try:
            build(it)
        except Exception as e:     # one bad item must not stop the build
            print("ITEM FAILED", it["fn"], e, flush=True)
    if items:
        curtains(f, items)
    # lamps (emissive panel + area light for the bake) in roofed rooms
    for zn in f["rooms"]:
        if zn["type"] not in furnish.INDOOR and zn["type"] not in ("balcony", "parking", "stair"):
            continue
        x0, x1, y0, y1 = furnish.max_rect(zn["rects"]) or max(zn["rects"], key=lambda r: (r[1] - r[0]) * (r[3] - r[2]))
        if (x1 - x0) * (y1 - y0) < 6:
            continue
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if themes.has(T, "light") and zn["type"] in LIGHT_ROOMS and (x1 - x0) * (y1 - y0) >= 40:
            hang_light(T["slots"]["light"], cx, cy)
        else:
            ceiling_light(cx, cy, 0.7)
        LAMPS.append((cx, cy, z + H - 0.25, (x1 - x0) * (y1 - y0), zn["type"]))
    by_floor[k] = new_objects(before)
    # walker data (metres): full-height and low walls block, openings do not
    F_ = lib.F
    m = lambda r: [round(v * F_, 3) for v in r[:4]]
    META_FLOORS.append(dict(
        name=f.get("name", f"Floor {k}"), z=round(z * F_, 3), height=round(H * F_, 3),
        colliders=[m(b) for b in subtract_all([(*w[:4], 0, 1) for w in f["walls"]],
                                              [(c[0], c[1], c[2], c[3], 0, 1) for c in cuts if c[4] < 1])],
        windows=[m(c) for c in cuts if c[4] >= 1],     # gaps between the walls too, but with glass: they block like walls
        rooms=[dict(label=zn.get("label") or zn["type"].title(), type=zn["type"], rects=[m(r) for r in zn["rects"]], i=i,
                    **({"floor": MATS[f"floor_{k}_{i}"]["finish"]} if f"floor_{k}_{i}" in MATS else {}))
               for i, zn in enumerate(f["rooms"]) if zn["type"] not in ("duct",)],
        stairs=[dict(s, rect=m(s["rect"]), z0=round((z + s["z0"]) * F_, 3), z1=round((z + s["z1"]) * F_, 3),
                     **({"start": round(s["start"] * F_, 3)} if "start" in s else {})) for s in smeta],
    ))
    progress(5 + 25 * (k + 1) / NF, f"built {f.get('name', k)}")

# ------------------------------------------------------------------ roof + parapet + stair cabin (mumty)
top = NF * FFH
set_level(top)
before = set(bpy.data.objects)
bb = bboxes[-1]
holes = [(*r, -9, 99) for zn in floors[-1]["rooms"] if zn["type"] in OPEN_SKY for r in zn["rects"]]
# the slab is plaster underneath (the top storey's ceiling) and tiled on top (the terrace); open over the stairs
well = [(*stair_box_prev, -9, 99)] if stair_box_prev else []
mesh_from_boxes("roof", [(*b[:4], z0, z1, m) for b in boxes_minus((*bb, -SLAB, 0.0), holes + well)
                         for z0, z1, m in ((-SLAB, -0.04, "ceiling"), (-0.04, 0.0, "terrace"))])
t = 0.33
parapet = disjoint(subtract_all([      # (none along open courtyards)
    (bb[0], bb[1], bb[2], bb[2] + t, 0, 3.5), (bb[0], bb[1], bb[3] - t, bb[3], 0, 3.5),
    (bb[0], bb[0] + t, bb[2], bb[3], 0, 3.5), (bb[1] - t, bb[1], bb[2], bb[3], 0, 3.5)],
    [(h[0] - t, h[1] + t, h[2] - t, h[3] + t, -9, 99) for h in holes]
    # (none where the stair cabin's own wall stands: the two faces in one place bake black)
    + ([(stair_box_prev[0] - t, stair_box_prev[1] + t, stair_box_prev[2] - t, stair_box_prev[3] + t, -9, 99)] if stair_box_prev else [])))
mesh_from_boxes("parapet", [(*b, "exterior") for b in parapet])
roof_block = parapet + holes          # walker on the terrace: the parapet, the cabin and the courtyards stop you
if stair_box_prev:   # the top storey's stairs reach the roof: a small cabin over them with a door
    x0, x1, y0, y1 = stair_box_prev
    walls_m = disjoint([(x0 - t, x1 + t, y0 - t, y0, 0, 8), (x0 - t, x1 + t, y1, y1 + t, 0, 8),
                        (x0 - t, x0, y0, y1, 0, 8), (x1, x1 + t, y0, y1, 0, 8)])
    # the door where the last flight comes up, so you walk straight out onto the roof
    q = stair_top
    end = q["start"] + q["dir"] * ((q["rect"][1] - q["rect"][0]) if q["axis"] == "x" else (q["rect"][3] - q["rect"][2]))
    door = (end - 1, end + 1, *q["rect"][2:], -1, 7) if q["axis"] == "x" else (*q["rect"][:2], end - 1, end + 1, -1, 7)
    ax = 0 if q["axis"] == "x" else 2
    if not bb[ax] + t < end + q["dir"] * 1.5 < bb[ax + 1] - t:      # it would open over the roof's edge: a side door
        cx = (x0 + x1) / 2
        door = (cx - 1.5, cx + 1.5, y1 - 1, y1 + 1, -1, 7)
    walls_m = subtract_all(walls_m, [door])
    roof_block += [b for b in walls_m if b[4] < 1]       # (not the lintel over the door)
    mesh_from_boxes("mumty", [(*b, "exterior") for b in walls_m] + [(x0 - t, x1 + t, y0 - t, y1 + t, 8, 8.5, "slab")])
by_floor[NF] = new_objects(before)

# ------------------------------------------------------------------ site: ground, road, trees, lamps
set_level(0)
before = set(bpy.data.objects)
X0, X1 = min(b[0] for b in bboxes), max(b[1] for b in bboxes)
Y0, Y1 = min(b[2] for b in bboxes), max(b[3] for b in bboxes)
mesh_from_boxes("ground", [(X0 - 60, X1 + 60, Y0 - 12, Y1 + 60, -0.65, -0.62, "turf")])
mesh_from_boxes("road", [(X0 - 60, X1 + 60, Y0 - 34, Y0 - 12, -0.62, -0.6, "asphalt"),
                         (X0 - 60, X1 + 60, Y0 - 12, Y0 - 6, -0.62, -0.45, "footpath")])
mesh_from_boxes("apron", [(X0 - 0.2, X1 + 0.2, Y0 - 6, Y0 - 0.2, -0.62, -0.58, "pavers")])
site = new_objects(before)
for k, (tx, ty, sz) in enumerate(((X0 - 16, Y0 - 8.5, 1.0), (X1 + 16, Y0 - 8.5, 0.85), (X0 - 20, Y1 - 10, 1.2),
                                  (X1 + 22, Y1 - 4, 1.0), ((X0 + X1) / 2 + 20, Y0 - 40, 1.1), ((X0 + X1) / 2 - 25, Y0 - 42, 0.9))):
    tree(tx, ty, sz, seed=k + 1)
place("street_lamp_01", (X0 + X1) / 2 - 12, Y0 - 9.5, 90, collide=False)
trees = [o for o in new_objects(before) if o not in site]
progress(32, "lighting")

# ------------------------------------------------------------------ lights + world
world = bpy.data.worlds.new("sky")
scene.world = world
world.use_nodes = True
wn = world.node_tree
env = wn.nodes.new("ShaderNodeTexEnvironment")
env.image = bpy.data.images.load(os.path.join(ASSETS, "hdri", "sky.hdr"))
wn.links.new(env.outputs["Color"], wn.nodes["Background"].inputs["Color"])
wn.nodes["Background"].inputs["Strength"].default_value = 1.0
sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
sun.data.energy = 4.0
sun.data.angle = math.radians(1.5)
sun.rotation_euler = (math.radians(52), 0, math.radians(-28))
collection("lights").objects.link(sun)
for cx, cy, zz, a, typ in LAMPS:
    L = bpy.data.lights.new("lamp", "AREA")
    L.energy = (14 if typ in furnish.INDOOR else 8) * a * lib.F * lib.F
    L.size, L.shape = 0.6, "SQUARE"
    L.color = (1.0, 0.9, 0.78)
    o = bpy.data.objects.new("lamp", L)
    o.location = (cx * lib.F, cy * lib.F, zz * lib.F)
    collection("lights").objects.link(o)

bpy.ops.wm.save_as_mainfile(filepath=os.path.join(JOB, "house.blend"))
progress(35, "model built")

# ------------------------------------------------------------------ bake + export
import bake  # noqa: E402

# imported models (scans, uploads) get a light map of their own per storey: their many small faces crowd the walls'
# map (blurry walls) and can make its unwrap fail. Baked first: joining keeps their world place before their parents go.
model_meshes = {o.data for objs in [*lib.PROTO.values(), *UPLOADS.values()] if objs for o in objs if o.type == "MESH"}
groups = {}
for k, objs in by_floor.items():
    models = [o for o in objs if o.type == "MESH" and o.data in model_meshes]
    if models:
        groups[f"level_{k}_models"] = models
    groups[f"level_{k}"] = [o for o in objs if o not in models]
groups["site"] = site
res = bake.bake_and_export(groups, unbaked=trees, out=JOB, quality=QUALITY, do_bake=BAKE, progress=progress)
# the floor textures the walkthrough's Finishes panel can lay (tile = metres per repeat, as the UVs were made)
os.makedirs(os.path.join(JOB, "finishes"), exist_ok=True)
finishes = {}
for n in FINISHES:
    shutil.copy(os.path.join(ASSETS, "textures", MATS[n]["tex"], "diff.jpg"), os.path.join(JOB, "finishes", n + ".jpg"))
    finishes[n] = dict(file=f"finishes/{n}.jpg", tile=MATS[n]["tile"])
meta = dict(version=1, floors=META_FLOORS, roof_z=round(top * lib.F, 3), eye=1.6,
            roof=dict(colliders=[[round(v * lib.F, 3) for v in b[:4]] for b in roof_block]),
            bounds=[round(v * lib.F, 3) for v in (X0, X1, Y0, Y1)], finishes=finishes, **res)
with open(os.path.join(JOB, "meta.json"), "w") as fh:
    json.dump(meta, fh)
progress(100, "done")
print("GEN OK", flush=True)
os._exit(0)
