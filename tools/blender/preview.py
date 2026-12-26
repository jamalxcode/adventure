"""Render a quick Cycles preview of exported models: python tools/blender/preview.py out.png model.glb [model2.glb ...]"""
import sys, os, math
import bpy
from mathutils import Vector
out, files = sys.argv[1], sys.argv[2:]
bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
sc.render.engine = 'CYCLES'; sc.cycles.device = 'CPU'; sc.cycles.samples = 48; sc.cycles.use_denoising = True
sc.render.resolution_x, sc.render.resolution_y = 900, 600
x = 0
for f in files:
    bpy.ops.import_scene.gltf(filepath=f)
    tops = [o for o in bpy.context.selected_objects if o.parent is None]
    for o in tops: o.location.x += x
    x += 6
w = bpy.data.worlds.new('w'); sc.world = w; w.use_nodes = True
sky = w.node_tree.nodes.new('ShaderNodeTexSky'); sky.sky_type = 'MULTIPLE_SCATTERING' if 'MULTIPLE_SCATTERING' else 'PREETHAM'
sky.sun_elevation = math.radians(35)
w.node_tree.links.new(sky.outputs[0], w.node_tree.nodes['Background'].inputs[0])
w.node_tree.nodes['Background'].inputs[1].default_value = 0.15
bpy.ops.mesh.primitive_plane_add(size=60); gm = bpy.data.materials.new('g'); gm.use_nodes=True; gm.node_tree.nodes['Principled BSDF'].inputs['Base Color'].default_value=(0.18,0.22,0.12,1); bpy.context.active_object.data.materials.append(gm)
sun = bpy.data.objects.new('sun', bpy.data.lights.new('sun', 'SUN')); sc.collection.objects.link(sun)
sun.data.energy = 2.2; sun.rotation_euler = (math.radians(50), 0, math.radians(-30))
cam = bpy.data.objects.new('cam', bpy.data.cameras.new('cam')); sc.collection.objects.link(cam); sc.camera = cam
cx = (x - 6) / 2
cam.location = (cx + 4.5, -9 - x * 0.35, 4.5)
d = Vector((cx, 0, 1.6)) - cam.location
cam.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
cam.data.lens = 35
sc.render.filepath = out
bpy.ops.render.render(write_still=True)
