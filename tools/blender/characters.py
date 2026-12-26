"""Characters and scenery for The Three Dragons, modelled and textured in Blender.

Every character is a hierarchy of pivot nodes (empties) carrying smooth meshes. The game animates
the pivots by name (legs, arms, wings, tail, jaw...). Detail (scales, cloth weave, skin, bark) comes
from procedural Blender materials baked into one texture atlas per model, with ambient occlusion
multiplied into the colour.
"""
import math
import os
import shutil
import numpy as np
import bpy
from mathutils import Vector
from lib import (P, reset, link, empty, set_parent, blob, finish_mesh, mesh_from, subsurf, solidify, apply_mods,
                 proc_material, hexcol, mix, ramp, bump, uv_atlas, _bake_into, pixels, save_jpg, textured_material,
                 flat_material, assign, export_glb, Nodes, OUT_MODELS, OUT_TEX, WORK)


# ---------- geometry helpers ----------

def seg(a, b, r0, r1, n=None, **kw):
    """Metaball elements along a line from a to b, radius r0 -> r1 (surface radii)."""
    a, b = Vector(a), Vector(b)
    n = n or max(2, int((b - a).length / (min(r0, r1) * 0.7)) + 1)
    return [dict(p=tuple(a.lerp(b, i / (n - 1))), R=r0 + (r1 - r0) * i / (n - 1), **kw) for i in range(n)]


def chain(pts, radii, **kw):
    out = []
    for i in range(len(pts) - 1):
        out += seg(pts[i], pts[i + 1], radii[i], radii[i + 1], **kw)
    return out


def tube(name, pts, radii, parent=None, sides=8, smooth_pts=True, caps=True):
    """Tapered tube through game-axis points (horns, claws, branches, tails, staff)."""
    cu = bpy.data.curves.new(name, 'CURVE')
    cu.dimensions = '3D'
    cu.bevel_depth = 1.0
    cu.bevel_resolution = max(1, sides // 4 - 1)
    cu.use_fill_caps = caps
    cu.resolution_u = 6
    sp = cu.splines.new('NURBS' if smooth_pts and len(pts) > 2 else 'POLY')
    sp.points.add(len(pts) - 1)
    for p, v, r in zip(sp.points, pts, radii):
        p.co = (*P(*v), 1)
        p.radius = r
    if sp.type == 'NURBS':
        sp.use_endpoint_u = True
        sp.order_u = min(4, len(pts))
    o = link(bpy.data.objects.new(name, cu))
    return finish_mesh(o, parent)


def ico(name, pos, size, parent=None, sub=3, noise=0.0, scale=(1, 1, 1), seed=0):
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=sub, radius=1, location=P(*pos))
    o = bpy.context.active_object
    o.name = name
    o.scale = (scale[0] * size, scale[2] * size, scale[1] * size)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    if noise:
        tex = bpy.data.textures.new(name + 'n', 'CLOUDS')
        tex.noise_scale = 0.6
        tex.noise_depth = 3
        m = o.modifiers.new('d', 'DISPLACE')
        m.texture = tex
        m.strength = noise * size
        m.texture_coords = 'GLOBAL'
        m.mid_level = 0.5
        apply_mods(o)
    # move the origin to the world origin so object coordinates == world coordinates (for baking)
    bpy.context.view_layer.update()
    me = o.data
    me.transform(o.matrix_world)
    o.matrix_world = o.matrix_world.Identity(4)
    for p in me.polygons:
        p.use_smooth = True
    if parent is not None:
        set_parent(o, parent)
    return o


def sheet(name, outline, parent=None, thick=0.03, sag=0.0, cuts=3):
    """Flat membrane from a polygon outline (game axes), subdivided, optionally sagging, then thickened."""
    centre = Vector((0, 0, 0))
    for v in outline:
        centre += Vector(v)
    centre /= len(outline)
    verts = [tuple(centre)] + [tuple(v) for v in outline]
    faces = [(0, i + 1, (i + 1) % len(outline) + 1) for i in range(len(outline))]
    o = mesh_from(name, verts, faces)
    bpy.ops.object.select_all(action='DESELECT')
    bpy.context.view_layer.objects.active = o
    o.select_set(True)
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.mesh.subdivide(number_cuts=cuts, smoothness=0.0)
    bpy.ops.object.mode_set(mode='OBJECT')
    if sag:
        # pull the inner area back a little, like a wing membrane catching air
        c = P(*centre)
        maxd = max((P(*v) - c).length for v in outline)
        for v in o.data.vertices:
            d = (v.co - c).length / maxd
            v.co.y += sag * (1 - d * d)
    solidify(o, thick)
    for p in o.data.polygons:
        p.use_smooth = True
    if parent is not None:
        set_parent(o, parent)
    return o


# ---------- procedural surface materials (baked later) ----------

def _obj(n):
    return n('TexCoord').outputs['Object']


def _nrm(n):
    return n('TexCoord').outputs['Normal']


def _math(n, op, a, b=None, clamp=False):
    m = n('Math', _operation=op, _use_clamp=clamp, Value=a)
    if b is not None:
        n.set(m.inputs[1], b)
    return m.outputs[0]


def _map(n, v, a, b, c=0.0, d=1.0):
    return n('MapRange', Value=v, From_Min=a, From_Max=b, To_Min=c, To_Max=d).outputs[0]


def _down(n):
    """1 on surfaces facing down (belly), 0 on the back."""
    sep = n('SeparateXYZ', Vector=_nrm(n))
    return _map(n, sep.outputs['Z'], -0.25, -0.7)


def _up(n):
    sep = n('SeparateXYZ', Vector=_nrm(n))
    return _map(n, sep.outputs['Z'], 0.2, 0.9)


def m_scales(base, belly, scale=16.0, name='scales'):
    def build(n, b):
        v = n('TexVoronoi', Vector=_obj(n), Scale=scale, Randomness=0.9)
        e = n('TexVoronoi', _feature='DISTANCE_TO_EDGE', Vector=_obj(n), Scale=scale, Randomness=0.9)
        big = n('TexNoise', Vector=_obj(n), Scale=2.2, Detail=4)
        bl = _down(n)
        sep = n('SeparateXYZ', Vector=_obj(n))
        plates = n('TexWave', _wave_type='BANDS', _bands_direction='Y', Vector=_obj(n), Scale=4.0, Distortion=0.5)
        edge = _map(n, e.outputs['Distance'], 0.0, 0.16)
        col = mix(n, hexcol(base), hexcol(belly), bl)
        col = mix(n, col, (0.7, 0.66, 0.62, 1), _math(n, 'MULTIPLY', _up(n), 0.5), 'MULTIPLY')
        col = mix(n, col, (0.82, 0.82, 0.82, 1), _map(n, big.outputs['Fac'], 0.4, 0.7, 0, 1), 'MULTIPLY')
        var = ramp(n, v.outputs['Color'], [(0.0, (0.85, 0.85, 0.85)), (1.0, (1.12, 1.1, 1.05))])
        col = mix(n, col, var, 0.7, 'MULTIPLY')
        col = mix(n, mix(n, col, (0.35, 0.3, 0.28, 1), 1.0, 'MULTIPLY'), col, _math(n, 'POWER', edge, 0.6))
        n.set(b.inputs['Base Color'], col)
        n.set(b.inputs['Roughness'], _map(n, edge, 0, 1, 0.75, 0.42))
        h_scale = _math(n, 'POWER', edge, 0.5)
        h_plate = _math(n, 'MULTIPLY', plates.outputs['Fac'], 0.8)
        h = mix(n, h_scale, h_plate, bl)
        n.set(b.inputs['Normal'], bump(n, n('RGBToBW', Color=h).outputs[0], strength=0.7, dist=0.02))
    return proc_material(name, build)


def m_membrane(col, vein):
    def build(n, b):
        vn = n('TexNoise', Vector=_obj(n), Scale=3.5, Detail=3, Distortion=1.2)
        ve = _map(n, vn.outputs['Fac'], 0.47, 0.5, 1, 0)
        ve2 = _map(n, vn.outputs['Fac'], 0.5, 0.53, 0, 1)
        veins = _math(n, 'MULTIPLY', ve, ve2)
        fine = n('TexNoise', Vector=_obj(n), Scale=40, Detail=6)
        c = mix(n, hexcol(col), hexcol(vein), 0.35)
        c = mix(n, c, hexcol(vein), _math(n, 'MULTIPLY', veins, 0.8))
        c = mix(n, c, (0.85, 0.85, 0.85, 1), fine.outputs['Fac'], 'MULTIPLY')
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], 0.55)
        n.set(b.inputs['Normal'], bump(n, _math(n, 'ADD', veins, _math(n, 'MULTIPLY', fine.outputs['Fac'], 0.3)), 0.5, 0.02))
    return proc_material('membrane', build)


def m_horn(col='#E9DEC0', tip='#5A4A3A'):
    def build(n, b):
        sep = n('SeparateXYZ', Vector=_obj(n))
        rings = n('TexWave', _wave_type='RINGS', Vector=_obj(n), Scale=12, Distortion=2, Detail=4)
        g = n('TexNoise', Vector=_obj(n), Scale=20, Detail=5)
        c = mix(n, hexcol(col), hexcol(tip), _map(n, g.outputs['Fac'], 0.35, 0.75, 0, 0.6))
        c = mix(n, c, (0.8, 0.78, 0.74, 1), rings.outputs['Fac'], 'MULTIPLY')
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], 0.35)
        n.set(b.inputs['Normal'], bump(n, rings.outputs['Fac'], 0.25, 0.02))
    return proc_material('horn', build)


def m_skin(col, blush='#D98C7A'):
    def build(n, b):
        pores = n('TexNoise', Vector=_obj(n), Scale=90, Detail=4)
        mottle = n('TexNoise', Vector=_obj(n), Scale=6, Detail=3)
        c = mix(n, hexcol(col), hexcol(blush), _map(n, mottle.outputs['Fac'], 0.45, 0.7, 0, 0.35))
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], 0.55)
        n.set(b.inputs['Normal'], bump(n, pores.outputs['Fac'], 0.08, 0.01))
    return proc_material('skin', build)


def m_cloth(col, dark=None, weave=140, name='cloth'):
    dark = dark or col

    def build(n, b):
        o = _obj(n)
        w1 = n('TexWave', _wave_type='BANDS', _bands_direction='X', Vector=o, Scale=weave, Distortion=0.4)
        w2 = n('TexWave', _wave_type='BANDS', _bands_direction='Z', Vector=o, Scale=weave, Distortion=0.4)
        folds = n('TexNoise', Vector=o, Scale=3.0, Detail=2, Distortion=0.8)
        wear = n('TexNoise', Vector=o, Scale=12, Detail=6)
        c = mix(n, hexcol(col), hexcol(dark), _map(n, folds.outputs['Fac'], 0.35, 0.7, 0, 1))
        c = mix(n, c, (0.75, 0.73, 0.7, 1), _map(n, wear.outputs['Fac'], 0.55, 0.8, 0, 0.6), 'MULTIPLY')
        h = _math(n, 'ADD', _math(n, 'MULTIPLY', w1.outputs['Fac'], w2.outputs['Fac']), _math(n, 'MULTIPLY', folds.outputs['Fac'], 2.5))
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], 0.85)
        n.set(b.inputs['Normal'], bump(n, h, 0.35, 0.02))
    return proc_material(name, build)


def m_leather(col, name='leather'):
    def build(n, b):
        o = _obj(n)
        cr = n('TexVoronoi', _feature='DISTANCE_TO_EDGE', Vector=o, Scale=60)
        wear = n('TexNoise', Vector=o, Scale=8, Detail=6)
        c = mix(n, hexcol(col), (0.6, 0.55, 0.5, 1), _map(n, wear.outputs['Fac'], 0.4, 0.75, 0, 0.7), 'MULTIPLY')
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], _map(n, wear.outputs['Fac'], 0.3, 0.7, 0.4, 0.7))
        n.set(b.inputs['Normal'], bump(n, _map(n, cr.outputs['Distance'], 0, 0.1), 0.25, 0.01))
    return proc_material(name, build)


def m_hair(col, tip):
    def build(n, b):
        o = _obj(n)
        st = n('Mapping', Vector=o, Scale=(18.0, 18.0, 2.0))
        strands = n('TexNoise', Vector=st.outputs[0], Scale=6, Detail=8, Distortion=1.5)
        c = mix(n, hexcol(col), hexcol(tip), strands.outputs['Fac'])
        c = mix(n, c, (1.15, 1.1, 1.0, 1), _math(n, 'MULTIPLY', _up(n), 0.5), 'MULTIPLY')
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], 0.5)
        n.set(b.inputs['Normal'], bump(n, strands.outputs['Fac'], 0.6, 0.02))
    return proc_material('hair', build)


def m_wood(col='#6B4630'):
    def build(n, b):
        o = _obj(n)
        st = n('Mapping', Vector=o, Scale=(20.0, 20.0, 1.5))
        g = n('TexNoise', Vector=st.outputs[0], Scale=4, Detail=8, Distortion=3)
        c = mix(n, hexcol(col), (0.5, 0.45, 0.4, 1), g.outputs['Fac'], 'MULTIPLY')
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], 0.7)
        n.set(b.inputs['Normal'], bump(n, g.outputs['Fac'], 0.4, 0.02))
    return proc_material('wood', build)


def m_metal(col='#B8B8C0'):
    def build(n, b):
        g = n('TexNoise', Vector=_obj(n), Scale=30, Detail=8)
        n.set(b.inputs['Base Color'], mix(n, hexcol(col), (0.7, 0.7, 0.7, 1), g.outputs['Fac'], 'MULTIPLY'))
        n.set(b.inputs['Roughness'], _map(n, g.outputs['Fac'], 0.3, 0.7, 0.25, 0.5))
        n.set(b.inputs['Metallic'], 1.0)
        n.set(b.inputs['Normal'], bump(n, g.outputs['Fac'], 0.1, 0.01))
    return proc_material('metal', build)


def m_bark():
    def build(n, b):
        o = _obj(n)
        st = n('Mapping', Vector=o, Scale=(5.0, 5.0, 0.8))
        v = n('TexVoronoi', _feature='DISTANCE_TO_EDGE', Vector=st.outputs[0], Scale=3)
        no = n('TexNoise', Vector=st.outputs[0], Scale=5, Detail=8, Distortion=1)
        groove = _map(n, v.outputs['Distance'], 0, 0.12)
        c = ramp(n, no.outputs['Fac'], [(0.35, hexcol('#3E2D21')), (0.65, hexcol('#6E5643'))])
        c = mix(n, hexcol('#1E150E'), c, groove)
        moss = _math(n, 'MULTIPLY', _up(n), _map(n, no.outputs['Fac'], 0.5, 0.6))
        c = mix(n, c, hexcol('#4F6B2A'), moss)
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], 0.9)
        n.set(b.inputs['Normal'], bump(n, _math(n, 'ADD', groove, _math(n, 'MULTIPLY', no.outputs['Fac'], 0.5)), 0.9, 0.03))
    return proc_material('bark', build)


def m_leaves(a, b_, c_):
    def build(n, b):
        o = _obj(n)
        warp = n('TexNoise', Vector=o, Scale=3, Detail=2)
        wv = mix(n, o, warp.outputs['Color'], 0.12)
        v = n('TexVoronoi', Vector=wv, Scale=15, Randomness=1)
        e = n('TexVoronoi', _feature='DISTANCE_TO_EDGE', Vector=wv, Scale=15)
        big = n('TexNoise', Vector=o, Scale=0.8, Detail=3)
        leaf = _map(n, e.outputs['Distance'], 0, 0.12)
        tone = ramp(n, v.outputs['Color'], [(0.0, hexcol(a)), (0.5, hexcol(b_)), (1.0, hexcol(c_))])
        col = mix(n, mix(n, tone, (0.35, 0.4, 0.3, 1), 1.0, 'MULTIPLY'), tone, _math(n, 'POWER', leaf, 0.4))
        col = mix(n, col, (1.25, 1.2, 0.9, 1), _math(n, 'MULTIPLY', _up(n), 0.6), 'MULTIPLY')
        col = mix(n, col, (0.8, 0.85, 0.8, 1), _map(n, big.outputs['Fac'], 0.4, 0.7), 'MULTIPLY')
        n.set(b.inputs['Base Color'], col)
        n.set(b.inputs['Roughness'], 0.75)
        n.set(b.inputs['Normal'], bump(n, _math(n, 'POWER', leaf, 0.7), 0.6, 0.02))
    return proc_material('leaves', build)


def m_rock(base='#8A847C'):
    def build(n, b):
        o = _obj(n)
        big = n('TexNoise', Vector=o, Scale=1.5, Detail=8, Distortion=0.4)
        cr = n('TexVoronoi', _feature='DISTANCE_TO_EDGE', Vector=o, Scale=2.5)
        crack = _map(n, cr.outputs['Distance'], 0, 0.04)
        c = mix(n, hexcol(base), (0.6, 0.58, 0.55, 1), big.outputs['Fac'], 'MULTIPLY')
        c = mix(n, (0.08, 0.07, 0.06, 1), c, crack)
        c = mix(n, c, hexcol('#4E6036'), _math(n, 'MULTIPLY', _up(n), _map(n, big.outputs['Fac'], 0.5, 0.6, 0, 0.7)))
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], 0.85)
        n.set(b.inputs['Normal'], bump(n, _math(n, 'ADD', crack, big.outputs['Fac']), 0.8, 0.04))
    return proc_material('rock', build)


# ---------- baking a whole model into one atlas ----------

def bake_model(name, objs, size=1024, variants=None, ao_strength=0.9, ao_samples=64):
    """objs: meshes that already carry procedural materials. Bakes colour x AO, normal and roughness
    into one atlas and swaps in an exportable material. variants: {suffix: callable()} that re-assign
    procedural materials for alternate colour atlases (saved as extra JPGs in public/textures)."""
    uv_atlas(objs)
    aoimg = bpy.data.images.new(name + '_ao', size, size, alpha=False)
    aoimg.colorspace_settings.name = 'Non-Color'
    _bake_into(objs, aoimg, 'AO', ao_samples)
    ao = pixels(aoimg)[..., :1].copy()
    ao = (1 - ao_strength) + ao_strength * ao

    def colour(path):
        img = bpy.data.images.new(name + '_c', size, size, alpha=False)
        _bake_into(objs, img, 'DIFFUSE', 1, {'COLOR'})
        # 8-bit bake images hold sRGB values already; darken by AO directly
        a = pixels(img).copy()
        a[..., :3] = np.clip(a[..., :3] * ao, 0, 1)
        a[..., 3] = 1
        return save_jpg(a, path, quality=85)

    maps = {}
    nimg = bpy.data.images.new(name + '_n', size, size, alpha=False)
    nimg.colorspace_settings.name = 'Non-Color'
    _bake_into(objs, nimg, 'NORMAL', 1)
    maps['normal'] = save_jpg(pixels(nimg).copy(), os.path.join(WORK, name + '_normal.jpg'), srgb=False, quality=90)
    rimg = bpy.data.images.new(name + '_r', size, size, alpha=False)
    rimg.colorspace_settings.name = 'Non-Color'
    _bake_into(objs, rimg, 'ROUGHNESS', 1)
    r = pixels(rimg).copy()
    # metallic: bake the Metallic input by temporarily routing it to roughness is overkill; metal parts use a flag
    orm = np.zeros_like(r)
    orm[..., 0] = 1
    orm[..., 1] = r[..., 0]
    orm[..., 3] = 1
    maps['rough'] = save_jpg(orm, os.path.join(WORK, name + '_orm.jpg'), srgb=False, quality=90)
    for suffix, reassign in (variants or {}).items():
        reassign()
        colour(os.path.join(OUT_TEX, f'{name}_{suffix}.jpg'))
    maps['albedo'] = colour(os.path.join(WORK, name + '_albedo.jpg'))
    mat = textured_material(name, maps)
    assign(objs, mat)
    return mat


def export_model(name, root):
    objs = [root] + list(root.children_recursive)
    path = export_glb(os.path.join(OUT_MODELS, name + '.glb'), objs)
    print('model', name, os.path.getsize(path) // 1024, 'KB', sum(len(o.data.polygons) for o in objs if o.type == 'MESH'), 'faces')


def stats(objs):
    return sum(len(o.data.polygons) for o in objs if o.type == 'MESH')


# =====================================================================
# Dragon (one model, three colour atlases)
# =====================================================================

DRAGON_COLOURS = {
    'gold': ('#D9A62A', '#F2D27A', '#A8741E', '#5A3812'),
    'green': ('#2A6B3A', '#9DBF6A', '#2E5A30', '#173520'),
    'red': ('#962A22', '#D9824F', '#6E211C', '#3E1210'),
}


def build_dragon():
    reset()
    root = empty('dragon')
    body = empty('dbody', (0, 0, 0), root)
    parts = {'scales': [], 'membrane': [], 'horn': []}
    sc, hn, mb = parts['scales'], parts['horn'], parts['membrane']

    torso = blob('torso', [
        dict(p=(0, 1.75, 0.65), R=0.68, s=(0.9, 1.0, 1.1)),
        dict(p=(0, 1.62, -0.15), R=0.66, s=(0.85, 0.9, 1.35)),
        dict(p=(0, 1.62, -0.95), R=0.56, s=(0.9, 0.95, 1.1)),
        dict(p=(0, 2.1, 1.1), R=0.42),
        *[dict(p=(s * 0.45, 1.78, 0.75), R=0.34) for s in (-1, 1)],
        *[dict(p=(s * 0.45, 1.55, -0.95), R=0.42, s=(0.8, 1.15, 1.2)) for s in (-1, 1)],
    ], res=0.045, parent=body, decimate=3200)
    sc.append(torso)
    # spine spikes on the body
    for i, (z, y, h) in enumerate([(0.95, 2.5, 0.36), (0.45, 2.45, 0.42), (-0.05, 2.35, 0.42), (-0.55, 2.28, 0.38), (-1.0, 2.2, 0.32)]):
        hn.append(tube(f'spike{i}', [(0, y - 0.15, z), (0, y + h * 0.55, z - 0.12), (0, y + h, z - 0.3)], [0.1, 0.05, 0.005], body))

    neck = empty('neck', (0, 2.1, 1.1), body)
    npts = [(0, 2.0, 1.05), (0, 2.6, 1.5), (0, 3.15, 1.68), (0, 3.5, 1.9)]
    sc.append(blob('neckm', chain(npts, [0.44, 0.33, 0.27, 0.25]), res=0.035, parent=neck, decimate=1500))
    for i, (y, z) in enumerate([(2.7, 1.4), (3.15, 1.55)]):
        hn.append(tube(f'nspike{i}', [(0, y, z), (0, y + 0.22, z - 0.12), (0, y + 0.32, z - 0.28)], [0.07, 0.035, 0.004], neck))

    head = empty('dhead', (0, 3.55, 1.95), neck)
    sc.append(blob('skull', [
        dict(p=(0, 3.7, 2.02), R=0.3, s=(1.0, 0.82, 1.2)),
        dict(p=(0, 3.62, 2.42), R=0.22, s=(0.85, 0.72, 1.5)),
        dict(p=(0, 3.57, 2.78), R=0.16, s=(0.9, 0.7, 1.3)),
        *[dict(p=(s * 0.15, 3.8, 2.22), R=0.08, s=(1, 0.6, 2.2)) for s in (-1, 1)],
        *[dict(p=(s * 0.2, 3.55, 2.05), R=0.14) for s in (-1, 1)],
        *[dict(p=(s * 0.06, 3.63, 2.97), R=0.035, neg=True) for s in (-1, 1)],
    ], res=0.02, parent=head, decimate=2200))
    jaw = empty('jaw', (0, 3.52, 2.05), head)
    sc.append(blob('jawm', [
        dict(p=(0, 3.45, 2.15), R=0.2, s=(1.0, 0.6, 1.2)),
        dict(p=(0, 3.44, 2.5), R=0.16, s=(0.85, 0.5, 1.6)),
    ], res=0.02, parent=jaw, decimate=900))
    for s in (-1, 1):
        hn.append(tube(f'horn{s}', [(s * 0.16, 3.85, 1.95), (s * 0.28, 4.02, 1.65), (s * 0.33, 4.02, 1.3), (s * 0.3, 3.88, 1.05)],
                       [0.085, 0.065, 0.04, 0.005], head))
        hn.append(tube(f'horn2{s}', [(s * 0.25, 3.62, 1.85), (s * 0.42, 3.66, 1.62), (s * 0.5, 3.58, 1.42)], [0.05, 0.03, 0.004], head))
        hn.append(tube(f'fang{s}', [(s * 0.1, 3.53, 2.82), (s * 0.1, 3.4, 2.84)], [0.025, 0.003], head))
        for k in range(3):
            hn.append(tube(f'tooth{s}{k}', [(s * 0.14, 3.52, 2.4 + k * 0.13), (s * 0.14, 3.44, 2.42 + k * 0.13)], [0.016, 0.002], head))
    eyes = []
    for s in (-1, 1):
        eyes.append(ico('eye' + ('L' if s < 0 else 'R'), (s * 0.2, 3.76, 2.3), 0.06, head, sub=2))

    # wings: bone arm + fingers + membrane, on a pivot at the shoulder
    for side, s in (('L', -1), ('R', 1)):
        w = empty('wing' + side, (s * 0.4, 2.35, 0.5), body)
        sh, el, wr = (s * 0.4, 2.35, 0.5), (s * 1.3, 3.15, 0.2), (s * 2.2, 3.55, -0.3)
        tips = [(s * 3.05, 2.6, -1.0), (s * 2.5, 1.95, -1.35), (s * 1.7, 1.8, -1.25)]
        sc.append(tube('warm' + side, [sh, el, wr], [0.1, 0.07, 0.05], w, smooth_pts=False))
        for k, t in enumerate(tips):
            sc.append(tube(f'wfinger{side}{k}', [wr, t], [0.045, 0.012], w, smooth_pts=False))
        hn.append(tube('wclaw' + side, [wr, (s * 2.28, 3.78, -0.25)], [0.04, 0.004], w))
        outline = [sh, el, wr, tips[0], (s * 2.65, 2.35, -1.2), tips[1], (s * 2.05, 2.0, -1.32), tips[2],
                   (s * 1.0, 2.05, -1.0), (s * 0.45, 2.1, -0.6)]
        mb.append(sheet('wmem' + side, outline, w, thick=0.035, sag=0.14, cuts=3))

    # legs: front legs straight, hind legs with a bent hock
    for i, (x, z, back) in enumerate([(-0.5, 0.75, 0), (0.5, 0.75, 0), (-0.52, -0.95, 1), (0.52, -0.95, 1)]):
        leg = empty(f'leg{i}', (x, 1.6, z), body)
        sx = 1 if x > 0 else -1
        X = x * 1.18
        if back:
            elems = [dict(p=(X, 1.45, z), R=0.4, s=(0.75, 1.15, 1.2)),
                     *seg((X, 1.2, z + 0.15), (X, 0.85, z + 0.3), 0.26, 0.19),
                     *seg((X, 0.85, z + 0.3), (X, 0.42, z - 0.12), 0.17, 0.13),
                     *seg((X, 0.42, z - 0.12), (X, 0.14, z + 0.08), 0.13, 0.12),
                     dict(p=(X, 0.1, z + 0.25), R=0.15, s=(1.0, 0.55, 1.6))]
            foot = (X, z + 0.25)
        else:
            elems = [dict(p=(X, 1.6, z), R=0.3, s=(0.8, 1.2, 1.0)),
                     *seg((X, 1.35, z), (X * 1.04, 0.85, z - 0.05), 0.22, 0.16),
                     *seg((X * 1.04, 0.85, z - 0.05), (X * 1.04, 0.25, z + 0.08), 0.15, 0.12),
                     dict(p=(X * 1.04, 0.1, z + 0.22), R=0.14, s=(1.0, 0.55, 1.6))]
            foot = (X * 1.04, z + 0.22)
        sc.append(blob(f'legm{i}', elems, res=0.03, parent=leg, decimate=900))
        fx, fz = foot
        for c in (-1, 0, 1):
            hn.append(tube(f'claw{i}{c}', [(fx + c * 0.09, 0.1, fz + 0.18), (fx + c * 0.11, 0.04, fz + 0.32),
                                           (fx + c * 0.11, 0.0, fz + 0.38)], [0.035, 0.022, 0.003], leg))

    # tail: chain of pivots
    parent = body
    pts = [(0, 1.55, -1.35), (0, 1.3, -2.05), (0, 1.0, -2.7), (0, 0.75, -3.35), (0, 0.6, -3.95)]
    radii = [0.42, 0.31, 0.22, 0.15, 0.09]
    for i in range(4):
        t = empty(f'tail{i}', pts[i], parent)
        sc.append(blob(f'tailm{i}', seg(pts[i], pts[i + 1], radii[i], radii[i + 1]), res=0.03, parent=t, decimate=600))
        a, b2 = Vector(pts[i]), Vector(pts[i + 1])
        mid = a.lerp(b2, 0.5)
        hn.append(tube(f'tspike{i}', [(0, mid.y + radii[i] * 0.6, mid.z), (0, mid.y + radii[i] * 0.6 + 0.28 - i * 0.05, mid.z - 0.15)],
                       [0.06 - i * 0.01, 0.004], t))
        parent = t
    mb.append(sheet('tailtip', [(0, 0.6, -3.85), (0, 0.95, -4.2), (0, 0.6, -4.6), (0, 0.28, -4.2)], parent, thick=0.06, cuts=2))

    eye_mat = flat_material('dragon-eye', hexcol('#FFC93C'), rough=0.2, emit=2.0)
    for e in eyes:
        assign([e], eye_mat)

    def paint(colours):
        base, belly, vein, _ = colours
        assign(sc, m_scales(base, belly))
        assign(mb, m_membrane(base, vein))
        assign(hn, m_horn())

    paint(DRAGON_COLOURS['gold'])
    allm = sc + mb + hn
    print('dragon faces', stats(allm + eyes))
    bake_model('dragon', allm, 1024, variants={
        'green': lambda: paint(DRAGON_COLOURS['green']),
        'red': lambda: paint(DRAGON_COLOURS['red']),
        'gold': lambda: paint(DRAGON_COLOURS['gold']),
    })
    export_model('dragon', root)


# =====================================================================
# Hero
# =====================================================================

def build_hero():
    reset()
    root = empty('hero')
    body = empty('hero-body', (0, 0, 0), root)
    skin_c, tunic, tunic_d, trousers, leather, hair_c, cloak = '#D9A27E', '#2B5A98', '#1A3866', '#4A3C30', '#4E3020', '#4A2E1C', '#A3302A'
    S, T, TR, L, H, C = [], [], [], [], [], []

    T.append(blob('tunic', [
        dict(p=(0, 1.74, 0), R=0.2, s=(1.3, 1.15, 0.8)),
        dict(p=(0, 1.5, 0), R=0.18, s=(1.15, 1.1, 0.78)),
        dict(p=(0, 1.24, 0), R=0.2, s=(1.2, 0.85, 0.85)),
        dict(p=(0, 1.1, 0), R=0.21, s=(1.2, 0.5, 0.9)),
        *[dict(p=(s * 0.22, 1.86, 0), R=0.09) for s in (-1, 1)],
    ], res=0.018, parent=body, decimate=2500))
    S.append(blob('neckm', seg((0, 1.9, 0), (0, 2.14, 0.01), 0.06, 0.058), res=0.012, parent=body, decimate=300))
    L.append(blob('belt', [dict(p=(0, 1.34, 0), R=0.19, s=(1.2, 0.2, 0.86))], res=0.012, parent=body, decimate=500))
    L.append(blob('strap', [*seg((-0.2, 1.9, 0.12), (0.17, 1.36, 0.16), 0.025, 0.025, s=(1, 1, 0.5))], res=0.01, parent=body, decimate=400))

    cape = empty('cape', (0, 1.95, -0.14), body)
    outline = [(-0.25, 1.97, -0.2), (0, 2.0, -0.23), (0.25, 1.97, -0.2), (0.33, 1.05, -0.36), (0.1, 0.98, -0.4),
               (-0.1, 0.98, -0.4), (-0.33, 1.05, -0.36)]
    C.append(sheet('cloak', outline, cape, thick=0.02, sag=0.03, cuts=3))
    C.append(blob('hood', [dict(p=(0, 1.98, -0.08), R=0.14, s=(1.5, 0.45, 1.1))], res=0.012, parent=cape, decimate=500))

    head = empty('head', (0, 2.12, 0), body)
    S.append(blob('face', [
        dict(p=(0, 2.33, -0.01), R=0.165, s=(0.86, 1.05, 1.0)),
        dict(p=(0, 2.2, 0.035), R=0.12, s=(0.82, 0.85, 0.92)),
        dict(p=(0, 2.27, 0.155), R=0.026, s=(0.75, 1.4, 1.1)),
        *[dict(p=(s * 0.145, 2.3, -0.01), R=0.04, s=(0.45, 1, 0.75)) for s in (-1, 1)],
    ], res=0.008, parent=head, decimate=2200))
    H.append(blob('hairm', [
        dict(p=(0, 2.41, -0.03), R=0.17, s=(0.95, 0.68, 1.05)),
        dict(p=(0, 2.34, -0.09), R=0.16, s=(0.95, 0.9, 0.8)),
        dict(p=(0.03, 2.45, 0.09), R=0.075, s=(1.6, 0.5, 0.9)),
        dict(p=(-0.08, 2.43, 0.1), R=0.055),
        *[dict(p=(s * 0.12, 2.32, 0.02), R=0.04, s=(0.6, 1.4, 1)) for s in (-1, 1)],
    ], res=0.01, parent=head, decimate=1500))
    for s in (-1, 1):
        H.append(blob('brow' + str(s), [dict(p=(s * 0.055, 2.355, 0.135), R=0.022, s=(1.7, 0.35, 0.6))], res=0.005, parent=head, decimate=80))
    eyes = []
    for s in (-1, 1):
        eyes.append(ico('eyewhite', (s * 0.055, 2.315, 0.118), 0.024, head, sub=2))
        eyes.append(ico('iris', (s * 0.055, 2.315, 0.136), 0.011, head, sub=1))

    for side, s in (('L', -1), ('R', 1)):
        sh = empty('shoulder' + side, (s * 0.27, 1.88, 0), body)
        T.append(blob('sleeve' + side, seg((s * 0.29, 1.86, 0), (s * 0.33, 1.52, 0.0), 0.075, 0.065), res=0.012, parent=sh, decimate=500))
        S.append(blob('forearm' + side, seg((s * 0.335, 1.5, 0.0), (s * 0.355, 1.22, 0.03), 0.052, 0.042), res=0.01, parent=sh, decimate=400))
        L.append(blob('glove' + side, [*seg((s * 0.355, 1.28, 0.025), (s * 0.36, 1.16, 0.035), 0.05, 0.048),
                                        dict(p=(s * 0.36, 1.07, 0.04), R=0.045, s=(0.7, 1.2, 1.05))], res=0.008, parent=sh, decimate=400))
        hip = empty('hip' + side, (s * 0.11, 1.15, 0), body)
        TR.append(blob('leg' + side, [*seg((s * 0.11, 1.12, 0), (s * 0.12, 0.6, 0.01), 0.085, 0.062)], res=0.012, parent=hip, decimate=600))
        L.append(blob('boot' + side, [*seg((s * 0.12, 0.62, 0.01), (s * 0.12, 0.1, 0.0), 0.068, 0.06),
                                       dict(p=(s * 0.12, 0.055, 0.06), R=0.06, s=(0.9, 0.6, 1.75))], res=0.01, parent=hip, decimate=600))
        if side == 'R':
            empty('carry', (s * 0.36, 1.02, 0.16), sh)
            empty('sword-slot', (s * 0.36, 1.06, 0.06), sh)

    assign(S, m_skin(skin_c))
    assign(T, m_cloth(tunic, tunic_d, weave=220, name='tunic'))
    assign(TR, m_cloth(trousers, '#2E251E', weave=260, name='trousers'))
    assign(L, m_leather(leather))
    assign(H, m_hair(hair_c, '#7A4A2A'))
    assign(C, m_cloth(cloak, '#6E1C1A', weave=180, name='cloak'))
    assign([e for e in eyes if e.name.startswith('eyewhite')], flat_material('eye-white', hexcol('#E8E4DC'), rough=0.15))
    assign([e for e in eyes if e.name.startswith('iris')], flat_material('iris', hexcol('#1E2A36'), rough=0.1))
    allm = S + T + TR + L + H + C
    print('hero faces', stats(allm + eyes))
    bake_model('hero', allm, 1024)
    export_model('hero', root)


# =====================================================================
# Karl the Kameleon
# =====================================================================

def m_karl():
    def build(n, b):
        o = _obj(n)
        tub = n('TexVoronoi', Vector=o, Scale=55)
        bands = n('TexWave', _wave_type='BANDS', _bands_direction='Y', Vector=o, Scale=3.0, Distortion=4.0, Detail=3)
        spots = n('TexNoise', Vector=o, Scale=5, Detail=3)
        c = mix(n, hexcol('#D8E6C2'), hexcol('#A9C68E'), _map(n, bands.outputs['Fac'], 0.3, 0.7))
        c = mix(n, c, hexcol('#F2F0D8'), _down(n))
        c = mix(n, c, (0.75, 0.75, 0.75, 1), _map(n, spots.outputs['Fac'], 0.55, 0.65, 0, 1), 'MULTIPLY')
        c = mix(n, c, (0.7, 0.7, 0.7, 1), _map(n, tub.outputs['Distance'], 0.3, 0.0, 0, 0.6), 'MULTIPLY')
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], 0.5)
        n.set(b.inputs['Normal'], bump(n, _map(n, tub.outputs['Distance'], 0, 0.5, 1, 0), 0.6, 0.015))
    return proc_material('karlskin', build)


def build_karl():
    reset()
    root = empty('karl')
    body = empty('kbody', (0, 0, 0), root)
    K = []
    K.append(blob('kb', [
        dict(p=(0, 0.78, -0.05), R=0.42, s=(0.62, 1.0, 1.35)),
        dict(p=(0, 0.92, 0.4), R=0.3, s=(0.65, 1.0, 1.0)),
        *[dict(p=(0, 1.2 - abs(z) * 0.25, z), R=0.09, s=(0.4, 1.4, 1.0)) for z in (-0.4, -0.15, 0.1, 0.35)],
    ], res=0.025, parent=body, decimate=2200))
    K.append(blob('khead', [
        dict(p=(0, 0.98, 0.72), R=0.28, s=(0.75, 0.95, 1.1)),
        dict(p=(0, 0.88, 0.98), R=0.15, s=(0.8, 0.8, 1.2)),
        dict(p=(0, 1.25, 0.58), R=0.17, s=(0.35, 1.0, 1.3)),
        dict(p=(0, 0.8, 0.75), R=0.15, s=(0.7, 0.8, 1.2)),
    ], res=0.02, parent=body, decimate=1500))
    eyes = []
    for side, s in (('L', -1), ('R', 1)):
        e = empty('keye' + side, (s * 0.2, 1.02, 0.84), body)
        K.append(blob('kturret' + side, [dict(p=(s * 0.2, 1.02, 0.84), R=0.12)], res=0.012, parent=e, decimate=400))
        eyes.append(ico('kpupil' + side, (s * 0.31, 1.03, 0.87), 0.04, e, sub=2))
    for i, (x, z) in enumerate([(-1, 0.45), (1, 0.45), (-1, -0.4), (1, -0.4)]):
        leg = empty(f'kleg{i}', (x * 0.18, 0.7, z), body)
        K.append(blob(f'klegm{i}', [*seg((x * 0.2, 0.68, z), (x * 0.36, 0.42, z + 0.08), 0.08, 0.06),
                                    *seg((x * 0.36, 0.42, z + 0.08), (x * 0.3, 0.06, z + 0.12), 0.06, 0.045),
                                    dict(p=(x * 0.3, 0.04, z + 0.16), R=0.06, s=(1.4, 0.5, 1.0))], res=0.015, parent=leg, decimate=400))
    tail = empty('ktail', (0, 0.7, -0.55), body)
    pts = []
    for i in range(26):
        t = i / 25
        a = t * math.pi * 3.2
        r = 0.42 * (1 - t * 0.8)
        pts.append((0, 0.42 + math.cos(a) * r * 0.9 + (1 - t) * 0.15, -0.95 - math.sin(a) * r * 0.9 + t * 0.2 - (1 - t) * 0.1))
    pts[0] = (0, 0.72, -0.55)
    K.append(tube('ktailm', pts, [0.13 * (1 - i / 26) + 0.02 for i in range(26)], tail, sides=10))
    assign(K, m_karl())
    assign(eyes, flat_material('kpupil', hexcol('#1E1A16'), rough=0.1))
    print('karl faces', stats(K + eyes))
    bake_model('karl', K, 512)
    export_model('karl', root)


# =====================================================================
# Shadow Sorcerer
# =====================================================================

def m_robe():
    def build(n, b):
        o = _obj(n)
        sep = n('SeparateXYZ', Vector=o)
        st = n('Mapping', Vector=o, Scale=(3.0, 3.0, 0.5))
        folds = n('TexNoise', Vector=st.outputs[0], Scale=2.5, Detail=3, Distortion=0.6)
        trim = _map(n, sep.outputs['Z'], 0.42, 0.32)
        c = mix(n, hexcol('#3A2A55'), hexcol('#140D20'), _map(n, folds.outputs['Fac'], 0.3, 0.7))
        c = mix(n, c, hexcol('#8D62C9'), trim)
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], 0.8)
        n.set(b.inputs['Normal'], bump(n, folds.outputs['Fac'], 0.8, 0.05))
    return proc_material('robe', build)


def build_sorcerer():
    reset()
    root = empty('sorcerer')
    body = empty('sbody', (0, 0, 0), root)
    Rb, Hd, W, Sk = [], [], [], []
    Rb.append(blob('robe', [
        *seg((0, 0.35, 0), (0, 2.1, 0), 0.95, 0.5, n=8),
        dict(p=(0, 2.35, 0), R=0.55, s=(1.3, 0.6, 1)),
    ], res=0.05, parent=body, decimate=3000))
    Rb.append(blob('hood', [
        dict(p=(0, 2.95, -0.05), R=0.55, s=(0.95, 1.05, 1.05)),
        dict(p=(0, 3.45, -0.35), R=0.22, s=(1, 1.2, 1.4)),
        dict(p=(0, 2.9, 0.38), R=0.4, s=(0.8, 0.95, 0.6), neg=True),
    ], res=0.03, parent=body, decimate=2000))
    face = ico('face', (0, 2.88, 0.12), 0.4, body, sub=3, scale=(0.85, 1, 0.6))
    for s in (-1, 1):
        Rb.append(blob(f'sleeve{s}', seg((s * 0.55, 2.25, 0), (s * 0.85, 1.65, 0.3), 0.22, 0.27), res=0.03, parent=body, decimate=700))
        Sk.append(blob(f'hand{s}', [dict(p=(s * 0.92, 1.55, 0.38), R=0.12, s=(0.9, 1.2, 1))], res=0.015, parent=body, decimate=300))
    staff = empty('staff', (1.0, 1.7, 0.4), body)
    W.append(tube('pole', [(1.0, 0.2, 0.42), (1.0, 1.7, 0.4), (1.02, 3.1, 0.4), (0.92, 3.35, 0.4)], [0.07, 0.06, 0.055, 0.03], staff, sides=8))
    for k in range(3):
        a = k * math.tau / 3
        W.append(tube(f'prong{k}', [(1.0, 3.15, 0.4), (1.0 + math.cos(a) * 0.25, 3.45, 0.4 + math.sin(a) * 0.25), (1.0 + math.cos(a) * 0.12, 3.75, 0.4 + math.sin(a) * 0.12)],
                      [0.035, 0.025, 0.004], staff))
    orb = ico('orb', (1.0, 3.42, 0.4), 0.2, staff, sub=3)
    eyes = [ico('seye', (s * 0.13, 2.92, 0.4), 0.045, body, sub=2, scale=(1.3, 0.6, 0.5)) for s in (-1, 1)]
    assign(Rb, m_robe())
    assign(Sk, m_skin('#9E8FBF', '#6B5A8E'))
    assign(W, m_wood('#4A3426'))
    assign([face], flat_material('void', hexcol('#06040A'), rough=1.0))
    assign(eyes, flat_material('seye', hexcol('#D08CFF'), rough=0.2, emit=4.0))
    assign([orb], flat_material('orb', hexcol('#C77DFF'), rough=0.1, emit=2.0))
    print('sorcerer faces', stats(Rb + Sk + W + eyes + [face, orb]))
    bake_model('sorcerer', Rb + Sk + W, 512)
    export_model('sorcerer', root)


# =====================================================================
# Scenery: trees and rocks
# =====================================================================

def _branchy_trunk(name, h, seed, parent):
    rng = np.random.default_rng(seed)
    parts = [tube(name, [(0, -0.2, 0), (0.05, h * 0.4, 0.02), (-0.05, h * 0.75, 0.06), (0, h, 0)], [0.32, 0.24, 0.18, 0.12], parent, sides=10)]
    for k in range(4):
        a = k * math.tau / 4 + rng.uniform(-0.4, 0.4)
        y0 = h * rng.uniform(0.45, 0.8)
        ln = rng.uniform(0.8, 1.3)
        parts.append(tube(f'{name}b{k}', [(0, y0, 0), (math.cos(a) * ln * 0.5, y0 + 0.4, math.sin(a) * ln * 0.5),
                                         (math.cos(a) * ln, y0 + 0.9, math.sin(a) * ln)], [0.12, 0.08, 0.03], parent, sides=6))
    # root flare
    for k in range(5):
        a = k * math.tau / 5 + 0.3
        parts.append(tube(f'{name}r{k}', [(0, 0.5, 0), (math.cos(a) * 0.35, 0.12, math.sin(a) * 0.35), (math.cos(a) * 0.6, -0.1, math.sin(a) * 0.6)],
                          [0.14, 0.09, 0.03], parent, sides=6))
    return parts


def build_scenery():
    # Broadleaf tree
    reset()
    root = empty('tree')
    trunk = _branchy_trunk('trunk', 2.6, 1, root)
    rng = np.random.default_rng(4)
    leaves = []
    for k, (x, y, z, s) in enumerate([(0, 3.5, 0, 1.45), (0.9, 3.1, 0.3, 1.0), (-0.85, 3.2, -0.2, 1.05), (0.2, 3.3, -0.9, 1.0),
                                       (-0.3, 3.1, 0.9, 0.95), (0.3, 4.3, 0.1, 1.0), (-0.5, 4.0, -0.4, 0.8)]):
        leaves.append(ico(f'leaf{k}', (x, y, z), s, None, sub=3, noise=0.55, scale=(1, 0.8, 1)))
    # join leaves into one mesh (one draw call, one occlusion fade)
    bpy.ops.object.select_all(action='DESELECT')
    for o in leaves:
        o.select_set(True)
    bpy.context.view_layer.objects.active = leaves[0]
    bpy.ops.object.join()
    canopy = bpy.context.active_object
    canopy.name = 'leaves'
    bpy.ops.object.select_all(action='DESELECT')
    for o in trunk:
        o.select_set(True)
    bpy.context.view_layer.objects.active = trunk[0]
    bpy.ops.object.join()
    trunk = bpy.context.active_object
    trunk.name = 'trunk'
    set_parent(canopy, root)
    assign([trunk], m_bark())
    assign([canopy], m_leaves('#2C5520', '#477A2C', '#7BA444'))
    print('tree faces', stats([trunk, canopy]))
    bake_model('tree', [trunk, canopy], 1024, ao_strength=0.8)
    export_model('tree', root)

    # Pine
    reset()
    root = empty('pine')
    trunk = tube('trunk', [(0, -0.2, 0), (0, 2.5, 0), (0, 5.4, 0)], [0.26, 0.16, 0.03], root, sides=10)
    tiers = []
    for k, (y, r, h) in enumerate([(1.3, 1.7, 1.8), (2.3, 1.4, 1.7), (3.25, 1.05, 1.5), (4.1, 0.7, 1.3)]):
        bpy.ops.mesh.primitive_cone_add(vertices=14, radius1=r, radius2=0.05, depth=h, location=P(0, y + h / 2, 0))
        c = bpy.context.active_object
        c.name = f'tier{k}'
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.subdivide(number_cuts=3)
        bpy.ops.object.mode_set(mode='OBJECT')
        tex = bpy.data.textures.new(f'pn{k}', 'CLOUDS')
        tex.noise_scale = 0.35
        m = c.modifiers.new('d', 'DISPLACE')
        m.texture = tex
        m.strength = 0.25
        m.texture_coords = 'GLOBAL'
        apply_mods(c)
        bpy.context.view_layer.update()
        c.data.transform(c.matrix_world)
        c.matrix_world = c.matrix_world.Identity(4)
        for p in c.data.polygons:
            p.use_smooth = True
        tiers.append(c)
    bpy.ops.object.select_all(action='DESELECT')
    for o in tiers:
        o.select_set(True)
    bpy.context.view_layer.objects.active = tiers[0]
    bpy.ops.object.join()
    canopy = bpy.context.active_object
    canopy.name = 'leaves'
    set_parent(canopy, root)
    assign([trunk], m_bark())
    assign([canopy], m_leaves('#1C3A26', '#2C5233', '#4E7A48'))
    bake_model('pine', [trunk, canopy], 512, ao_strength=0.8)
    export_model('pine', root)

    # Grass tuft (hiding spots): curved, tapered blades, two-sided
    reset()
    root = empty('grass')
    rng = np.random.default_rng(11)
    verts, faces = [], []
    for k in range(46):
        a = rng.uniform(0, math.tau)
        r = math.sqrt(rng.uniform(0, 1)) * 0.75
        bx, bz = math.cos(a) * r, math.sin(a) * r
        h = rng.uniform(1.0, 1.9) * (1.15 - r * 0.4)
        lean = rng.uniform(0.15, 0.55) * h
        da = a + rng.uniform(-0.8, 0.8)
        w = rng.uniform(0.07, 0.11)
        side = (-math.sin(da), math.cos(da))
        base = len(verts)
        for i in range(6):
            t = i / 5
            off = lean * t * t
            cx, cy, cz = bx + math.cos(da) * off, h * t, bz + math.sin(da) * off
            ww = w * (1 - t) + 0.004
            verts.append((cx - side[0] * ww, cy, cz - side[1] * ww))
            verts.append((cx + side[0] * ww, cy, cz + side[1] * ww))
        for i in range(5):
            q = base + i * 2
            faces.append((q, q + 1, q + 3, q + 2))
    tuft = mesh_from('grassm', verts, faces, root)

    def m_grass():
        def build(n, b):
            sep = n('SeparateXYZ', Vector=_obj(n))
            g = n('TexNoise', Vector=_obj(n), Scale=4, Detail=3)
            c = ramp(n, _map(n, sep.outputs['Z'], 0.0, 1.7), [(0.0, hexcol('#1F3514')), (0.45, hexcol('#4A7A2A')), (1.0, hexcol('#A9C25E'))])
            c = mix(n, c, (0.8, 0.85, 0.7, 1), _map(n, g.outputs['Fac'], 0.4, 0.7), 'MULTIPLY')
            n.set(b.inputs['Base Color'], c)
            n.set(b.inputs['Roughness'], 0.6)
        m = proc_material('grass', build)
        m.use_backface_culling = False
        return m
    assign([tuft], m_grass())
    bake_model('grass', [tuft], 256, ao_strength=0.6, ao_samples=32)
    for m in bpy.data.materials:
        m.use_backface_culling = False
    export_model('grass', root)

    # Rocks
    for k in range(2):
        reset()
        root = empty('rock')
        r = ico('rockm', (0, 0.35, 0), 1.0, root, sub=4, noise=0.6 + k * 0.2, scale=(1, 0.65, 1.2), seed=k)
        bpy.ops.object.select_all(action='DESELECT')
        bpy.context.view_layer.objects.active = r
        r.select_set(True)
        m = r.modifiers.new('dec', 'DECIMATE')
        m.ratio = 0.35
        apply_mods(r)
        assign([r], m_rock('#8E877E'))
        bake_model(f'rock{k}', [r], 512, ao_strength=0.7)
        export_model(f'rock{k}', root)
