"""A stand-in for the Fusion API, just enough to run the geometry extractor.

Installs fake `adsk`, `adsk.core` and `adsk.fusion` modules, then builds
BRepBody-like objects from a CAD-neutral B-rep dump (tests/fixtures/
plates.json, written by tests/fixtures/dump_brep.py with OpenCASCADE).

What it mimics, from the Fusion API docs:
- BRepFace.geometry is the underlying surface; for a plane its normal can
  point either way. BRepFace.isParamReversed is True when the face's
  outward normal is opposite to the surface normal.
- Arc3D runs counter-clockwise about its normal from start to end; an
  edge's start/end vertices follow the curve's parameter.
- Internal units are cm (the dump is in mm).
"""

import json
import math
import os
import sys
import types

MM_TO_CM = 0.1


class Vector3D:
    def __init__(self, x, y, z):
        self.x, self.y, self.z = x, y, z

    @staticmethod
    def create(x=0.0, y=0.0, z=0.0):
        return Vector3D(x, y, z)

    def normalize(self):
        length = math.sqrt(self.x ** 2 + self.y ** 2 + self.z ** 2)
        if length > 0:
            self.x, self.y, self.z = self.x / length, self.y / length, self.z / length
        return True


class Point3D:
    def __init__(self, x, y, z):
        self.x, self.y, self.z = x, y, z


class Plane:
    def __init__(self, origin, normal):
        self.origin = origin
        self.normal = normal


class NurbsSurface:
    """Stands in for every non-planar surface (the debug report just names it)."""


class Line3D:
    pass


class Circle3D:
    def __init__(self, center, radius, normal):
        self.center, self.radius, self.normal = center, radius, normal


class Arc3D:
    def __init__(self, center, radius, normal):
        self.center, self.radius, self.normal = center, radius, normal


class NurbsCurve3D:
    pass


class _Application:
    @staticmethod
    def get():
        return None


def install():
    """Put the fake adsk modules in sys.modules (idempotent)."""
    if 'adsk' in sys.modules and getattr(sys.modules['adsk'], '_fake', False):
        return
    adsk = types.ModuleType('adsk')
    adsk._fake = True
    core = types.ModuleType('adsk.core')
    for cls in (Vector3D, Point3D, Plane, NurbsSurface, Line3D, Circle3D, Arc3D, NurbsCurve3D):
        setattr(core, cls.__name__, cls)
    core.Application = _Application
    for name in ('Cylinder', 'Cone', 'Sphere', 'Torus'):
        setattr(core, name, type(name, (), {}))
    fusion = types.ModuleType('adsk.fusion')
    adsk.core = core
    adsk.fusion = fusion
    sys.modules['adsk'] = adsk
    sys.modules['adsk.core'] = core
    sys.modules['adsk.fusion'] = fusion


class _Collection(list):
    @property
    def count(self):
        return len(self)

    def item(self, i):
        return self[i]


def _pt(v):
    return Point3D(v[0] * MM_TO_CM, v[1] * MM_TO_CM, v[2] * MM_TO_CM)


class _Vertex:
    def __init__(self, v):
        self.geometry = _pt(v)


class _Edge:
    def __init__(self, d):
        self.startVertex = _Vertex(d['start'])
        self.endVertex = _Vertex(d['end'])
        t = d['type']
        if t == 'line':
            self.geometry = Line3D()
        elif t in ('circle', 'arc'):
            cls = Circle3D if t == 'circle' else Arc3D
            n = d['normal']
            self.geometry = cls(_pt(d['center']), d['radius'] * MM_TO_CM, Vector3D(*n))
        else:
            self.geometry = NurbsCurve3D()


class _CoEdge:
    def __init__(self, edge, opposed):
        self.edge = edge
        self.isOpposedToEdge = opposed


class _Loop:
    def __init__(self, is_outer, coedges):
        self.isOuter = is_outer
        self.coEdges = _Collection(coedges)


class _Face:
    def __init__(self, d, edges):
        self.isParamReversed = d['reversed']
        self.area = d['area'] * MM_TO_CM * MM_TO_CM
        if d['surface'] == 'plane':
            self.geometry = Plane(_pt(d['origin']), Vector3D(*d['normal']))
        else:
            self.geometry = NurbsSurface()
        self.loops = _Collection(
            _Loop(lp['outer'], [_CoEdge(edges[str(c['edge'])], c['opposed']) for c in lp['coedges']])
            for lp in d['loops'])


class _Component:
    def __init__(self, name):
        self.name = name
        self.id = 'comp-' + name


class Body:
    def __init__(self, name, d):
        edges = {k: _Edge(e) for k, e in d['edges'].items()}
        self.name = name
        self.entityToken = 'token-' + name
        self.parentComponent = _Component(name)
        self.faces = _Collection(_Face(f, edges) for f in d['faces'])
        self.edges = _Collection(edges.values())


FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')


def load_plates():
    """{name: Body} for every plate in fixtures/plates.json."""
    with open(os.path.join(FIXTURES, 'plates.json'), encoding='utf-8') as f:
        data = json.load(f)
    return {name: Body(name, d) for name, d in data.items()}
