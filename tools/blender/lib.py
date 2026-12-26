"""Shared helpers for the Blender asset scripts (run with Blender's Python module, `bpy`).

Coordinates: helpers take positions in the game's (Babylon) axes, x right, y up, z forward,
and convert them to Blender's (X right, Y back, Z up). After glTF export and Babylon's import
a Blender point (X, Y, Z) lands at game (-X, Z, -Y), so the game point (x, y, z) is written as
Blender (-x, -z, y). Characters face +z in the game.
"""
import math
import os
import bpy
import bmesh
import numpy as np
from mathutils import Vector, Quaternion, Euler

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
OUT_MODELS = os.path.join(ROOT, 'public', 'models')
OUT_TEX = os.path.join(ROOT, 'public', 'textures')
WORK = os.environ.get('BLENDER_WORK', '/tmp/td-blender')
for d in (OUT_MODELS, OUT_TEX, WORK):
    os.makedirs(d, exist_ok=True)


def P(x, y, z):
    return Vector((-x, -z, y))


def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = 'CYCLES'
    sc.cycles.device = 'CPU'
    sc.cycles.samples = 1
    sc.render.bake.margin = 6
    sc.render.bake.use_pass_direct = False
    sc.render.bake.use_pass_indirect = False
    return sc


def link(obj):
    bpy.context.scene.collection.objects.link(obj)
    return obj


def empty(name, pos=(0, 0, 0), parent=None):
    """A pivot node. `pos` is in game axes and world space."""
    e = link(bpy.data.objects.new(name, None))
    e.empty_display_size = 0.2
    e.location = P(*pos)
    if parent is not None:
        set_parent(e, parent)
    return e


def set_parent(obj, parent):
    bpy.context.view_layer.update()
    mw = obj.matrix_world.copy()
    obj.parent = parent
    obj.matrix_world = mw


# ---------- Shapes ----------

def blob(name, elems, res=0.06, threshold=0.6, parent=None, decimate=None):
    """Smooth organic shape from metaball elements.
    elems: list of dicts {p: (x,y,z) game axes, r: radius, s: (sx,sy,sz) game axes (ellipsoid), rot: (rx,ry,rz) game Euler,
    neg: bool (subtract), stiff}"""
    mb = bpy.data.metaballs.new(name)
    mb.resolution = res
    mb.render_resolution = res
    mb.threshold = threshold
    o = link(bpy.data.objects.new(name, mb))
    for el in elems:
        e = mb.elements.new()
        e.co = P(*el['p'])
        # 'R' is the visible surface radius of a lone element; metaball radius is ~1.74x that.
        e.radius = el['R'] / 0.575 if 'R' in el else el.get('r', 1)
        e.stiffness = el.get('stiff', 2.0)
        if el.get('neg'):
            e.use_negative = True
        s = el.get('s')
        if s:
            e.type = 'ELLIPSOID'
            # game (sx, sy, sz) -> blender (sx, sz, sy)
            e.size_x, e.size_y, e.size_z = s[0], s[2], s[1]
        if el.get('cap'):
            e.type = 'CAPSULE'
            e.size_x = el['cap']  # half length along local X
        rot = el.get('rot')
        if rot:
            # rot given as a quaternion-from Euler in blender axes (already converted by caller via R())
            e.rotation = rot
    return finish_mesh(o, parent, decimate)


def R(rx=0, ry=0, rz=0):
    """Rotation in Blender axes (radians), returned as a quaternion."""
    return Euler((rx, ry, rz)).to_quaternion()


def finish_mesh(o, parent=None, decimate=None, smooth=True):
    bpy.ops.object.select_all(action='DESELECT')
    bpy.context.view_layer.objects.active = o
    o.select_set(True)
    if o.type != 'MESH':
        bpy.ops.object.convert(target='MESH')
        o = bpy.context.active_object
        # metaball convert leaves the source object behind; remove it
        for ob in list(bpy.data.objects):
            if ob.type == 'META':
                bpy.data.objects.remove(ob)
    if decimate and len(o.data.polygons) > decimate:
        m = o.modifiers.new('dec', 'DECIMATE')
        m.ratio = decimate / len(o.data.polygons)
        bpy.ops.object.modifier_apply(modifier='dec')
    if smooth:
        for p in o.data.polygons:
            p.use_smooth = True
    if parent is not None:
        set_parent(o, parent)
    return o


def mesh_from(name, verts, faces, parent=None, smooth=True):
    """verts in game axes."""
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(P(*v)) for v in verts], [], faces)
    me.update()
    o = link(bpy.data.objects.new(name, me))
    for p in me.polygons:
        p.use_smooth = smooth
    if parent is not None:
        set_parent(o, parent)
    return o


def apply_mods(o):
    bpy.ops.object.select_all(action='DESELECT')
    bpy.context.view_layer.objects.active = o
    o.select_set(True)
    for m in list(o.modifiers):
        bpy.ops.object.modifier_apply(modifier=m.name)


def subsurf(o, levels=2):
    m = o.modifiers.new('sub', 'SUBSURF')
    m.levels = levels
    m.render_levels = levels
    apply_mods(o)
    return o


def solidify(o, t=0.04):
    m = o.modifiers.new('sol', 'SOLIDIFY')
    m.thickness = t
    m.offset = 0
    apply_mods(o)
    return o


def displace(o, strength=0.2, scale=1.0, kind='CLOUDS', seed=0):
    tex = bpy.data.textures.new(o.name + 'disp', kind)
    if hasattr(tex, 'noise_scale'):
        tex.noise_scale = scale
    m = o.modifiers.new('disp', 'DISPLACE')
    m.texture = tex
    m.strength = strength
    m.texture_coords = 'OBJECT' if False else 'LOCAL'
    apply_mods(o)
    return o


# ---------- Materials and baking ----------

class Nodes:
    """Tiny helper for building node trees: n('TexNoise', Scale=4) etc."""

    def __init__(self, tree):
        self.t = tree
        self.nodes = tree.nodes
        self.links = tree.links

    def __call__(self, kind, **inputs):
        node = self.nodes.new('ShaderNode' + kind)
        for k, v in inputs.items():
            if k.startswith('_'):
                setattr(node, k[1:], v)
            else:
                name = k if k in node.inputs else k.replace('__', ' ') if k.replace('__', ' ') in node.inputs else k.replace('_', ' ')
                self.set(node.inputs[name], v)
        return node

    def set(self, sock, v):
        if isinstance(v, bpy.types.NodeSocket):
            self.links.new(v, sock)
        elif isinstance(v, bpy.types.Node):
            self.links.new(v.outputs[0], sock)
        else:
            sock.default_value = v

    def link(self, a, b):
        self.links.new(a, b)


def proc_material(name, build):
    """Procedural material. build(n, bsdf) wires the Principled BSDF."""
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    n = Nodes(m.node_tree)
    bsdf = m.node_tree.nodes['Principled BSDF']
    build(n, bsdf)
    return m


def hexcol(h, a=1.0):
    h = h.lstrip('#')
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    # sRGB -> linear for Blender colour inputs
    c = [((x + 0.055) / 1.055) ** 2.4 if x > 0.04045 else x / 12.92 for x in c]
    return (*c, a)


def mix(n, a, b, fac, mode='MIX'):
    m = n('Mix', _data_type='RGBA', _blend_type=mode)
    n.set(m.inputs[0], fac)
    n.set(m.inputs[6], a)
    n.set(m.inputs[7], b)
    return m.outputs[2]


def ramp(n, fac, stops):
    """stops: [(pos, colour-tuple)]"""
    r = n('ValToRGB')
    n.set(r.inputs['Fac'], fac)
    el = r.color_ramp.elements
    while len(el) > len(stops):
        el.remove(el[-1])
    while len(el) < len(stops):
        el.new(0.5)
    for e, (pos, col) in zip(el, stops):
        e.position = pos
        e.color = col if len(col) == 4 else (*col, 1)
    return r.outputs['Color']


def bump(n, height, strength=0.5, dist=0.05, normal=None):
    b = n('Bump', Strength=strength, Distance=dist, Height=height)
    if normal is not None:
        n.set(b.inputs['Normal'], normal)
    return b.outputs['Normal']


def uv_atlas(objs, margin=0.006, angle=66, weights=None):
    """One shared UV atlas. weights: {object: k} gives an object k times more texels per unit (e.g. the face)."""
    bpy.ops.object.select_all(action='DESELECT')
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.uv.smart_project(angle_limit=math.radians(angle), island_margin=margin, scale_to_bounds=False)
    if weights:
        bpy.ops.object.mode_set(mode='OBJECT')
        for o, k in weights.items():
            uv = o.data.uv_layers.active.data
            for d in uv:
                d.uv = d.uv * k
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.uv.pack_islands(margin=margin, rotate=True)
    bpy.ops.object.mode_set(mode='OBJECT')


# ---------- rigs ----------

def make_rig(name, bones, parent=None):
    """bones: list of (name, head, tail, parent_name) in game axes. Returns the armature object."""
    arm = bpy.data.armatures.new(name)
    rig = link(bpy.data.objects.new(name, arm))
    bpy.ops.object.select_all(action='DESELECT')
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode='EDIT')
    for bn, h, t, par in bones:
        eb = arm.edit_bones.new(bn)
        eb.head, eb.tail = P(*h), P(*t)
        eb.roll = 0
        if par:
            eb.parent = arm.edit_bones[par]
            eb.use_connect = False
    bpy.ops.object.mode_set(mode='OBJECT')
    if parent is not None:
        set_parent(rig, parent)
    return rig


def _seg_dist(p, a, b):
    ab = b - a
    t = max(0.0, min(1.0, (p - a).dot(ab) / max(ab.length_squared, 1e-9)))
    return (a + ab * t - p).length


def skin(obj, rig, allowed, power=6.0, soft=0.006):
    """Vertex weights from the distance to the allowed bones (nearest bone dominates, joints blend)."""
    bones = {b.name: (b.head_local.copy(), b.tail_local.copy()) for b in rig.data.bones if b.name in allowed}
    groups = {n: (obj.vertex_groups.get(n) or obj.vertex_groups.new(name=n)) for n in bones}
    mw = obj.matrix_world
    for v in obj.data.vertices:
        p = mw @ v.co
        ws = {n: 1.0 / (_seg_dist(p, a, b) + soft) ** power for n, (a, b) in bones.items()}
        tot = sum(ws.values())
        for n, w in ws.items():
            w /= tot
            if w > 0.01:
                groups[n].add([v.index], w, 'REPLACE')


def bind(objs, rig, name):
    """Join skinned parts into one mesh and attach it to the armature."""
    bpy.ops.object.select_all(action='DESELECT')
    for o in objs:
        o.parent = None
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]
    if len(objs) > 1:
        bpy.ops.object.join()
    body = bpy.context.active_object
    body.name = name
    body.parent = rig
    body.matrix_parent_inverse = rig.matrix_world.inverted()
    m = body.modifiers.new('rig', 'ARMATURE')
    m.object = rig
    return body


def bone_parent(obj, rig, bone):
    bpy.context.view_layer.update()
    mw = obj.matrix_world.copy()
    obj.parent = rig
    obj.parent_type = 'BONE'
    obj.parent_bone = bone
    bpy.context.view_layer.update()
    obj.matrix_world = mw
    return obj


def _bake_into(objs, img, kind, samples=1, pass_filter=None):
    sc = bpy.context.scene
    sc.cycles.samples = samples
    for o in objs:
        for slot in o.material_slots:
            tree = slot.material.node_tree
            node = tree.nodes.get('__bake__') or tree.nodes.new('ShaderNodeTexImage')
            node.name = '__bake__'
            node.image = img
            tree.nodes.active = node
    bpy.ops.object.select_all(action='DESELECT')
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]
    kw = {'type': kind, 'margin': 8}
    if pass_filter:
        kw['pass_filter'] = pass_filter
    bpy.ops.object.bake(**kw)


def pixels(img):
    a = np.empty(img.size[0] * img.size[1] * 4, dtype=np.float32)
    img.pixels.foreach_get(a)
    return a.reshape(img.size[1], img.size[0], 4)


def save_jpg(arr, path, srgb=True, quality=86):
    """arr: HxWx4 float. Saves a JPEG through Blender's image writer."""
    h, w = arr.shape[:2]
    img = bpy.data.images.new(os.path.basename(path), w, h, alpha=False, float_buffer=False)
    if not srgb:
        img.colorspace_settings.name = 'Non-Color'
    img.pixels.foreach_set(np.ascontiguousarray(arr, dtype=np.float32).ravel())
    sc = bpy.context.scene
    sc.render.image_settings.file_format = 'JPEG'
    sc.render.image_settings.quality = quality
    img.filepath_raw = path
    img.file_format = 'JPEG'
    img.save_render(path, scene=sc)
    bpy.data.images.remove(img)
    return path


def bake_set(objs, size, name, ao=True, ao_strength=0.85, samples_ao=48, normal=True, rough=True):
    """Bake colour (x AO), tangent normal and roughness for objects that share one UV atlas.
    Returns {'albedo','normal','rough'} file paths (in WORK)."""
    out = {}
    col = bpy.data.images.new(name + '_col', size, size, alpha=False)
    _bake_into(objs, col, 'DIFFUSE', 1, {'COLOR'})
    alb = pixels(col).copy()
    if ao:
        aoimg = bpy.data.images.new(name + '_ao', size, size, alpha=False)
        aoimg.colorspace_settings.name = 'Non-Color'
        _bake_into(objs, aoimg, 'AO', samples_ao)
        a = pixels(aoimg)[..., :1]
        alb[..., :3] *= (1 - ao_strength) + ao_strength * a
    alb[..., :3] = np.clip(alb[..., :3], 0, 1)  # 8-bit bake images already hold sRGB values
    alb[..., 3] = 1
    out['albedo'] = save_jpg(alb, os.path.join(WORK, name + '_albedo.jpg'))
    if normal:
        nimg = bpy.data.images.new(name + '_nrm', size, size, alpha=False)
        nimg.colorspace_settings.name = 'Non-Color'
        _bake_into(objs, nimg, 'NORMAL', 1)
        out['normal'] = save_jpg(pixels(nimg).copy(), os.path.join(WORK, name + '_normal.jpg'), srgb=False)
    if rough:
        rimg = bpy.data.images.new(name + '_rgh', size, size, alpha=False)
        rimg.colorspace_settings.name = 'Non-Color'
        _bake_into(objs, rimg, 'ROUGHNESS', 1)
        r = pixels(rimg).copy()
        orm = np.zeros_like(r)
        orm[..., 0] = 1  # occlusion (already in colour)
        orm[..., 1] = r[..., 0]  # roughness
        orm[..., 2] = 0  # metal
        orm[..., 3] = 1
        out['rough'] = save_jpg(orm, os.path.join(WORK, name + '_orm.jpg'), srgb=False)
    return out


def textured_material(name, maps, metallic=0.0, emissive=None):
    """Export material: image textures from a bake."""
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    n = Nodes(m.node_tree)
    bsdf = m.node_tree.nodes['Principled BSDF']
    a = n('TexImage', _image=bpy.data.images.load(maps['albedo']))
    n.link(a.outputs['Color'], bsdf.inputs['Base Color'])
    if 'normal' in maps:
        im = bpy.data.images.load(maps['normal'])
        im.colorspace_settings.name = 'Non-Color'
        t = n('TexImage', _image=im)
        nm = n('NormalMap', Color=t.outputs['Color'])
        n.link(nm.outputs['Normal'], bsdf.inputs['Normal'])
    if 'rough' in maps:
        im = bpy.data.images.load(maps['rough'])
        im.colorspace_settings.name = 'Non-Color'
        t = n('TexImage', _image=im)
        sep = n('SeparateColor', Color=t.outputs['Color'])
        n.link(sep.outputs[1], bsdf.inputs['Roughness'])
        n.link(sep.outputs[2], bsdf.inputs['Metallic'])
    else:
        bsdf.inputs['Metallic'].default_value = metallic
    if emissive:
        bsdf.inputs['Emission Color'].default_value = emissive
        bsdf.inputs['Emission Strength'].default_value = 1.0
    return m


def flat_material(name, col, rough=0.5, metallic=0.0, emit=0.0):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = m.node_tree.nodes['Principled BSDF']
    b.inputs['Base Color'].default_value = col
    b.inputs['Roughness'].default_value = rough
    b.inputs['Metallic'].default_value = metallic
    if emit:
        b.inputs['Emission Color'].default_value = col
        b.inputs['Emission Strength'].default_value = emit
    return m


def assign(objs, mat):
    for o in objs:
        o.data.materials.clear()
        o.data.materials.append(mat)


def export_glb(path, objs=None):
    bpy.ops.object.select_all(action='DESELECT')
    if objs:
        for o in objs:
            o.select_set(True)
    bpy.ops.export_scene.gltf(
        filepath=path, export_format='GLB', use_selection=bool(objs),
        export_image_format='JPEG', export_jpeg_quality=86, export_apply=True,
        export_yup=True, export_texcoords=True, export_normals=True, export_tangents=False,
        export_materials='EXPORT', export_animations=False, export_extras=False)
    return path


def tileable(arr, border=0.25):
    """Make a texture tile seamlessly: blend it with a copy shifted by half, using the copy near the edges."""
    h, w = arr.shape[:2]
    sh = np.roll(np.roll(arr, h // 2, 0), w // 2, 1)
    y = np.abs(np.linspace(-1, 1, h))[:, None]
    x = np.abs(np.linspace(-1, 1, w))[None, :]
    d = np.maximum(x, y)
    wgt = np.clip((1 - d) / border, 0, 1)[..., None]
    wgt = wgt * wgt * (3 - 2 * wgt)
    return arr * wgt + sh * (1 - wgt)
