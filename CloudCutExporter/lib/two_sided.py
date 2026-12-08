"""Parts with pockets on both faces: which face goes up, and the outline.

Pure Python (no Fusion imports) so the rules can be tested outside Fusion:
    python3 -m unittest discover -s tests

The rule, shared by every CloudCut exporter (see the STEP Converter's
analyzer.py):

- The face with more pockets (pocket floor faces) faces up toward the
  machine. On a tie the face with more pocket floor area wins; on a full tie
  the high side (the side the sheet normal points to) stays up.
- Pockets that open from the other face (the underside, on the bed) are not
  cut at all, so no pocket is ever cut from the wrong side or at the wrong
  depth. The part is still exported, with a warning saying so.
- The outline and through-holes come from the part's footprint seen from the
  bed: the bed faces plus the underside pocket floors, merged. An underside
  pocket's opening in the bed face is then not a hole, and an underside dado
  or rabbet that reaches the edge doesn't notch or split the outline.

Segments are 2D tuples in the exporter's projected coordinates:
    ('line', p0, p1)
    ('arc', p0, p1, center, radius, clockwise, large_arc)
    ('circle', center, radius)
where an arc's clockwise flag is the SVG sweep flag: True when the angle
atan2(y - cy, x - cx) increases from p0 to p1.
"""

import math

UNDERSIDE = 'underside'
SLOPED_TWO_SIDED = "Has sloped walls and pockets on both faces, so it can't be cut from a sheet"

_TWO_PI = 2.0 * math.pi


class FootprintError(Exception):
    """The footprint seen from the bed couldn't be traced as one clean region."""


# ---------------------------------------------------------------------------
# Which face goes up
# ---------------------------------------------------------------------------

def split_pockets_by_side(pockets, sheet_normal, outward_normal):
    """Split pocket floors into those that open toward the high side and the low.

    A pocket floor's outward normal points out of the material, into the
    pocket: toward the face the pocket opens from. outward_normal(pocket)
    returns it as an (x, y, z) tuple.
    """
    toward_high, toward_low = [], []
    for pocket in pockets:
        n = outward_normal(pocket)
        dot = n[0] * sheet_normal[0] + n[1] * sheet_normal[1] + n[2] * sheet_normal[2]
        (toward_high if dot > 0 else toward_low).append(pocket)
    return toward_high, toward_low


def machining_top_is_high(high_count, high_area, low_count, low_area):
    """True when the high side faces up: more pockets, then more pocket area."""
    if high_count != low_count:
        return high_count > low_count
    return high_area >= low_area


def underside_warning(count):
    """The warning for a part whose `count` underside pockets won't be cut."""
    return {
        'code': UNDERSIDE,
        'message': "Has pockets on both faces. It's laid with the busier face up, "
                   "so the {} {} on the underside won't be cut.".format(
                       count, 'pocket' if count == 1 else 'pockets'),
    }


# ---------------------------------------------------------------------------
# Footprint seen from the bed
# ---------------------------------------------------------------------------

def footprint_loops(tiles, tol):
    """Merge faces seen from the bed into one region: [outer, hole, hole...].

    tiles: one entry per face (bed faces and underside pocket floors), each a
    list of (is_outer, [segment, ...]) loops, all projected onto the same 2D
    frame. Seen from below, these faces cover the part's footprint without
    overlapping, so a boundary two of them share (an underside pocket's wall
    seen end-on) is inside the region and cancels out. What's left is the
    outline and the real through-holes.

    Raises FootprintError when the result isn't one clean region: walls that
    aren't square to the sheet leave the faces' edges unmatched, which shows
    up as an area that doesn't add up.
    """
    reg = _Registry(tol)
    pieces = []
    for tile in tiles:
        for _is_outer, segments in tile:
            for seg in segments:
                piece = _to_piece(seg)
                if piece is not None:
                    pieces.append(piece)
    for p in pieces:
        if p[0] != 'C':
            reg.add(p[1])
            reg.add(p[2])

    split = []
    for p in pieces:
        split.extend(_split_piece(p, reg.points, tol))

    remaining = _cancel_shared(split, reg, tol)
    loops = _chain(remaining, reg)
    loops = [_merge_collinear(loop, tol) for loop in loops]
    if not loops:
        raise FootprintError('nothing left after merging')

    areas = [abs(loop_area(loop)) for loop in loops]
    order = sorted(range(len(loops)), key=lambda i: -areas[i])
    loops = [loops[i] for i in order]
    areas = [areas[i] for i in order]
    region = areas[0] - sum(areas[1:])

    expected = 0.0
    for tile in tiles:
        for is_outer, segments in tile:
            a = abs(loop_area(segments))
            expected += a if is_outer else -a
    if abs(region - expected) > 1e-6 * max(expected, 1.0) + tol * tol * 100:
        raise FootprintError('footprint area {:.6f} != faces {:.6f}'.format(region, expected))
    return loops


def loop_area(segments):
    """Signed area enclosed by a closed loop of segments (arcs included)."""
    if len(segments) == 1 and segments[0][0] == 'circle':
        return math.pi * segments[0][2] ** 2
    area = 0.0
    for seg in segments:
        p0, p1 = seg[1], seg[2]
        area += (p0[0] * p1[1] - p1[0] * p0[1]) / 2.0
        if seg[0] == 'arc':
            sweep = _arc_sweep(seg)
            r = seg[4]
            area += r * r / 2.0 * (sweep - math.sin(sweep))
        elif seg[0] == 'circle':
            area += math.pi * seg[2] ** 2
    return area


def is_full_circle(segments):
    """A loop that is one circle, or two arcs of the same circle."""
    if len(segments) == 1 and segments[0][0] == 'circle':
        return True
    if len(segments) == 2 and all(s[0] == 'arc' for s in segments):
        a, b = segments
        return (abs(a[4] - b[4]) < 1e-6
                and math.hypot(a[3][0] - b[3][0], a[3][1] - b[3][1]) < 1e-6)
    return False


# --- pieces ---------------------------------------------------------------
# ('L', a, b)
# ('A', a, b, center, radius, start_angle, sweep)   sweep signed, != 0
# ('C', center, radius)

def _arc_sweep(seg):
    """Signed sweep of an ('arc', ...) segment; positive when clockwise."""
    _, p0, p1, c, _r, cw, large = seg
    a0 = math.atan2(p0[1] - c[1], p0[0] - c[0])
    a1 = math.atan2(p1[1] - c[1], p1[0] - c[0])
    s = a1 - a0
    if cw:
        while s <= 0:
            s += _TWO_PI
    else:
        while s >= 0:
            s -= _TWO_PI
    # Endpoints that coincide (or nearly) leave the sweep ambiguous between
    # ~0 and ~2 pi: the large-arc flag settles it.
    if large and abs(s) < math.pi:
        s += _TWO_PI if cw else -_TWO_PI
    elif not large and abs(s) > math.pi + 1e-9 and abs(abs(s) - _TWO_PI) < 1e-9:
        s = 0.0
    return s


def _to_piece(seg):
    kind = seg[0]
    if kind == 'line':
        return ('L', tuple(seg[1]), tuple(seg[2]))
    if kind == 'arc':
        sweep = _arc_sweep(seg)
        if sweep == 0.0:
            return None
        c = tuple(seg[3])
        a0 = math.atan2(seg[1][1] - c[1], seg[1][0] - c[0])
        return ('A', tuple(seg[1]), tuple(seg[2]), c, seg[4], a0, sweep)
    if kind == 'circle':
        return ('C', tuple(seg[1]), seg[2])
    raise ValueError('unknown segment kind: {}'.format(kind))


def _arc_point(c, r, angle):
    return (c[0] + r * math.cos(angle), c[1] + r * math.sin(angle))


def _split_piece(p, points, tol):
    """Split a piece at every registered vertex lying inside it."""
    kind = p[0]
    if kind == 'L':
        a, b = p[1], p[2]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length < tol:
            return []
        ts = []
        for q in points:
            t = ((q[0] - a[0]) * dx + (q[1] - a[1]) * dy) / length
            if t <= tol or t >= length - tol:
                continue
            off = abs((q[0] - a[0]) * dy - (q[1] - a[1]) * dx) / length
            if off < tol:
                ts.append((t, q))
        if not ts:
            return [p]
        ts.sort()
        out, prev = [], a
        for _t, q in ts:
            out.append(('L', prev, q))
            prev = q
        out.append(('L', prev, b))
        return out

    if kind == 'C':
        c, r = p[1], p[2]
        on = [q for q in points if abs(math.hypot(q[0] - c[0], q[1] - c[1]) - r) < tol]
        if not on:
            return [p]
        # A vertex sits on the circle: treat it as a full arc from there.
        q0 = on[0]
        a0 = math.atan2(q0[1] - c[1], q0[0] - c[0])
        p = ('A', q0, q0, c, r, a0, _TWO_PI)

    a, b, c, r, a0, sweep = p[1], p[2], p[3], p[4], p[5], p[6]
    sign = 1.0 if sweep > 0 else -1.0
    span = abs(sweep)
    angle_tol = tol / max(r, tol)
    cuts = []
    for q in points:
        if abs(math.hypot(q[0] - c[0], q[1] - c[1]) - r) >= tol:
            continue
        t = (sign * (math.atan2(q[1] - c[1], q[0] - c[0]) - a0)) % _TWO_PI
        if angle_tol < t < span - angle_tol:
            cuts.append((t, q))
    if not cuts:
        return [p]
    cuts.sort()
    out, prev_t, prev_q = [], 0.0, a
    for t, q in cuts:
        out.append(('A', prev_q, q, c, r, a0 + sign * prev_t, sign * (t - prev_t)))
        prev_t, prev_q = t, q
    out.append(('A', prev_q, b, c, r, a0 + sign * prev_t, sign * (span - prev_t)))
    return out


class _Registry:
    """Points snapped together within a tolerance, by id."""

    def __init__(self, tol):
        self.tol = tol
        self.points = []
        self._grid = {}

    def _cell(self, p):
        return (int(math.floor(p[0] / self.tol)), int(math.floor(p[1] / self.tol)))

    def find(self, p):
        cx, cy = self._cell(p)
        for i in (cx - 1, cx, cx + 1):
            for j in (cy - 1, cy, cy + 1):
                for idx in self._grid.get((i, j), ()):
                    q = self.points[idx]
                    if math.hypot(q[0] - p[0], q[1] - p[1]) < self.tol:
                        return idx
        return None

    def add(self, p):
        idx = self.find(p)
        if idx is None:
            idx = len(self.points)
            self.points.append(p)
            self._grid.setdefault(self._cell(p), []).append(idx)
        return idx


def _cancel_shared(pieces, reg, tol):
    """Drop every boundary that appears twice: it's inside the region."""
    mids = _Registry(tol)
    centers = _Registry(tol)
    groups = {}
    order = []
    for p in pieces:
        if p[0] == 'L':
            i, j = reg.add(p[1]), reg.add(p[2])
            key = ('L', min(i, j), max(i, j))
        elif p[0] == 'A':
            i, j = reg.add(p[1]), reg.add(p[2])
            mid = _arc_point(p[3], p[4], p[5] + p[6] / 2.0)
            key = ('A', min(i, j), max(i, j), mids.add(mid))
        else:
            key = ('C', centers.add(p[1]), int(round(p[2] / tol)))
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(p)
    remaining = []
    for key in order:
        group = groups[key]
        if len(group) % 2:
            remaining.append(group[0])
    return remaining


def _piece_segment(p, forward):
    if p[0] == 'C':
        return ('circle', p[1], p[2])
    a, b = (p[1], p[2]) if forward else (p[2], p[1])
    if p[0] == 'L':
        return ('line', a, b)
    sweep = p[6] if forward else -p[6]
    return ('arc', a, b, p[3], p[4], sweep > 0, abs(sweep) > math.pi)


def _chain(pieces, reg):
    """Join the remaining pieces end to end into closed loops."""
    loops = []
    ends = []
    at = {}
    for idx, p in enumerate(pieces):
        if p[0] == 'C':
            loops.append([_piece_segment(p, True)])
            ends.append(None)
            continue
        i, j = reg.find(p[1]), reg.find(p[2])
        ends.append((i, j))
        at.setdefault(i, []).append(idx)
        at.setdefault(j, []).append(idx)
    for vertex, incident in at.items():
        # a piece whose both ends are this vertex counts twice, as it should
        if len(incident) % 2:
            raise FootprintError('open boundary at vertex {}'.format(vertex))

    used = [ends[k] is None for k in range(len(pieces))]
    for start in range(len(pieces)):
        if used[start]:
            continue
        used[start] = True
        i, j = ends[start]
        loop = [_piece_segment(pieces[start], True)]
        first, current = i, j
        while current != first:
            nxt = None
            for k in at[current]:
                if not used[k]:
                    nxt = k
                    break
            if nxt is None:
                raise FootprintError('boundary does not close')
            used[nxt] = True
            ki, kj = ends[nxt]
            forward = ki == current
            loop.append(_piece_segment(pieces[nxt], forward))
            current = kj if forward else ki
        loops.append(loop)
    return loops


def _merge_collinear(loop, tol):
    """Join consecutive straight segments that continue in one line."""
    if len(loop) < 2:
        return loop

    def joinable(s, t):
        if s[0] != 'line' or t[0] != 'line':
            return False
        (ax, ay), (bx, by), (cx, cy) = s[1], s[2], t[2]
        ux, uy = bx - ax, by - ay
        vx, vy = cx - bx, cy - by
        lu, lv = math.hypot(ux, uy), math.hypot(vx, vy)
        if lu < tol or lv < tol:
            return True
        if ux * vx + uy * vy <= 0:
            return False
        return abs(ux * vy - uy * vx) / (lu + lv) < tol

    out = []
    for seg in loop:
        if out and joinable(out[-1], seg):
            out[-1] = ('line', out[-1][1], seg[2])
        else:
            out.append(seg)
    while len(out) > 2 and joinable(out[-1], out[0]):
        out[0] = ('line', out[-1][1], out[0][2])
        out.pop()
    return out
