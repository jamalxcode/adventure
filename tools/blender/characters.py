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
from lib import (make_rig, skin, bind, bone_parent, P, reset, link, empty, set_parent, blob, finish_mesh, mesh_from, subsurf, solidify, apply_mods,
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
        n.set(b.inputs['Normal'], bump(n, strands.outputs['Fac'], 0.25, 0.02))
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

def bake_model(name, objs, size=1024, variants=None, ao_strength=0.9, ao_samples=64, uv_weights=None):
    """objs: meshes that already carry procedural materials. Bakes colour x AO, normal and roughness
    into one atlas and swaps in an exportable material. variants: {suffix: callable()} that re-assign
    procedural materials for alternate colour atlases (saved as extra JPGs in public/textures)."""
    uv_atlas(objs, weights=uv_weights)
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


DRAGON_SPINE = [(0, 1.55, -0.9), (0, 1.7, 0.2), (0, 2.0, 1.05), (0, 2.6, 1.5), (0, 3.15, 1.68), (0, 3.5, 1.9)]
DRAGON_TAIL = [(0, 1.55, -1.25), (0, 1.32, -1.95), (0, 1.05, -2.6), (0, 0.8, -3.25), (0, 0.62, -3.85), (0, 0.55, -4.45)]
DRAGON_TAIL_R = [0.44, 0.33, 0.24, 0.17, 0.11, 0.06]
DRAGON_LEGS = [(-0.5, 0.75, 0), (0.5, 0.75, 0), (-0.52, -0.95, 1), (0.52, -0.95, 1)]


def _wing_geo(s):
    sh, el, wr = (s * 0.42, 2.35, 0.5), (s * 1.35, 3.2, 0.2), (s * 2.25, 3.6, -0.3)
    tips = [(s * 3.2, 2.7, -0.95), (s * 2.75, 1.95, -1.4), (s * 2.0, 1.7, -1.45), (s * 1.3, 1.85, -1.25)]
    return sh, el, wr, tips


def _leg_geo(i):
    x, z, back = DRAGON_LEGS[i]
    X = x * 1.18
    if back:
        return back, [(X, 1.45, z), (X, 0.85, z + 0.3), (X, 0.42, z - 0.12), (X, 0.14, z + 0.08), (X, 0.06, z + 0.5)]
    return back, [(X, 1.6, z), (X * 1.04, 0.85, z - 0.05), (X * 1.04, 0.2, z + 0.08), (X * 1.04, 0.06, z + 0.5)]


def dragon_bones():
    sp, tp = DRAGON_SPINE, DRAGON_TAIL
    bones = [('droot', sp[0], sp[1], None), ('dchest', sp[1], sp[2], 'droot'),
             ('dneck0', sp[2], sp[3], 'dchest'), ('dneck1', sp[3], sp[4], 'dneck0'), ('dneck2', sp[4], sp[5], 'dneck1'),
             ('dhead', (0, 3.55, 1.95), (0, 3.62, 2.95), 'dneck2'), ('djaw', (0, 3.5, 2.05), (0, 3.42, 2.85), 'dhead')]
    for k in range(5):
        bones.append((f'dtail{k}', tp[k], tp[k + 1], 'droot' if k == 0 else f'dtail{k - 1}'))
    for side, s in (('L', -1), ('R', 1)):
        sh, el, wr, tips = _wing_geo(s)
        bones += [(f'dwing0{side}', sh, el, 'dchest'), (f'dwing1{side}', el, wr, f'dwing0{side}')]
        bones += [(f'dwf{side}{k}', wr, t, f'dwing1{side}') for k, t in enumerate(tips)]
    for i in range(4):
        back, pts = _leg_geo(i)
        names = ['a', 'b', 'c', 'd'] if back else ['a', 'b', 'd']
        par = 'droot' if back else 'dchest'
        for k, nm in enumerate(names):
            bones.append((f'dleg{i}{nm}', pts[k], pts[k + 1], par))
            par = f'dleg{i}{nm}'
    return bones


def build_dragon():
    """One skinned dragon (three colour atlases): continuous body, neck and tail on a spine, jointed legs, folding wings."""
    reset()
    root = empty('dragon')
    body = empty('dbody', (0, 0, 0), root)
    rig = make_rig('dragonrig', dragon_bones(), body)
    rng = np.random.default_rng(3)
    sc, hn, mb = [], [], []
    parts = []
    spine_bones = ['droot', 'dchest', 'dneck0', 'dneck1', 'dneck2', 'dtail0', 'dtail1', 'dtail2', 'dtail3', 'dtail4']

    trunk = blob('trunk', [
        dict(p=(0, 1.75, 0.65), R=0.68, s=(0.9, 1.0, 1.1)),
        dict(p=(0, 1.62, -0.15), R=0.66, s=(0.85, 0.92, 1.35)),
        dict(p=(0, 1.6, -0.95), R=0.56, s=(0.9, 0.95, 1.1)),
        dict(p=(0, 1.32, 0.3), R=0.5, s=(0.8, 0.6, 1.6)),
        *[dict(p=(s * 0.45, 1.8, 0.75), R=0.34) for s in (-1, 1)],
        *[dict(p=(s * 0.46, 1.55, -0.95), R=0.42, s=(0.8, 1.15, 1.2)) for s in (-1, 1)],
        *chain([(0, 1.95, 0.95), (0, 2.6, 1.5), (0, 3.15, 1.68), (0, 3.5, 1.9)], [0.45, 0.33, 0.27, 0.25]),
        *chain(DRAGON_TAIL, DRAGON_TAIL_R),
    ], res=0.032, decimate=7500)
    sc.append(trunk)
    parts.append((trunk, spine_bones))

    head = blob('skull', [
        dict(p=(0, 3.7, 2.02), R=0.3, s=(1.0, 0.82, 1.2)),
        dict(p=(0, 3.63, 2.42), R=0.22, s=(0.85, 0.72, 1.5)),
        dict(p=(0, 3.58, 2.78), R=0.16, s=(0.9, 0.7, 1.3)),
        *[dict(p=(s * 0.15, 3.82, 2.2), R=0.085, s=(1, 0.6, 2.4)) for s in (-1, 1)],     # brow ridges
        *[dict(p=(s * 0.21, 3.56, 2.05), R=0.15) for s in (-1, 1)],                      # cheeks
        *[dict(p=(s * 0.07, 3.68, 2.93), R=0.05) for s in (-1, 1)],                       # nostril bumps
        *[dict(p=(s * 0.075, 3.69, 2.99), R=0.026, neg=True) for s in (-1, 1)],          # nostrils
        *[dict(p=(s * 0.19, 3.75, 2.31), R=0.07, neg=True) for s in (-1, 1)],             # eye sockets
        dict(p=(0, 3.5, 2.6), R=0.13, s=(0.85, 0.35, 2.4), neg=True),                     # mouth line
    ], res=0.016, decimate=3200)
    jaw = blob('jawm', [
        dict(p=(0, 3.44, 2.15), R=0.2, s=(1.0, 0.6, 1.2)),
        dict(p=(0, 3.42, 2.5), R=0.16, s=(0.88, 0.5, 1.6)),
        dict(p=(0, 3.4, 2.78), R=0.1, s=(0.9, 0.55, 1.1)),
        dict(p=(0, 3.32, 2.2), R=0.07, s=(0.6, 1, 1.5)),
    ], res=0.016, decimate=1400)
    sc += [head, jaw]
    parts += [(head, ['dhead']), (jaw, ['djaw'])]
    for s in (-1, 1):
        for o in (tube(f'horn{s}', [(s * 0.16, 3.86, 1.97), (s * 0.3, 4.05, 1.66), (s * 0.36, 4.05, 1.28), (s * 0.32, 3.9, 1.0)], [0.09, 0.068, 0.04, 0.005]),
                  tube(f'horn2{s}', [(s * 0.26, 3.63, 1.88), (s * 0.44, 3.67, 1.64), (s * 0.53, 3.58, 1.42)], [0.055, 0.032, 0.004]),
                  tube(f'cheek{s}', [(s * 0.3, 3.5, 2.0), (s * 0.42, 3.42, 1.86), (s * 0.48, 3.3, 1.72)], [0.04, 0.025, 0.003]),
                  tube(f'fang{s}', [(s * 0.1, 3.53, 2.84), (s * 0.1, 3.38, 2.86)], [0.026, 0.003])):
            hn.append(o)
            parts.append((o, ['dhead']))
        for k in range(4):
            t = tube(f'tooth{s}{k}', [(s * 0.14, 3.52, 2.3 + k * 0.13), (s * 0.14, 3.43, 2.32 + k * 0.13)], [0.017, 0.002])
            hn.append(t); parts.append((t, ['dhead']))
            t = tube(f'ltooth{s}{k}', [(s * 0.13, 3.47, 2.36 + k * 0.13), (s * 0.13, 3.54, 2.38 + k * 0.13)], [0.014, 0.002])
            hn.append(t); parts.append((t, ['djaw']))
        t = tube(f'chin{s}', [(s * 0.06, 3.3, 2.3), (s * 0.08, 3.18, 2.2), (s * 0.08, 3.1, 2.05)], [0.03, 0.02, 0.003])
        hn.append(t); parts.append((t, ['djaw']))
    # a frill of spikes behind the skull
    for k, a in enumerate((-0.9, -0.45, 0, 0.45, 0.9)):
        t = tube(f'frill{k}', [(math.sin(a) * 0.22, 3.85, 1.85), (math.sin(a) * 0.34, 3.95 - abs(a) * 0.1, 1.6), (math.sin(a) * 0.4, 3.92 - abs(a) * 0.15, 1.42)], [0.04, 0.025, 0.003])
        hn.append(t); parts.append((t, ['dhead', 'dneck2']))

    # dorsal ridge: one row of spikes down neck, back and tail, sized by position
    ridge = [(0, 2.5, 0.95, 0.36), (0, 2.45, 0.5, 0.42), (0, 2.36, 0.05, 0.42), (0, 2.28, -0.4, 0.38), (0, 2.2, -0.85, 0.32)]
    for (y, z, r) in ((2.75, 1.35, 0.3), (3.0, 1.52, 0.27), (3.25, 1.62, 0.25), (3.5, 1.78, 0.24)):
        ridge.append((0, y + r * 0.7, z - 0.04, 0.24))
    for k in range(5):
        a, b2 = Vector(DRAGON_TAIL[k]), Vector(DRAGON_TAIL[k + 1])
        for f in (0.25, 0.75):
            m = a.lerp(b2, f)
            r = DRAGON_TAIL_R[k] + (DRAGON_TAIL_R[k + 1] - DRAGON_TAIL_R[k]) * f
            ridge.append((0, m.y + r * 0.8, m.z, 0.28 * r / 0.44 + 0.05))
    for k, (_, y, z, h) in enumerate(ridge):
        t = tube(f'ridge{k}', [(0, y - h * 0.4, z), (0, y + h * 0.5, z - h * 0.35), (0, y + h, z - h * 0.8)], [h * 0.26, h * 0.13, 0.004])
        hn.append(t); parts.append((t, spine_bones))
    tip = sheet('tailtip', [(0, 0.55, -4.35), (0, 0.98, -4.7), (0, 0.55, -5.15), (0, 0.18, -4.7)], None, thick=0.06, cuts=3)
    mb.append(tip); parts.append((tip, ['dtail4']))

    eyes = []
    for side, s in (('L', -1), ('R', 1)):
        eyes.append(ico('eye' + side, (s * 0.19, 3.75, 2.3), 0.062, None, sub=2, scale=(0.8, 0.85, 1.1)))
        sh, el, wr, tips = _wing_geo(s)
        wb = [f'dwing0{side}', f'dwing1{side}']
        arm = tube('warm' + side, [sh, el, wr], [0.11, 0.075, 0.055], None, smooth_pts=False)
        sc.append(arm); parts.append((arm, wb))
        for k, t in enumerate(tips):
            f = tube(f'wfinger{side}{k}', [wr, tuple(Vector(wr).lerp(Vector(t), 0.5) + Vector((0, 0.06, 0))), t], [0.05, 0.03, 0.01])
            sc.append(f); parts.append((f, [f'dwf{side}{k}']))
        c = tube('wclaw' + side, [wr, (s * 2.33, 3.85, -0.22), (s * 2.3, 3.92, -0.12)], [0.045, 0.02, 0.003])
        hn.append(c); parts.append((c, [f'dwing1{side}']))
        # scalloped trailing edge between the finger tips
        outline = [sh, el, wr, tips[0]]
        for a_, b_ in zip(tips, tips[1:]):
            m = Vector(a_).lerp(Vector(b_), 0.5)
            outline += [(m.x * 0.93, m.y + 0.2, m.z + 0.12), b_]
        outline += [(s * 0.85, 2.0, -0.95), (s * 0.47, 2.1, -0.55)]
        mem = sheet('wmem' + side, outline, None, thick=0.03, sag=0.14, cuts=7)
        mb.append(mem); parts.append((mem, ['dchest', 'droot'] + wb + [f'dwf{side}{k}' for k in range(4)]))

    for i in range(4):
        back, pts = _leg_geo(i)
        X, z = pts[0][0], DRAGON_LEGS[i][1]
        names = [f'dleg{i}{nm}' for nm in (['a', 'b', 'c', 'd'] if back else ['a', 'b', 'd'])]
        if back:
            elems = [dict(p=pts[0], R=0.42, s=(0.75, 1.15, 1.25)), *seg(pts[0], pts[1], 0.3, 0.2), *seg(pts[1], pts[2], 0.18, 0.13),
                     *seg(pts[2], pts[3], 0.13, 0.12), dict(p=(X, 0.1, z + 0.25), R=0.15, s=(1.05, 0.55, 1.7))]
        else:
            elems = [dict(p=pts[0], R=0.31, s=(0.8, 1.2, 1.0)), *seg((X, 1.4, z), pts[1], 0.23, 0.16), *seg(pts[1], pts[2], 0.15, 0.12),
                     dict(p=(pts[2][0], 0.1, z + 0.24), R=0.145, s=(1.05, 0.55, 1.6))]
        leg = blob(f'legm{i}', elems, res=0.028, decimate=1100)
        sc.append(leg); parts.append((leg, ['dchest' if not back else 'droot'] + names))
        fx = pts[-1][0]
        for c in (-1, 0, 1):
            cl = tube(f'claw{i}{c}', [(fx + c * 0.1, 0.1, z + 0.36), (fx + c * 0.12, 0.05, z + 0.5), (fx + c * 0.12, 0.0, z + 0.58)], [0.04, 0.025, 0.003])
            hn.append(cl); parts.append((cl, [names[-1]]))
        cl = tube(f'dewclaw{i}', [(fx - np.sign(X) * 0.12, 0.16, z + 0.05), (fx - np.sign(X) * 0.16, 0.05, z - 0.05)], [0.03, 0.003])
        hn.append(cl); parts.append((cl, [names[-1]]))

    # The shadow collar the Sorcerer forged (the game hides it once the dragon is free).
    bpy.ops.mesh.primitive_torus_add(major_radius=0.5, minor_radius=0.07, major_segments=40, minor_segments=10, location=P(0, 2.45, 1.4))
    collar = bpy.context.active_object
    collar.name = 'collar'
    collar.rotation_euler = (math.radians(-55), 0, 0)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    me = collar.data
    me.transform(collar.matrix_world)
    collar.matrix_world = collar.matrix_world.Identity(4)
    for v in me.vertices:
        v.co.z += 0.03 * math.sin(math.atan2(v.co.x, v.co.y) * 8)
    assign([collar], flat_material('collar', hexcol('#9B5CFF'), rough=0.3, emit=2.5))

    eye_mat = flat_material('dragon-eye', hexcol('#FFC93C'), rough=0.2, emit=2.0)
    assign(eyes, eye_mat)

    def paint(colours):
        base, belly, vein, _ = colours
        assign(sc, m_scales(base, belly))
        assign(mb, m_membrane(base, vein))
        assign(hn, m_horn())

    paint(DRAGON_COLOURS['gold'])
    allm = sc + mb + hn
    print('dragon faces', stats(allm + eyes + [collar]))
    bake_model('dragon', allm, 1024, uv_weights={head: 2.0, jaw: 1.5}, variants={
        'green': lambda: paint(DRAGON_COLOURS['green']),
        'red': lambda: paint(DRAGON_COLOURS['red']),
        'gold': lambda: paint(DRAGON_COLOURS['gold']),
    })
    for o, allowed in parts:
        skin(o, rig, allowed, power=5)
    bind([o for o, _ in parts], rig, 'dragonbody')
    for e in eyes:
        bone_parent(e, rig, 'dhead')
    bone_parent(collar, rig, 'dneck0')
    export_model('dragon', root)


# =====================================================================
# Hero
# =====================================================================

def _sep(n):
    return n('SeparateXYZ', Vector=_obj(n))


def _step(n, v, edge, soft=0.006):
    return _map(n, v, edge - soft, edge + soft)


def _near(n, pt, r, mirror=False):
    """1 within r of a point (game axes), fading out to 2r. mirror: match both sides (|x|)."""
    sep = _sep(n)
    x = _math(n, 'ABSOLUTE', sep.outputs['X']) if mirror else sep.outputs['X']
    v = n('CombineXYZ', X=x, Y=sep.outputs['Y'], Z=sep.outputs['Z']).outputs[0]
    q = P(*pt)
    if mirror:
        q.x = abs(q.x)
    d = n('VectorMath', _operation='DISTANCE')
    n.set(d.inputs[0], v)
    d.inputs[1].default_value = q
    return _map(n, d.outputs['Value'], r * 2, r)


def m_hero_body():
    """Skin, tunic, trousers, gloves and boots on one continuous body, chosen by region."""
    def build(n, b):
        sep = _sep(n)
        Z, ax = sep.outputs['Z'], _math(n, 'ABSOLUTE', sep.outputs['X'])
        arm = _step(n, ax, 0.236, 0.004)
        notarm = _math(n, 'SUBTRACT', 1.0, arm)
        torso = _math(n, 'MULTIPLY', notarm, _math(n, 'MULTIPLY', _step(n, Z, 0.98), _math(n, 'SUBTRACT', 1.0, _step(n, Z, 1.86))))
        sleeve = _math(n, 'MULTIPLY', arm, _step(n, Z, 1.46))
        glove = _math(n, 'MULTIPLY', arm, _math(n, 'SUBTRACT', 1.0, _step(n, Z, 1.2)))
        legs = _math(n, 'MULTIPLY', notarm, _math(n, 'SUBTRACT', 1.0, _step(n, Z, 0.98)))
        boots = _math(n, 'MULTIPLY', legs, _math(n, 'SUBTRACT', 1.0, _step(n, Z, 0.56)))
        trousers = _math(n, 'SUBTRACT', legs, boots)
        tunic = _math(n, 'ADD', torso, sleeve)
        band = lambda z0, z1: _math(n, 'MULTIPLY', _step(n, Z, z0, 0.003), _math(n, 'SUBTRACT', 1.0, _step(n, Z, z1, 0.003)))
        trim = _math(n, 'ADD', _math(n, 'MULTIPLY', notarm, _math(n, 'ADD', band(1.835, 1.865), band(0.985, 1.015))),
                     _math(n, 'MULTIPLY', arm, band(1.46, 1.485)), clamp=True)
        o = _obj(n)
        mottle = n('TexNoise', Vector=o, Scale=9, Detail=3)
        pores = n('TexNoise', Vector=o, Scale=160, Detail=3)
        w1 = n('TexWave', _wave_type='BANDS', _bands_direction='X', Vector=o, Scale=260, Distortion=0.4)
        w2 = n('TexWave', _wave_type='BANDS', _bands_direction='Z', Vector=o, Scale=260, Distortion=0.4)
        folds = n('TexNoise', Vector=o, Scale=5.0, Detail=2, Distortion=0.8)
        crack = n('TexVoronoi', _feature='DISTANCE_TO_EDGE', Vector=o, Scale=70)
        wear = n('TexNoise', Vector=o, Scale=14, Detail=6)
        skin = mix(n, hexcol('#D69E7A'), hexcol('#C97B66'), _map(n, mottle.outputs['Fac'], 0.45, 0.75, 0, 0.35))
        skin = mix(n, skin, hexcol('#D98270'), _math(n, 'MULTIPLY', _near(n, (0.076, 2.198, 0.103), 0.027, True), 0.4))
        skin = mix(n, skin, hexcol('#A65A4E'), _near(n, (0, 2.161, 0.136), 0.013))
        cloth = mix(n, hexcol('#2E5E9E'), hexcol('#183564'), _map(n, folds.outputs['Fac'], 0.35, 0.7))
        cloth = mix(n, cloth, hexcol('#C9A44A'), trim)
        trou = mix(n, hexcol('#4E4034'), hexcol('#2C241D'), _map(n, folds.outputs['Fac'], 0.35, 0.7))
        leath = mix(n, hexcol('#5A3822'), hexcol('#2E1C10'), _map(n, wear.outputs['Fac'], 0.4, 0.7))
        boot = mix(n, hexcol('#3E2616'), hexcol('#1E120A'), _map(n, wear.outputs['Fac'], 0.4, 0.7))
        c = mix(n, skin, cloth, tunic)
        c = mix(n, c, trou, trousers)
        c = mix(n, c, leath, glove)
        c = mix(n, c, boot, boots)
        n.set(b.inputs['Base Color'], c)
        clothm = _math(n, 'ADD', tunic, trousers)
        leatherm = _math(n, 'ADD', glove, boots)
        skinm = _math(n, 'SUBTRACT', 1.0, _math(n, 'ADD', clothm, leatherm), clamp=True)
        r = _math(n, 'ADD', _math(n, 'MULTIPLY', skinm, 0.5), _math(n, 'ADD', _math(n, 'MULTIPLY', clothm, 0.88), _math(n, 'MULTIPLY', leatherm, 0.5)))
        n.set(b.inputs['Roughness'], r)
        weave = _math(n, 'MULTIPLY', w1.outputs['Fac'], w2.outputs['Fac'])
        h = _math(n, 'MULTIPLY', clothm, _math(n, 'ADD', _math(n, 'MULTIPLY', weave, 0.04), _math(n, 'MULTIPLY', folds.outputs['Fac'], 2.0)))
        h = _math(n, 'ADD', h, _math(n, 'MULTIPLY', skinm, _math(n, 'MULTIPLY', pores.outputs['Fac'], 0.15)))
        h = _math(n, 'ADD', h, _math(n, 'MULTIPLY', leatherm, _map(n, crack.outputs['Distance'], 0, 0.08, 0, 0.5)))
        h = _math(n, 'ADD', h, _math(n, 'MULTIPLY', trim, 0.5))
        n.set(b.inputs['Normal'], bump(n, h, 0.35, 0.02))
    return proc_material('herobody', build)


HERO_BONES = [
    ('hips', (0, 1.08, 0), (0, 1.3, 0), None),
    ('spine', (0, 1.3, 0), (0, 1.56, 0), 'hips'),
    ('chest', (0, 1.56, 0), (0, 1.84, 0), 'spine'),
    ('neck', (0, 1.84, 0), (0, 2.0, 0.01), 'chest'),
    ('head', (0, 2.0, 0.01), (0, 2.38, 0.0), 'neck'),
    ('cape1', (0, 1.96, -0.21), (0, 1.48, -0.31), 'chest'),
    ('cape2', (0, 1.48, -0.31), (0, 0.98, -0.4), 'cape1'),
]
for _s, _n in ((-1, 'L'), (1, 'R')):
    HERO_BONES += [
        ('upArm' + _n, (_s * 0.205, 1.8, -0.01), (_s * 0.275, 1.48, 0.0), 'chest'),
        ('foreArm' + _n, (_s * 0.275, 1.48, 0.0), (_s * 0.29, 1.2, 0.03), 'upArm' + _n),
        ('hand' + _n, (_s * 0.29, 1.2, 0.03), (_s * 0.297, 1.03, 0.045), 'foreArm' + _n),
        ('thigh' + _n, (_s * 0.1, 1.1, 0.0), (_s * 0.11, 0.62, 0.02), 'hips'),
        ('shin' + _n, (_s * 0.11, 0.62, 0.02), (_s * 0.115, 0.12, 0.0), 'thigh' + _n),
        ('foot' + _n, (_s * 0.115, 0.12, 0.0), (_s * 0.115, 0.04, 0.16), 'shin' + _n),
    ]


HEAD_XF = [None]


def build_hero():
    """A skinned hero: one continuous body (clothes painted by region), sculpted face, hair locks and a cloak,
    on a skeleton the game animates bone by bone."""
    reset()
    root = empty('hero')
    rig = make_rig('herorig', HERO_BONES, root)
    parts = []  # (object, allowed bones)

    torso = blob('torso', [
        dict(p=(0, 1.15, 0), R=0.17, s=(1.25, 0.8, 0.85)),
        *[dict(p=(s * 0.08, 1.12, -0.05), R=0.1) for s in (-1, 1)],
        dict(p=(0, 1.38, 0.01), R=0.15, s=(1.15, 1.0, 0.78)),
        dict(p=(0, 1.62, 0.01), R=0.17, s=(1.35, 1.0, 0.8)),
        *[dict(p=(s * 0.08, 1.66, 0.07), R=0.09, s=(1.1, 0.8, 0.7)) for s in (-1, 1)],
        *[dict(p=(s * 0.21, 1.78, -0.01), R=0.09) for s in (-1, 1)],
        *[dict(p=(s * 0.09, 1.86, -0.02), R=0.075) for s in (-1, 1)],
        *seg((0, 1.84, 0), (0, 2.02, 0.0), 0.076, 0.07),
        dict(p=(0, 1.02, 0), R=0.2, s=(1.2, 0.42, 0.95)),
    ], res=0.012, decimate=3200)
    parts.append((torso, ['hips', 'spine', 'chest', 'neck']))

    head = blob('headm', [
        dict(p=(0, 2.3, -0.015), R=0.14, s=(0.88, 1.0, 1.0)),
        dict(p=(0, 2.235, 0.03), R=0.105, s=(0.85, 0.92, 0.9)),
        dict(p=(0, 2.172, 0.045), R=0.08, s=(1.0, 0.62, 0.9)),
        dict(p=(0, 2.138, 0.09), R=0.029),
        *[dict(p=(s * 0.068, 2.255, 0.088), R=0.034) for s in (-1, 1)],
        *[dict(p=(s * 0.043, 2.31, 0.114), R=0.021, s=(1.4, 0.5, 0.8)) for s in (-1, 1)],
        *seg((0, 2.3, 0.124), (0, 2.262, 0.138), 0.011, 0.013),
        dict(p=(0, 2.254, 0.141), R=0.015),
        *[dict(p=(s * 0.014, 2.248, 0.133), R=0.01) for s in (-1, 1)],
        dict(p=(0, 2.212, 0.124), R=0.017, s=(1.5, 0.5, 0.8)),
        dict(p=(0, 2.2, 0.119), R=0.016, s=(1.3, 0.6, 0.8)),
        *[dict(p=(s * 0.042, 2.279, 0.121), R=0.016, neg=True) for s in (-1, 1)],
        *[dict(p=(s * 0.042, 2.291, 0.11), R=0.019, s=(1.15, 0.55, 0.95)) for s in (-1, 1)],
        *[dict(p=(s * 0.042, 2.264, 0.11), R=0.016, s=(1.1, 0.4, 0.9)) for s in (-1, 1)],
        *[dict(p=(s * 0.135, 2.265, -0.01), R=0.028, s=(0.35, 1.25, 0.75)) for s in (-1, 1)],
        dict(p=(0, 2.08, -0.01), R=0.065),
    ], res=0.005, decimate=3800)
    parts.append((head, ['head', 'neck']))

    for side, s in (('L', -1), ('R', 1)):
        armm = blob('arm' + side, [
            *seg((s * 0.205, 1.8, -0.01), (s * 0.27, 1.5, 0.0), 0.068, 0.054),
            dict(p=(s * 0.275, 1.48, 0.0), R=0.049),
            *seg((s * 0.277, 1.46, 0.005), (s * 0.29, 1.22, 0.03), 0.052, 0.037),
            dict(p=(s * 0.295, 1.13, 0.04), R=0.04, s=(0.55, 1.1, 1.0)),
            dict(p=(s * 0.296, 1.065, 0.045), R=0.032, s=(0.5, 1.2, 0.95)),
            *seg((s * 0.282, 1.15, 0.065), (s * 0.28, 1.1, 0.085), 0.016, 0.014),
        ], res=0.008, decimate=1300)
        parts.append((armm, ['chest', 'upArm' + side, 'foreArm' + side, 'hand' + side]))
        leg = blob('leg' + side, [
            *seg((s * 0.1, 1.12, 0.0), (s * 0.11, 0.65, 0.01), 0.1, 0.072),
            dict(p=(s * 0.11, 0.62, 0.025), R=0.064),
            dict(p=(s * 0.11, 0.45, -0.025), R=0.064),
            *seg((s * 0.11, 0.6, 0.015), (s * 0.115, 0.15, 0.0), 0.064, 0.05),
            dict(p=(s * 0.115, 0.06, 0.05), R=0.056, s=(0.85, 0.62, 1.9)),
            dict(p=(s * 0.115, 0.54, 0.0), R=0.064, s=(1, 0.35, 1)),
        ], res=0.01, decimate=1400)
        parts.append((leg, ['thigh' + side, 'shin' + side, 'foot' + side]))

    body_objs = [p for p, _ in parts]
    # hair: a cap plus swept locks
    hair = [blob('haircap', [dict(p=(0, 2.36, -0.045), R=0.15, s=(0.98, 0.78, 1.04)),
                             dict(p=(0, 2.28, -0.085), R=0.135, s=(0.95, 0.85, 0.8))], res=0.007, decimate=1200)]
    c = Vector((0, 2.33, -0.03))

    def d(phi, th):
        phi, th = math.radians(phi), math.radians(th)
        return Vector((math.sin(th) * math.cos(phi), math.sin(phi), math.cos(th) * math.cos(phi)))
    k = 0
    for phi in (74, 58, 42, 26):
        for th in range(-180, 180, 30 if phi > 70 else 20):
            if phi < 70 and -62 < th < 62:
                continue
            th += (k % 3) * 6
            a = c + d(phi, th) * 0.15
            m = c + d(phi - 16, th + 5) * 0.162
            t = c + d(phi - 32, th + 9) * 0.162
            hair.append(tube(f'lock{k}', [tuple(a), tuple(m), tuple(t)], [0.022, 0.018, 0.003], None, sides=6))
            k += 1
    for th in (-50, -30, -10, 10, 30):
        a = c + d(80, th * 0.3) * 0.15
        m = c + d(58, th) * 0.163
        t = c + d(42, th + 22) * 0.16
        hair.append(tube(f'fringe{k}', [tuple(a), tuple(m), tuple(t)], [0.024, 0.019, 0.003], None, sides=6))
        k += 1
    for s in (-1, 1):
        hair.append(tube(f'brow{s}', [(s * 0.02, 2.314, 0.134), (s * 0.046, 2.321, 0.132), (s * 0.072, 2.315, 0.12)], [0.007, 0.007, 0.004], None, sides=6))

    # Lower the head a little and scale it up slightly (a shorter neck reads better from the game camera).
    from mathutils import Matrix
    piv = P(0, 2.02, 0)
    xf = Matrix.Translation(piv + Vector((0, 0, -0.06))) @ Matrix.Scale(1.08, 4) @ Matrix.Translation(-piv)
    for o in [head] + hair:
        o.data.transform(xf)
    HEAD_XF[0] = xf

    belt = []
    bpy.ops.mesh.primitive_torus_add(major_radius=0.2, minor_radius=0.022, major_segments=40, minor_segments=8, location=P(0, 1.2, 0.0))
    bt = bpy.context.active_object
    bt.name = 'belt'
    bt.scale = (1.1, 0.8, 0.9)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    belt.append(bt)
    belt.append(blob('pouch', [dict(p=(-0.17, 1.13, 0.12), R=0.045, s=(0.8, 1.1, 0.7))], res=0.008, decimate=200))
    buckle = blob('buckle', [dict(p=(0, 1.2, 0.18), R=0.026, s=(1.2, 1, 0.45))], res=0.006, decimate=150)
    cloak_outline = [(-0.14, 1.86, 0.09), (-0.22, 1.9, -0.06), (-0.2, 1.93, -0.18), (0, 1.95, -0.21), (0.2, 1.93, -0.18), (0.22, 1.9, -0.06), (0.14, 1.86, 0.09), (0.34, 1.0, -0.38), (0.1, 0.95, -0.42),
                     (-0.1, 0.95, -0.42), (-0.34, 1.0, -0.38)]
    cloak = sheet('cloak', cloak_outline, None, thick=0.018, sag=0.03, cuts=6)
    collar = blob('clasps', [dict(p=(s * 0.14, 1.86, 0.09), R=0.026, s=(1, 1, 0.5)) for s in (-1, 1)], res=0.006, decimate=200)

    eyes = []
    for s in (-1, 1):
        eyes.append(ico('eyewhite', (s * 0.042, 2.278, 0.101), 0.02, None, sub=3))
        eyes.append(ico('iris', (s * 0.042, 2.278, 0.1155), 0.012, None, sub=2, scale=(1, 1, 0.45)))
        eyes.append(ico('pupil', (s * 0.042, 2.278, 0.1195), 0.0058, None, sub=1, scale=(1, 1, 0.45)))

    for e in eyes:
        e.data.transform(HEAD_XF[0])
    assign(body_objs, m_hero_body())
    assign(hair, m_hair('#4A2E1C', '#7A4A2A'))
    assign(belt, m_leather('#4E3020'))
    assign([buckle], m_metal('#C9A44A'))
    assign([cloak], m_cloth('#A3302A', '#6E1C1A', weave=180, name='cloak'))
    assign([collar], m_metal('#C9A44A'))
    assign([e for e in eyes if e.name.startswith('eyewhite')], flat_material('eye-white', hexcol('#E6E1D8'), rough=0.1))
    assign([e for e in eyes if e.name.startswith('iris')], flat_material('iris', hexcol('#4A6A3A'), rough=0.1))
    assign([e for e in eyes if e.name.startswith('pupil')], flat_material('pupil', hexcol('#0A0806'), rough=0.05))
    baked = body_objs + hair + belt + [buckle, cloak, collar]
    print('hero faces', stats(baked + eyes))
    bake_model('hero', baked, 1024, uv_weights={head: 3.0, **{h: 1.5 for h in hair}})

    for o, allowed in parts:
        skin(o, rig, allowed)
    for o in hair + [head]:
        skin(o, rig, ['head', 'neck'] if o is head else ['head'])
    for o in belt + [buckle]:
        skin(o, rig, ['hips'])
    skin(cloak, rig, ['chest', 'cape1', 'cape2'], power=4)
    skin(collar, rig, ['chest'])
    bind(baked, rig, 'herobody')
    for e in eyes:
        bone_parent(e, rig, 'head')
    for name, pt in (('carry', (0.297, 1.0, 0.16)), ('sword-slot', (0.297, 1.04, 0.06))):
        bone_parent(empty(name, pt), rig, 'handR')
    export_model('hero', root)


# =====================================================================
# Karl the Kameleon
# =====================================================================

def m_karl():
    def build(n, b):
        o = _obj(n)
        tub = n('TexVoronoi', Vector=o, Scale=90)
        big = n('TexVoronoi', Vector=o, Scale=22)
        bands = n('TexWave', _wave_type='BANDS', _bands_direction='Y', Vector=o, Scale=4.0, Distortion=5.0, Detail=3)
        spots = n('TexNoise', Vector=o, Scale=6, Detail=4)
        sep = _sep(n)
        stripe = _math(n, 'MULTIPLY', _map(n, sep.outputs['Z'], 0.66, 0.7), _math(n, 'SUBTRACT', 1.0, _map(n, sep.outputs['Z'], 0.74, 0.78)))
        c = mix(n, hexcol('#DDE8C8'), hexcol('#A8C48A'), _map(n, bands.outputs['Fac'], 0.3, 0.7))
        c = mix(n, c, hexcol('#F4F1DC'), _math(n, 'ADD', _down(n), _math(n, 'MULTIPLY', stripe, 0.8), clamp=True))
        c = mix(n, c, (0.72, 0.74, 0.7, 1), _map(n, spots.outputs['Fac'], 0.55, 0.65, 0, 1), 'MULTIPLY')
        c = mix(n, c, (0.75, 0.75, 0.75, 1), _map(n, tub.outputs['Distance'], 0.35, 0.0, 0, 0.5), 'MULTIPLY')
        c = mix(n, c, (0.85, 0.85, 0.85, 1), _map(n, big.outputs['Distance'], 0.0, 0.3, 0.6, 0), 'MULTIPLY')
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], 0.45)
        h = _math(n, 'ADD', _map(n, tub.outputs['Distance'], 0, 0.5, 1, 0), _math(n, 'MULTIPLY', _map(n, big.outputs['Distance'], 0, 0.5, 1, 0), 0.6))
        n.set(b.inputs['Normal'], bump(n, h, 0.55, 0.012))
    return proc_material('karlskin', build)


def _karl_tail_points():
    pts = []
    for i in range(30):
        t = i / 29
        a = t * math.pi * 3.0
        r = 0.42 * (1 - t * 0.78)
        pts.append((0, 0.42 + math.cos(a) * r * 0.9 + (1 - t) * 0.18, -0.92 - math.sin(a) * r * 0.9 + t * 0.2 - (1 - t) * 0.1))
    pts[0] = (0, 0.78, -0.5)
    pts[1] = (0, 0.76, -0.62)
    return pts


def build_karl():
    """Karl the Kameleon, skinned: one body with turret eyes, grasping feet and a curling tail."""
    reset()
    root = empty('karl')
    tp = _karl_tail_points()
    bones = [('kspine', (0, 0.8, -0.5), (0, 0.86, 0.38), None),
             ('khead', (0, 0.88, 0.4), (0, 0.92, 1.02), 'kspine')]
    for side, s in (('L', -1), ('R', 1)):
        bones.append(('keye' + side, (s * 0.16, 1.0, 0.78), (s * 0.3, 1.01, 0.82), 'khead'))
    legs = [(-1, 0.32), (1, 0.32), (-1, -0.36), (1, -0.36)]
    for i, (x, z) in enumerate(legs):
        bones.append((f'kleg{i}', (x * 0.14, 0.72, z), (x * 0.34, 0.42, z + 0.06), 'kspine'))
        bones.append((f'kfoot{i}', (x * 0.34, 0.42, z + 0.06), (x * 0.3, 0.06, z + 0.1), f'kleg{i}'))
    ti = [0, 5, 10, 16, 24]
    for k in range(4):
        bones.append((f'ktail{k}', tp[ti[k]], tp[ti[k + 1]], 'kspine' if k == 0 else f'ktail{k - 1}'))
    rig = make_rig('karlrig', bones, root)
    parts = []
    body = blob('kb', [
        dict(p=(0, 0.8, -0.1), R=0.4, s=(0.6, 1.0, 1.3)),
        dict(p=(0, 0.88, 0.32), R=0.3, s=(0.62, 1.0, 1.0)),
        dict(p=(0, 0.72, -0.42), R=0.24, s=(0.6, 0.95, 1.0)),
        *[dict(p=(0, 1.17 - abs(z + 0.05) * 0.28, z), R=0.045, s=(0.6, 1.2, 0.8)) for z in (-0.45, -0.3, -0.15, 0.0, 0.15, 0.3)],
        dict(p=(0, 0.98, 0.72), R=0.26, s=(0.72, 0.95, 1.1)),
        dict(p=(0, 0.88, 0.97), R=0.13, s=(0.75, 0.75, 1.2)),
        dict(p=(0, 1.22, 0.55), R=0.16, s=(0.3, 1.0, 1.35)),
        dict(p=(0, 0.79, 0.76), R=0.14, s=(0.7, 0.7, 1.1)),
        *seg((-0.1, 0.875, 0.8), (0, 0.86, 1.07), 0.012, 0.012, neg=True),
        *seg((0.1, 0.875, 0.8), (0, 0.86, 1.07), 0.012, 0.012, neg=True),
        *[dict(p=(s * 0.05, 0.92, 1.1), R=0.012, neg=True) for s in (-1, 1)],
    ], res=0.018, decimate=4000)
    parts.append((body, ['kspine', 'khead']))
    turrets, pupils = [], []
    for side, s in (('L', -1), ('R', 1)):
        tu = blob('kturret' + side, [dict(p=(s * 0.2, 1.0, 0.79), R=0.11, s=(1.0, 1.0, 1.0)),
                                     dict(p=(s * 0.27, 1.005, 0.81), R=0.07)], res=0.01, decimate=600)
        parts.append((tu, ['keye' + side]))
        turrets.append(tu)
        pupils.append((ico('kpupil' + side, (s * 0.336, 1.006, 0.826), 0.026, None, sub=2, scale=(0.5, 1, 1)), 'keye' + side))
    for i, (x, z) in enumerate(legs):
        f = (x * 0.31, 0.05, z + 0.1)
        leg = blob(f'kleg{i}m', [*seg((x * 0.12, 0.74, z), (x * 0.34, 0.43, z + 0.06), 0.075, 0.055),
                                 *seg((x * 0.34, 0.43, z + 0.06), (x * 0.31, 0.08, z + 0.1), 0.05, 0.04),
                                 *seg(f, (f[0] + x * 0.05, 0.03, f[2] + 0.08), 0.032, 0.024),
                                 *seg(f, (f[0] - x * 0.05, 0.03, f[2] - 0.04), 0.03, 0.022)], res=0.012, decimate=700)
        parts.append((leg, ['kspine', f'kleg{i}', f'kfoot{i}']))
    tail = tube('ktailm', tp, [0.13 * (1 - i / 30) + 0.018 for i in range(30)], None, sides=10)
    parts.append((tail, ['kspine', 'ktail0', 'ktail1', 'ktail2', 'ktail3']))
    objs = [p for p, _ in parts]
    assign(objs, m_karl())
    pm = flat_material('kpupil', hexcol('#16120E'), rough=0.05)
    for pu, _ in pupils:
        assign([pu], pm)
    print('karl faces', stats(objs + [p for p, _ in pupils]))
    bake_model('karl', objs, 1024, uv_weights={body: 1.4})
    for o, allowed in parts:
        skin(o, rig, allowed, power=5)
    bind(objs, rig, 'karlbody')
    for pu, bone in pupils:
        bone_parent(pu, rig, bone)
    export_model('karl', root)


# =====================================================================
# Shadow Sorcerer
# =====================================================================

def m_robe():
    """Deep violet robe with vertical folds, an embroidered hem band and a gold stripe down the front."""
    def build(n, b):
        o = _obj(n)
        sep = _sep(n)
        Z, ax = sep.outputs['Z'], _math(n, 'ABSOLUTE', sep.outputs['X'])
        st = n('Mapping', Vector=o, Scale=(4.0, 4.0, 0.6))
        folds = n('TexNoise', Vector=st.outputs[0], Scale=2.2, Detail=4, Distortion=0.7)
        velvet = n('TexNoise', Vector=o, Scale=140, Detail=2)
        runes = n('TexWave', _wave_type='RINGS', Vector=o, Scale=9, Distortion=6, Detail=2)
        front = _math(n, 'MULTIPLY', _map(n, sep.outputs['Y'], -0.1, -0.3), _math(n, 'SUBTRACT', 1.0, _step(n, ax, 0.03, 0.006)))
        front = _math(n, 'MULTIPLY', front, _math(n, 'SUBTRACT', 1.0, _step(n, Z, 2.3, 0.01)))
        hem = _math(n, 'MULTIPLY', _step(n, Z, 0.42, 0.01), _math(n, 'SUBTRACT', 1.0, _step(n, Z, 0.6, 0.01)))
        gold = _math(n, 'ADD', front, _math(n, 'MULTIPLY', hem, _map(n, runes.outputs['Fac'], 0.45, 0.55)), clamp=True)
        edge = _math(n, 'ADD', _math(n, 'MULTIPLY', _step(n, Z, 0.4, 0.006), _math(n, 'SUBTRACT', 1.0, _step(n, Z, 0.43, 0.006))),
                     _math(n, 'MULTIPLY', _step(n, Z, 0.59, 0.006), _math(n, 'SUBTRACT', 1.0, _step(n, Z, 0.62, 0.006))))
        gold = _math(n, 'ADD', gold, edge, clamp=True)
        c = mix(n, hexcol('#3B2358'), hexcol('#140A22'), _map(n, folds.outputs['Fac'], 0.32, 0.68))
        c = mix(n, c, (0.85, 0.85, 0.9, 1), _map(n, velvet.outputs['Fac'], 0.3, 0.7, 0, 0.5), 'MULTIPLY')
        c = mix(n, c, hexcol('#0A0610'), _map(n, Z, 0.35, -0.3))
        c = mix(n, c, hexcol('#B8903E'), gold)
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], _map(n, gold, 0, 1, 0.8, 0.35))
        n.set(b.inputs['Normal'], bump(n, _math(n, 'ADD', _math(n, 'MULTIPLY', folds.outputs['Fac'], 3.0), _math(n, 'MULTIPLY', gold, 0.4)), 0.6, 0.03))
    return proc_material('robe', build)


def m_iron(col='#3E3850'):
    def build(n, b):
        o = _obj(n)
        g = n('TexNoise', Vector=o, Scale=25, Detail=8)
        pits = n('TexVoronoi', Vector=o, Scale=70)
        c = mix(n, hexcol(col), (0.55, 0.55, 0.6, 1), g.outputs['Fac'], 'MULTIPLY')
        c = mix(n, c, hexcol('#8A7AA8'), _math(n, 'MULTIPLY', _up(n), 0.35))
        n.set(b.inputs['Base Color'], c)
        n.set(b.inputs['Roughness'], _map(n, g.outputs['Fac'], 0.3, 0.7, 0.3, 0.55))
        n.set(b.inputs['Normal'], bump(n, _math(n, 'ADD', g.outputs['Fac'], _map(n, pits.outputs['Distance'], 0, 0.3, -0.5, 0)), 0.3, 0.01))
    return proc_material('iron', build)


SORC_BONES = [
    ('sroot', (0, 1.5, 0), (0, 1.9, 0), None),
    ('sspine', (0, 1.9, 0), (0, 2.3, 0), 'sroot'),
    ('schest', (0, 2.3, 0), (0, 2.6, 0), 'sspine'),
    ('shead', (0, 2.6, 0), (0, 3.25, 0), 'schest'),
    ('shem0', (0, 1.5, 0), (0, 0.8, 0), 'sroot'),
    ('shem1', (0, 0.8, 0), (0, -0.3, 0), 'shem0'),
]
for _side, _s in (('L', -1), ('R', 1)):
    SORC_BONES += [
        ('sUpArm' + _side, (_s * 0.45, 2.38, 0), (_s * 0.66, 1.92, 0.12), 'schest'),
        ('sForeArm' + _side, (_s * 0.66, 1.92, 0.12), (_s * 0.82, 1.54, 0.34), 'sUpArm' + _side),
        ('sHand' + _side, (_s * 0.82, 1.54, 0.34), (_s * 0.88, 1.3, 0.44), 'sForeArm' + _side),
    ]


def build_sorcerer():
    """The Shadow Sorcerer, skinned: hooded robe with a smoky tattered hem, spiked pauldrons, bony hands, a staff."""
    reset()
    root = empty('sorcerer')
    body = empty('sbody', (0, 0, 0), root)
    rig = make_rig('sorcrig', SORC_BONES, body)
    rng = np.random.default_rng(7)
    drips = []
    for k in range(22):
        a = k * math.tau / 22 + rng.uniform(-0.08, 0.08)
        r0, r1 = 0.84, 0.9 + rng.uniform(0, 0.12)
        y1 = -0.05 - rng.uniform(0, 0.32)
        drips += seg((math.sin(a) * r0, 0.42, math.cos(a) * r0 * 0.84), (math.sin(a) * r1, y1, math.cos(a) * r1 * 0.84), 0.11, 0.025)
    robe = blob('robe', [
        dict(p=(0, 2.22, 0.0), R=0.33, s=(1.3, 0.95, 0.8)),
        *seg((0, 2.1, 0), (0, 1.45, 0), 0.32, 0.4, s=(1, 1, 0.82)),
        *seg((0, 1.45, 0), (0, 0.45, 0), 0.4, 0.84, s=(1, 1, 0.84)),
        *[dict(p=(s * 0.38, 2.34, 0), R=0.15) for s in (-1, 1)],
        dict(p=(0, 2.45, -0.02), R=0.14, s=(1.6, 0.6, 1.0)),
        *drips,
    ], res=0.022, decimate=7000)
    hood = blob('hood', [
        dict(p=(0, 2.86, -0.03), R=0.33, s=(0.95, 1.05, 1.1)),
        *seg((0, 3.02, -0.12), (0, 3.32, -0.42), 0.17, 0.03),
        dict(p=(0, 2.57, -0.04), R=0.3, s=(1.25, 0.4, 1.05)),
        dict(p=(0, 2.83, 0.27), R=0.23, s=(0.8, 1.08, 0.8), neg=True),
    ], res=0.016, decimate=3000)
    parts = [(robe, ['sroot', 'sspine', 'schest', 'shem0', 'shem1']), (hood, ['shead'])]
    sleeves, hands, mantle, spikes = [], [], [], []
    for side, s in (('L', -1), ('R', 1)):
        sl = blob('sleeve' + side, [
            *seg((s * 0.43, 2.36, 0), (s * 0.66, 1.92, 0.12), 0.12, 0.12),
            *seg((s * 0.66, 1.92, 0.12), (s * 0.8, 1.58, 0.32), 0.125, 0.22),
            dict(p=(s * 0.83, 1.52, 0.36), R=0.15, neg=True),
        ], res=0.016, decimate=1200)
        parts.append((sl, ['schest', 'sUpArm' + side, 'sForeArm' + side]))
        sleeves.append(sl)
        hand = [dict(p=(s * 0.845, 1.45, 0.4), R=0.085, s=(0.6, 1.15, 0.8)), *seg((s * 0.79, 1.58, 0.33), (s * 0.84, 1.47, 0.4), 0.05, 0.058)]
        fingers = []
        if s > 0:   # right hand grips the staff
            for k in range(4):
                y = 1.48 - k * 0.032
                fingers.append(tube(f'fing{side}{k}', [(0.86, y, 0.4), (0.93, y, 0.355), (0.995, y, 0.41), (0.96, y, 0.475)], [0.022, 0.02, 0.017, 0.012], None, sides=6))
            fingers.append(tube(f'thumb{side}', [(0.85, 1.5, 0.44), (0.9, 1.52, 0.49), (0.93, 1.5, 0.5)], [0.024, 0.019, 0.012], None, sides=6))
        else:       # left hand open, long bony fingers
            for k in range(4):
                dz = (k - 1.5) * 0.034
                fingers.append(tube(f'fing{side}{k}', [(-0.85, 1.4, 0.4 + dz), (-0.88, 1.29, 0.45 + dz * 1.4), (-0.9, 1.18, 0.49 + dz * 1.7), (-0.89, 1.09, 0.52 + dz * 1.9)],
                                    [0.021, 0.018, 0.014, 0.006], None, sides=6))
            fingers.append(tube(f'thumb{side}', [(-0.81, 1.46, 0.45), (-0.79, 1.38, 0.52), (-0.78, 1.32, 0.55)], [0.022, 0.017, 0.007], None, sides=6))
        hb = blob('hand' + side, hand, res=0.01, decimate=500)
        for o in [hb] + fingers:
            parts.append((o, ['sHand' + side] if o is not hb else ['sForeArm' + side, 'sHand' + side]))
        hands += [hb] + fingers
        pd = blob('pauldron' + side, [dict(p=(s * 0.46, 2.45, 0), R=0.25, s=(1.15, 0.42, 1.15)),
                                      dict(p=(s * 0.56, 2.38, 0), R=0.2, s=(0.85, 0.4, 1.05)), dict(p=(s * 0.4, 2.5, 0), R=0.12, s=(1, 0.5, 1))], res=0.012, decimate=900)
        parts.append((pd, ['schest']))
        mantle.append(pd)
        for k, (dz, h) in enumerate(((-0.12, 0.34), (0.0, 0.46), (0.12, 0.3))):
            sp = tube(f'spike{side}{k}', [(s * 0.5, 2.55, dz), (s * 0.62, 2.55 + h * 0.6, dz - 0.04), (s * 0.7, 2.55 + h, dz - 0.1)], [0.05, 0.03, 0.002], None, sides=8)
            parts.append((sp, ['schest']))
            spikes.append(sp)
    bpy.ops.mesh.primitive_torus_add(major_radius=0.45, minor_radius=0.04, major_segments=48, minor_segments=8, location=P(0, 1.62, 0.0))
    sash = bpy.context.active_object
    sash.name = 'sash'
    sash.scale = (1.0, 0.86, 1.0)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    knot = blob('knot', [dict(p=(-0.16, 1.6, 0.4), R=0.055), *seg((-0.17, 1.57, 0.42), (-0.22, 1.1, 0.55), 0.032, 0.02),
                         *seg((-0.15, 1.57, 0.42), (-0.1, 1.18, 0.54), 0.032, 0.02)], res=0.01, decimate=400)
    setting = blob('setting', [dict(p=(0, 2.2, 0.27), R=0.07, s=(1, 1.25, 0.4))], res=0.008, decimate=300)
    parts += [(sash, ['sroot']), (knot, ['sroot', 'shem0']), (setting, ['schest'])]
    # The staff: a gnarled pole with a claw of prongs holding the orb.
    staff = empty('staff', (0.92, 1.45, 0.42), body)
    pole_pts = [(0.92 + rng.uniform(-0.025, 0.025), y, 0.42 + rng.uniform(-0.025, 0.025)) for y in np.linspace(-0.15, 3.3, 9)]
    W = [tube('pole', pole_pts, [0.05, 0.055, 0.05, 0.052, 0.05, 0.055, 0.06, 0.065, 0.075], None, sides=10)]
    for k in range(4):
        a = k * math.tau / 4 + 0.4
        W.append(tube(f'prong{k}', [(0.92, 3.25, 0.42), (0.92 + math.cos(a) * 0.2, 3.45, 0.42 + math.sin(a) * 0.2),
                                    (0.92 + math.cos(a) * 0.24, 3.66, 0.42 + math.sin(a) * 0.24), (0.92 + math.cos(a + 0.5) * 0.1, 3.88, 0.42 + math.sin(a + 0.5) * 0.1)],
                      [0.04, 0.03, 0.022, 0.003], None, sides=8))
    orb = ico('orb', (0.92, 3.64, 0.42), 0.19, None, sub=3)
    void = ico('face', (0, 2.83, 0.05), 0.25, None, sub=3, scale=(0.85, 1.0, 0.7))
    eyes = [ico('seye', (s * 0.08, 2.88, 0.21), 0.034, None, sub=2, scale=(1.4, 0.55, 0.5)) for s in (-1, 1)]
    gem = ico('gem', (0, 2.2, 0.3), 0.045, None, sub=2, scale=(1, 1.3, 0.6))

    assign([robe, hood] + sleeves, m_robe())
    assign(hands, m_skin('#A89CB8', '#6B5A8E'))
    assign(mantle, m_iron())
    assign(spikes, m_horn('#2A2236', '#9A8AB8'))
    assign([sash, knot], m_cloth('#7A4FB0', '#3A2258', weave=200, name='sash'))
    assign([setting], m_iron('#B8903E'))
    assign(W, m_wood('#3A2A20'))
    assign([void], flat_material('void', hexcol('#040306'), rough=1.0))
    assign(eyes, flat_material('seye', hexcol('#D08CFF'), rough=0.2, emit=6.0))
    assign([orb], flat_material('orb', hexcol('#C77DFF'), rough=0.1, emit=2.0))
    assign([gem], flat_material('gem', hexcol('#B46CFF'), rough=0.05, emit=3.0))
    baked = [o for o, _ in parts]
    print('sorcerer faces', stats(baked + W + eyes + [void, orb, gem]))
    bake_model('sorcerer', baked + W, 1024, uv_weights={hood: 1.3, **{h: 2.0 for h in hands}})
    for o, allowed in parts:
        skin(o, rig, allowed, power=5)
    bind(baked, rig, 'sorcbody')
    for o in W + [orb]:
        set_parent(o, staff)
    bone_parent(staff, rig, 'sHandR')
    for o in eyes + [void]:
        bone_parent(o, rig, 'shead')
    bone_parent(gem, rig, 'schest')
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
