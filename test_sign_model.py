import json
import os
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from PIL import Image

from modeldesk_export import export_sign_package
from sign_model import UP_AXIS_ROTATIONS, export_sign_glb


class SignExportTests(unittest.TestCase):
    def test_export_has_one_object_with_all_materials_and_geometry(self):
        import trimesh

        image = Image.new("RGBA", (16, 16), (255, 0, 0, 255))
        outline = [[0, 0], [1, 0], [1, 1], [0, 1]]
        with tempfile.TemporaryDirectory() as folder:
            for bolts in (False, True):
                for axis in UP_AXIS_ROTATIONS:
                    with self.subTest(bolts=bolts, axis=axis):
                        path = os.path.join(folder, f"sign-{bolts}-{axis}.glb")
                        export_sign_glb(path, image, outline, 10.0, 450.0, 300.0,
                                        show_bolts=bolts, up_axis=axis)
                        with open(path, "rb") as source:
                            magic, version, _ = struct.unpack("<III", source.read(12))
                            self.assertEqual((magic, version), (0x46546C67, 2))
                            length, kind = struct.unpack("<II", source.read(8))
                            self.assertEqual(kind, 0x4E4F534A)
                            tree = json.loads(source.read(length))
                        self.assertEqual(tree["nodes"], [{"name": "Sign", "mesh": 0}])
                        self.assertEqual(tree["scenes"], [{"nodes": [0]}])
                        self.assertEqual(len(tree["meshes"]), 1)
                        primitives = tree["meshes"][0]["primitives"]
                        self.assertEqual(len(primitives), 4 if bolts else 3)
                        front_material = tree["materials"][primitives[0]["material"]]
                        self.assertIn("baseColorTexture", front_material["pbrMetallicRoughness"])
                        self.assertIn("TEXCOORD_0", primitives[0]["attributes"])
                        self.assertEqual(len(tree["images"]), 2 if bolts else 1)
                        if bolts:
                            bolt_material = tree["materials"][primitives[-1]["material"]]
                            self.assertEqual(bolt_material["alphaMode"], "BLEND")
                        loaded = trimesh.load(path, force="scene")
                        rotation = np.asarray(UP_AXIS_ROTATIONS[axis])
                        depth = 0.01005 if bolts else 0.01
                        expected = np.abs(rotation) @ np.array([0.45, depth, 0.3])
                        np.testing.assert_allclose(loaded.extents, expected, atol=1e-6)

    def test_modeldesk_package_metadata_matches_mesh_and_thumbnails_show_artwork(self):
        image = Image.new("RGBA", (100, 50), (255, 0, 0, 255))
        outline = [(0.5, 0), (1, 1), (0, 1)]
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "models_model_desk" / "$Red_sign"
            export_sign_package(target, image, outline, 10.0, 600.0, 300.0, True)
            self.assertEqual({p.name for p in target.iterdir()}, {
                "Red_sign.glb", "Red_sign.dae", "Red_sign.json", "Imported.xml",
                "Preview.png", "ToolTip.png",
            })
            dae = ET.parse(target / "Red_sign.dae")
            fields = {a.attrib["name"]: a.find("{*}value").text for a in dae.iterfind(".//{*}Attribute")}
            self.assertEqual(fields["glb_path"], "Red_sign.glb")
            self.assertEqual(fields["name"], "Red_sign")
            self.assertAlmostEqual(float(fields["bbmax"].split()[0]), 0.3)
            self.assertEqual(ET.parse(target / "Imported.xml").getroot().tag, "Info")
            data = json.loads((target / "Red_sign.json").read_text(encoding="utf-8"))["AssetData"]
            mesh = next(c for c in data["Components"] if c["Type"] == "GLBMesh")
            glb = (target / fields["glb_path"]).read_bytes()
            length = struct.unpack_from("<I", glb, 12)[0]
            tree = json.loads(glb[20:20 + length])
            self.assertEqual(mesh["ID"], tree["nodes"][0]["name"])
            primitives = tree["meshes"][0]["primitives"]
            self.assertEqual(len(mesh["MaterialSlots"]), len(primitives))
            self.assertEqual(mesh["MaterialSlots"][-1]["Name"], "LOD_0_Section_3_Pole Bolt")
            for filename, size in (("Preview.png", 32), ("ToolTip.png", 256)):
                with Image.open(target / filename) as thumb:
                    self.assertEqual(thumb.size, (size, size))
                    self.assertEqual(thumb.getpixel((size // 2, size // 2)), (255, 0, 0))
                    self.assertEqual(thumb.getpixel((size // 8, size * 3 // 8)), thumb.getpixel((0, 0)))


if __name__ == "__main__":
    unittest.main()
