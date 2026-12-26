"""Build the game's 3D assets with Blender.

Needs Blender's Python module:  python3 -m venv .bpy && .bpy/bin/pip install bpy
Then:  .bpy/bin/python tools/blender/build.py [textures] [sky] [hero] [dragon] [karl] [sorcerer] [scenery]
With no arguments everything is rebuilt. Output goes to public/models and public/textures.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

ALL = ['textures', 'sky', 'hero', 'dragon', 'karl', 'sorcerer', 'scenery']


def main(argv):
    todo = argv or ALL
    for step in todo:
        if step == 'textures':
            import textures
            textures.build()
        elif step == 'sky':
            import sky
            sky.build()
        else:
            import characters
            getattr(characters, 'build_' + step)()


if __name__ == '__main__':
    main(sys.argv[1:])
