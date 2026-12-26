"""Seamless ground, wall and material textures, baked in Blender (Cycles) to public/textures/.

Every pattern is evaluated on a 4D torus (cos/sin of U and V), so it repeats with no seam.
Run: python tools/blender/build.py textures
"""
import math
import os
import shutil
import bpy
from lib import (reset, link, Nodes, proc_material, hexcol, mix, ramp, bump, _bake_into, pixels, save_jpg,
                 OUT_TEX, WORK)

SIZE = 512
TAU = math.tau


def torus(n, freq):
    """Periodic 4D coordinates for a pattern that repeats `freq` times across the tile: (vector, w)."""
    uv = n('TexCoord').outputs['UV']
    sep = n('SeparateXYZ', Vector=uv)
    r = freq / TAU

    def trig(src, fn):
        a = n('Math', _operation='MULTIPLY', Value=src)
        a.inputs[1].default_value = TAU
        t = n('Math', _operation=fn, Value=a.outputs[0])
        s = n('Math', _operation='MULTIPLY', Value=t.outputs[0])
        s.inputs[1].default_value = r
        return s.outputs[0]

    cu, su = trig(sep.outputs['X'], 'COSINE'), trig(sep.outputs['X'], 'SINE')
    cv, sv = trig(sep.outputs['Y'], 'COSINE'), trig(sep.outputs['Y'], 'SINE')
    vec = n('CombineXYZ', X=cu, Y=su, Z=cv).outputs[0]
    return vec, sv


def noise4(n, freq, detail=6, rough=0.55, dist=0.0, seed=0.0):
    vec, w = torus(n, freq)
    if seed:
        off = n('Math', _operation='ADD', Value=w)
        off.inputs[1].default_value = seed
        w = off.outputs[0]
    t = n('TexNoise', _noise_dimensions='4D', Vector=vec, W=w, Scale=1.0, Detail=detail, Roughness=rough, Distortion=dist)
    return t


def voronoi4(n, freq, feature='F1', rnd=1.0, seed=0.0):
    vec, w = torus(n, freq)
    if seed:
        off = n('Math', _operation='ADD', Value=w)
        off.inputs[1].default_value = seed
        w = off.outputs[0]
    return n('TexVoronoi', _voronoi_dimensions='4D', _feature=feature, Vector=vec, W=w, Scale=1.0, Randomness=rnd)


def math(n, op, a, b=None, clamp=False):
    m = n('Math', _operation=op, _use_clamp=clamp, Value=a)
    if b is not None:
        n.set(m.inputs[1], b)
    return m.outputs[0]


def mapr(n, v, a, b, c=0.0, d=1.0):
    return n('MapRange', Value=v, From_Min=a, From_Max=b, To_Min=c, To_Max=d).outputs[0]


# ---------- patterns: each sets base colour, roughness and returns a height ----------

def grass(n, b):
    big = noise4(n, 3, 4, 0.6)
    mid = noise4(n, 18, 6, 0.6, seed=3)
    blades = noise4(n, 90, 2, 0.5, dist=1.5, seed=7)
    col = ramp(n, big.outputs['Fac'], [(0.3, hexcol('#3E6B26')), (0.55, hexcol('#5B8C34')), (0.75, hexcol('#7FA347'))])
    col = mix(n, col, hexcol('#2C4A1A'), mapr(n, blades.outputs['Fac'], 0.45, 0.62, 0.5, 0), 'MULTIPLY')
    col = mix(n, col, hexcol('#9C8A55'), mapr(n, mid.outputs['Fac'], 0.62, 0.72, 0, 0.45))
    n.set(b.inputs['Base Color'], col)
    n.set(b.inputs['Roughness'], 0.9)
    return math(n, 'ADD', blades.outputs['Fac'], math(n, 'MULTIPLY', mid.outputs['Fac'], 0.5))


def dirt(n, b):
    big = noise4(n, 4, 5, 0.6)
    peb = voronoi4(n, 40, seed=2)
    fine = noise4(n, 60, 3, 0.6, seed=5)
    col = ramp(n, big.outputs['Fac'], [(0.35, hexcol('#5E4A35')), (0.65, hexcol('#8A7154'))])
    pebble = mapr(n, peb.outputs['Distance'], 0.12, 0.3, 1, 0)
    col = mix(n, col, hexcol('#A59A88'), math(n, 'MULTIPLY', pebble, 0.6))
    col = mix(n, col, hexcol('#3A2E22'), mapr(n, fine.outputs['Fac'], 0.5, 0.7, 0, 0.35))
    n.set(b.inputs['Base Color'], col)
    n.set(b.inputs['Roughness'], 0.95)
    return math(n, 'ADD', math(n, 'MULTIPLY', pebble, 0.8), math(n, 'MULTIPLY', fine.outputs['Fac'], 0.4))


def cobble(n, b):
    v = voronoi4(n, 9, 'F1')
    edge = voronoi4(n, 9, 'DISTANCE_TO_EDGE')
    grit = noise4(n, 50, 6, 0.6, seed=4)
    stone = mapr(n, edge.outputs['Distance'], 0.02, 0.16, 0, 1)
    cell = ramp(n, v.outputs['Color'], [(0.0, hexcol('#77716A')), (0.5, hexcol('#9A938A')), (1.0, hexcol('#B5AC9C'))])
    col = mix(n, hexcol('#3B3630'), cell, stone)
    col = mix(n, col, hexcol('#4E4840'), mapr(n, grit.outputs['Fac'], 0.45, 0.75, 0, 0.5))
    n.set(b.inputs['Base Color'], col)
    n.set(b.inputs['Roughness'], 0.8)
    dome = math(n, 'POWER', stone, 0.5)
    return math(n, 'ADD', dome, math(n, 'MULTIPLY', grit.outputs['Fac'], 0.15))


def bricks(n, b, rows=6, cols=3, c1='#A99D86', c2='#8A7F6C', mortar='#5A5349'):
    """Large castle stones. Brick texture on UV repeats exactly when 1/width and 1/height are whole numbers."""
    uv = n('TexCoord').outputs['UV']
    br = n('TexBrick', Vector=uv, Color1=hexcol(c1), Color2=hexcol(c2), Mortar=hexcol(mortar), Scale=1.0,
           Mortar__Size=0.012, Mortar__Smooth=0.35, Bias=0.0, Brick__Width=1 / cols, Row__Height=1 / rows)
    br.offset = 0.5
    br.offset_frequency = 2
    grit = noise4(n, 30, 8, 0.65, seed=1)
    stain = noise4(n, 3, 3, 0.5, seed=9)
    col = mix(n, br.outputs['Color'], hexcol('#5C5448'), mapr(n, grit.outputs['Fac'], 0.42, 0.75, 0, 0.6))
    col = mix(n, col, hexcol('#5F6B4A'), mapr(n, stain.outputs['Fac'], 0.58, 0.7, 0, 0.35))
    n.set(b.inputs['Base Color'], col)
    n.set(b.inputs['Roughness'], 0.85)
    face = mapr(n, br.outputs['Fac'], 0.0, 1.0, 1, 0)
    return math(n, 'ADD', face, math(n, 'MULTIPLY', grit.outputs['Fac'], 0.25))


def wood(n, b):
    uv = n('TexCoord').outputs['UV']
    br = n('TexBrick', Vector=uv, Color1=(1, 1, 1, 1), Color2=(0.85, 0.82, 0.8, 1), Mortar=hexcol('#3A2616'), Scale=1.0,
           Mortar__Size=0.003, Mortar__Smooth=0.2, Bias=0.0, Brick__Width=1 / 2, Row__Height=1 / 6)
    br.offset = 0.5
    br.offset_frequency = 1
    vec, w = torus(n, 4)
    sc = n('Mapping', Vector=vec, Scale=(1.0, 1.0, 12.0))
    grain = n('TexNoise', _noise_dimensions='4D', Vector=sc.outputs[0], W=w, Scale=1.0, Detail=8, Roughness=0.6, Distortion=2.5)
    col = ramp(n, grain.outputs['Fac'], [(0.3, hexcol('#5A3A22')), (0.5, hexcol('#8A5D38')), (0.7, hexcol('#A9774A'))])
    col = mix(n, col, br.outputs['Color'], 1.0, 'MULTIPLY')
    n.set(b.inputs['Base Color'], col)
    n.set(b.inputs['Roughness'], 0.7)
    return math(n, 'ADD', br.outputs['Fac'], math(n, 'MULTIPLY', grain.outputs['Fac'], 0.3))


def roof(n, b):
    uv = n('TexCoord').outputs['UV']
    br = n('TexBrick', Vector=uv, Color1=hexcol('#8B4A3A'), Color2=hexcol('#6E3A2E'), Mortar=hexcol('#2C1C18'), Scale=1.0,
           Mortar__Size=0.01, Mortar__Smooth=0.6, Bias=0.0, Brick__Width=1 / 8, Row__Height=1 / 10)
    br.offset = 0.5
    br.offset_frequency = 2
    sep = n('SeparateXYZ', Vector=uv)
    rows = math(n, 'FRACT', math(n, 'MULTIPLY', sep.outputs['Y'], 10))
    grit = noise4(n, 40, 6, 0.6, seed=6)
    col = mix(n, br.outputs['Color'], hexcol('#3B2A22'), mapr(n, grit.outputs['Fac'], 0.5, 0.8, 0, 0.4))
    n.set(b.inputs['Base Color'], col)
    n.set(b.inputs['Roughness'], 0.75)
    return math(n, 'ADD', math(n, 'MULTIPLY', br.outputs['Fac'], -1), math(n, 'ADD', rows, 1))


def bark(n, b):
    vec, w = torus(n, 3)
    sc = n('Mapping', Vector=vec, Scale=(4.0, 4.0, 0.6))
    v = n('TexVoronoi', _voronoi_dimensions='4D', _feature='DISTANCE_TO_EDGE', Vector=sc.outputs[0], W=w, Scale=2.0)
    no = n('TexNoise', _noise_dimensions='4D', Vector=sc.outputs[0], W=w, Scale=3.0, Detail=8, Distortion=1.0)
    col = ramp(n, no.outputs['Fac'], [(0.35, hexcol('#3E2D21')), (0.65, hexcol('#6B5240'))])
    groove = mapr(n, v.outputs['Distance'], 0.0, 0.12, 0, 1)
    col = mix(n, hexcol('#21170F'), col, groove)
    n.set(b.inputs['Base Color'], col)
    n.set(b.inputs['Roughness'], 0.9)
    return math(n, 'ADD', groove, math(n, 'MULTIPLY', no.outputs['Fac'], 0.4))


def leaves(n, b):
    v = voronoi4(n, 26, 'F1')
    e = voronoi4(n, 26, 'DISTANCE_TO_EDGE')
    big = noise4(n, 4, 4, 0.5, seed=2)
    leaf = mapr(n, e.outputs['Distance'], 0.0, 0.18, 0, 1)
    tone = ramp(n, v.outputs['Color'], [(0.0, hexcol('#2E5A22')), (0.5, hexcol('#4A7F2E')), (1.0, hexcol('#79A443'))])
    col = mix(n, hexcol('#16280F'), tone, leaf)
    col = mix(n, col, hexcol('#8DB04E'), mapr(n, big.outputs['Fac'], 0.55, 0.75, 0, 0.35))
    n.set(b.inputs['Base Color'], col)
    n.set(b.inputs['Roughness'], 0.7)
    return math(n, 'ADD', math(n, 'POWER', leaf, 0.6), math(n, 'MULTIPLY', v.outputs['Distance'], -0.4))


def rock(n, b):
    big = noise4(n, 3, 8, 0.6, dist=0.5)
    cr = voronoi4(n, 8, 'DISTANCE_TO_EDGE', seed=3)
    fine = noise4(n, 40, 8, 0.7, seed=4)
    col = ramp(n, big.outputs['Fac'], [(0.3, hexcol('#5F5A54')), (0.5, hexcol('#86807A')), (0.7, hexcol('#A39C92'))])
    crack = mapr(n, cr.outputs['Distance'], 0.0, 0.05, 0, 1)
    col = mix(n, hexcol('#2A2622'), col, crack)
    col = mix(n, col, hexcol('#5C6B48'), mapr(n, fine.outputs['Fac'], 0.6, 0.75, 0, 0.3))
    n.set(b.inputs['Base Color'], col)
    n.set(b.inputs['Roughness'], 0.85)
    return math(n, 'ADD', math(n, 'MULTIPLY', crack, 0.6), math(n, 'ADD', big.outputs['Fac'], math(n, 'MULTIPLY', fine.outputs['Fac'], 0.3)))


def ice(n, b):
    v = voronoi4(n, 6, 'DISTANCE_TO_EDGE')
    no = noise4(n, 10, 6, 0.6)
    crack = mapr(n, v.outputs['Distance'], 0.0, 0.03, 0, 1)
    col = ramp(n, no.outputs['Fac'], [(0.3, hexcol('#9FB9C9')), (0.7, hexcol('#DCE8EF'))])
    col = mix(n, hexcol('#6F8DA3'), col, crack)
    n.set(b.inputs['Base Color'], col)
    n.set(b.inputs['Roughness'], 0.35)
    return math(n, 'ADD', crack, math(n, 'MULTIPLY', no.outputs['Fac'], 0.3))


PATTERNS = {
    'grass': (grass, 1.6), 'dirt': (dirt, 1.6), 'cobble': (cobble, 1.2), 'stone': (bricks, 1.4),
    'wood': (wood, 0.8), 'roof': (roof, 1.0), 'bark': (bark, 1.2), 'leaves': (leaves, 1.0), 'rock': (rock, 1.0),
    'ice': (ice, 0.6),
}


def build(names=None):
    reset()
    bpy.ops.mesh.primitive_plane_add(size=2)
    plane = bpy.context.active_object
    for name, (fn, strength) in PATTERNS.items():
        if names and name not in names:
            continue

        def wire(n, b, fn=fn, strength=strength):
            h = fn(n, b)
            n.set(b.inputs['Normal'], bump(n, h, strength=strength, dist=0.02))

        mat = proc_material(name, wire)
        plane.data.materials.clear()
        plane.data.materials.append(mat)
        col = bpy.data.images.new(name + 'c', SIZE, SIZE)
        _bake_into([plane], col, 'DIFFUSE', 1, {'COLOR'})
        a = pixels(col).copy()  # 8-bit bake images already hold sRGB values
        save_jpg(a, os.path.join(OUT_TEX, name + '.jpg'), quality=84)
        nm = bpy.data.images.new(name + 'n', SIZE, SIZE)
        nm.colorspace_settings.name = 'Non-Color'
        _bake_into([plane], nm, 'NORMAL', 1)
        save_jpg(pixels(nm).copy(), os.path.join(OUT_TEX, name + '_n.jpg'), srgb=False, quality=88)
        print('texture', name)
