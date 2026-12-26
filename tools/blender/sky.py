"""Physically based sky, rendered by Blender (Cycles) to an equirectangular HDR image.
tools/make-env.mjs turns it into public/textures/sky.env (prefiltered image-based lighting for Babylon).
Run: python tools/blender/build.py sky
"""
import math
import os
import bpy
from lib import reset, link, WORK


def build():
    sc = reset()
    sc.cycles.samples = 64
    sc.render.resolution_x, sc.render.resolution_y = 1024, 512
    w = bpy.data.worlds.new('sky')
    sc.world = w
    w.use_nodes = True
    nodes = w.node_tree.nodes
    sky = nodes.new('ShaderNodeTexSky')
    sky.sky_type = 'MULTIPLE_SCATTERING'
    sky.sun_elevation = math.radians(38)
    sky.sun_rotation = math.radians(150)
    sky.sun_size = math.radians(2.0)
    sky.sun_intensity = 0.25
    sky.air_density = 1.2
    sky.aerosol_density = 1.6
    sky.ground_albedo = 0.35
    bg = nodes['Background']
    bg.inputs['Strength'].default_value = 0.12
    w.node_tree.links.new(sky.outputs[0], bg.inputs[0])
    cam = link(bpy.data.objects.new('cam', bpy.data.cameras.new('cam')))
    cam.data.type = 'PANO'
    try:
        cam.data.panorama_type = 'EQUIRECTANGULAR'
    except AttributeError:
        cam.data.cycles.panorama_type = 'EQUIRECTANGULAR'
    cam.rotation_euler = (math.pi / 2, 0, 0)
    cam.location = (0, 0, 2)
    sc.camera = cam
    sc.view_settings.view_transform = 'Standard'
    sc.render.image_settings.file_format = 'HDR'
    path = os.path.join(WORK, 'sky.hdr')
    sc.render.filepath = path
    bpy.ops.render.render(write_still=True)
    print('sky', path)
