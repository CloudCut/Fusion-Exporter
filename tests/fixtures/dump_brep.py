"""Build the two-sided test plates with OpenCASCADE and dump their B-rep.

Runs inside the STEP Converter container (pythonocc):
    docker cp dump_brep.py step-converter-dev:/tmp/ && \
    docker exec step-converter-dev python /tmp/dump_brep.py /tmp/plates.json

Every plate is 200 x 100 x 18 mm, z 0..18. "top" pockets open at z=18,
"bot" pockets at z=0. The dump is CAD-neutral (mm, OCC conventions); the
Fusion and SketchUp test harnesses turn it into their own mock objects.
Also writes /tmp/plates.step (the plates side by side, 150 mm apart in Y).
"""
import json
import math
import sys

from OCC.Core.BRep import BRep_Builder
from OCC.Core.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCC.Core.BRepGProp import brepgprop
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder
from OCC.Core.BRepTools import BRepTools_WireExplorer, breptools
from OCC.Core.GeomAbs import GeomAbs_Circle, GeomAbs_Line, GeomAbs_Plane
from OCC.Core.GProp import GProp_GProps
from OCC.Core.Interface import Interface_Static
from OCC.Core.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCC.Core.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCC.Core.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID, TopAbs_WIRE
from OCC.Core.TopExp import TopExp_Explorer, topexp
from OCC.Core.TopoDS import TopoDS_Compound, topods
from OCC.Core.TopTools import TopTools_IndexedMapOfShape
from OCC.Core.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec


def box(x, y, z, dx, dy, dz):
    return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), dx, dy, dz).Shape()


def top(x, y, w, h, depth):
    return box(x, y, 18 - depth, w, h, depth)


def bot(x, y, w, h, depth):
    return box(x, y, 0, w, h, depth)


def cyl(x, y, z, r, h):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, z), gp_Dir(0, 0, 1)), r, h).Shape()


HOLE = cyl(100, 85, -1, 4, 20)


def slot(x0, x1, y, r, z, h):
    """A stadium (rounded-end slot) from x0 to x1 along y, radius r."""
    s = BRepAlgoAPI_Fuse(box(x0, y - r, z, x1 - x0, 2 * r, h), cyl(x0, y, z, r, h)).Shape()
    s = BRepAlgoAPI_Fuse(s, cyl(x1, y, z, r, h)).Shape()
    # one floor face, as a single sketch cut would make
    unify = ShapeUpgrade_UnifySameDomain(s, True, True, False)
    unify.Build()
    return unify.Shape()


def plate(*cuts):
    s = box(0, 0, 0, 200, 100, 18)
    for c in cuts:
        s = BRepAlgoAPI_Cut(s, c).Shape()
    return topods.Solid(TopExp_Explorer(s, TopAbs_SOLID).Current())


def moved(solid, trsf):
    return topods.Solid(BRepBuilderAPI_Transform(solid, trsf, True).Shape())


def rotated(solid, axis_dir, degrees):
    t = gp_Trsf()
    t.SetRotation(gp_Ax1(gp_Pnt(100, 50, 9), gp_Dir(*axis_dir)), math.radians(degrees))
    return moved(solid, t)


one_sided = plate(top(10, 10, 60, 60, 8), HOLE)

PLATES = {
    # The four plates in "Two sided test.step", in its order.
    'tie_hole': plate(top(10, 10, 60, 60, 8), bot(120, 10, 60, 60, 5), HOLE),
    'flips': plate(top(10, 10, 60, 60, 8), bot(120, 10, 30, 30, 5), bot(160, 10, 30, 30, 3)),
    'dado': plate(top(10, 10, 30, 30, 8), top(50, 10, 30, 30, 8), bot(100, -1, 19, 102, 6)),
    'one_sided': one_sided,
    # More cases.
    'one_sided_upside_down': rotated(one_sided, (1, 0, 0), 180),
    'one_sided_standing': rotated(one_sided, (1, 0, 0), 90),
    'one_sided_standing_back': rotated(one_sided, (1, 0, 0), -90),
    'two_top_one_bottom': plate(top(10, 10, 30, 30, 8), top(50, 10, 30, 30, 6), bot(120, 10, 60, 60, 5)),
    'rabbet': plate(top(10, 10, 30, 30, 8), top(50, 10, 30, 30, 8), bot(-1, -1, 202, 12, 9)),
    'hole_in_underside_pocket': plate(top(10, 10, 30, 30, 8), top(50, 10, 30, 30, 8),
                                      cyl(150, 50, -1, 15, 6), cyl(150, 50, -1, 5, 20)),
    'stepped_dado': plate(top(10, 10, 20, 20, 8), top(40, 10, 20, 20, 8), top(10, 60, 20, 20, 8),
                          bot(100, -1, 19, 102, 6), bot(100, 40, 10, 20, 10)),
    'round_both': plate(cyl(50, 50, 10, 20, 10), cyl(40, 20, 10, 5, 10), cyl(150, 50, -1, 20, 7)),
    'rounded_underside': plate(top(10, 10, 30, 30, 8), top(50, 10, 30, 30, 8),
                               slot(120, 170, 50, 15, -1, 6)),
    'sloped_underside': plate(top(10, 10, 30, 30, 8), top(50, 10, 30, 30, 8),
                              BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(150, 50, -0.001), gp_Dir(0, 0, 1)),
                                                   25, 15, 6.001).Shape()),
}


def vec(p):
    return [round(p.X(), 9), round(p.Y(), 9), round(p.Z(), 9)]


def dump(solid):
    edge_map = TopTools_IndexedMapOfShape()
    topexp.MapShapes(solid, TopAbs_EDGE, edge_map)
    edges = {}
    for i in range(1, edge_map.Size() + 1):
        e = topods.Edge(edge_map.FindKey(i))
        c = BRepAdaptor_Curve(e)
        f, l = c.FirstParameter(), c.LastParameter()
        d = {'start': vec(c.Value(f)), 'end': vec(c.Value(l))}
        t = c.GetType()
        if t == GeomAbs_Line:
            d['type'] = 'line'
        elif t == GeomAbs_Circle:
            circ = c.Circle()
            closed = abs((l - f) - 2 * math.pi) < 1e-9
            d['type'] = 'circle' if closed else 'arc'
            d['center'] = vec(circ.Location())
            d['radius'] = circ.Radius()
            a = circ.Axis().Direction()
            d['normal'] = [a.X(), a.Y(), a.Z()]
            # OCC circles run CCW about their axis from f to l
            d['start_angle'] = f
            d['end_angle'] = l
            x = circ.XAxis().Direction()
            d['xaxis'] = [x.X(), x.Y(), x.Z()]
        else:
            d['type'] = 'other'
        edges[i] = d

    faces = []
    exp = TopExp_Explorer(solid, TopAbs_FACE)
    while exp.More():
        face = topods.Face(exp.Current())
        exp.Next()
        s = BRepAdaptor_Surface(face)
        props = GProp_GProps()
        brepgprop.SurfaceProperties(face, props)
        fd = {'reversed': face.Orientation() == TopAbs_REVERSED, 'area': props.Mass()}
        if s.GetType() == GeomAbs_Plane:
            pl = s.Plane()
            fd['surface'] = 'plane'
            fd['normal'] = vec(pl.Axis().Direction())
            fd['origin'] = vec(pl.Location())
        else:
            fd['surface'] = 'other'
        outer = breptools.OuterWire(face)
        loops = []
        wexp = TopExp_Explorer(face, TopAbs_WIRE)
        while wexp.More():
            wire = topods.Wire(wexp.Current())
            wexp.Next()
            coedges = []
            we = BRepTools_WireExplorer(wire, face)
            while we.More():
                e = we.Current()
                coedges.append({'edge': edge_map.FindIndex(e),
                                'opposed': we.Orientation() == TopAbs_REVERSED})
                we.Next()
            loops.append({'outer': wire.IsSame(outer), 'coedges': coedges})
        fd['loops'] = loops
        faces.append(fd)
    return {'faces': faces, 'edges': edges}


if __name__ == '__main__':
    out = {name: dump(s) for name, s in PLATES.items()}
    with open(sys.argv[1] if len(sys.argv) > 1 else '/tmp/plates.json', 'w') as fh:
        json.dump(out, fh)

    b = BRep_Builder()
    comp = TopoDS_Compound()
    b.MakeCompound(comp)
    for i, s in enumerate(PLATES.values()):
        t = gp_Trsf()
        t.SetTranslation(gp_Vec(0, i * 150, 0))
        b.Add(comp, BRepBuilderAPI_Transform(s, t, True).Shape())
    w = STEPControl_Writer()
    Interface_Static.SetCVal('write.step.schema', 'AP214')
    w.Transfer(comp, STEPControl_AsIs)
    w.Write('/tmp/plates.step')
