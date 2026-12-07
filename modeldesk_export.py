"""Export the Modeldesk sign package described by the bundled example."""

import json
import struct
import xml.etree.ElementTree as ET
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageDraw, ImageOps

from sign_model import export_sign_glb


_REFERENCE = Path(__file__).with_name("example_signs") / "$Test-sign-import"
_COLLADA = "http://www.collada.org/2005/11/COLLADASchema"
_DSATTR = "http://dSpace.de/DsAttributeSchema"


def _write_metadata(folder, name, tree):
    with (_REFERENCE / "Test-sign-import.json").open(encoding="utf-8") as source:
        metadata = json.load(source)
    asset = metadata["AssetData"]
    mesh = next(component for component in asset["Components"] if component["Type"] == "GLBMesh")
    primitives = tree["meshes"][0]["primitives"]
    slots = mesh["MaterialSlots"]
    for index, primitive in enumerate(primitives):
        if index >= len(slots):
            slot = deepcopy(slots[-1])
            slot["MaterialPath"] = f"/Engine/Transient.MID_M_glTFRuntimeBase_{2147481118 - index}"
            slot["InstanceID"] = index
            slots.append(slot)
        material = tree["materials"][primitive["material"]] if "material" in primitive else {}
        slots[index]["Name"] = f"LOD_0_Section_{index}_{material.get('name', '')}"
    # The bolt texture has its own blended material, not a retroreflective override.
    (folder / f"{name}.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

    dae = ET.parse(_REFERENCE / "Test-sign-import.dae")
    attributes = {attr.attrib["name"]: attr.find(f"{{{_DSATTR}}}value")
                  for attr in dae.iter(f"{{{_DSATTR}}}Attribute")}
    attributes["name"].text = name
    attributes["glb_path"].text = f"{name}.glb"
    positions = [tree["accessors"][p["attributes"]["POSITION"]] for p in primitives]
    location = mesh["Transform"]["Location"]
    for attr, key, bound in (("bbmin", "min", min), ("bbmax", "max", max)):
        # Keep the reference envelope for the inherited posts and expand to include our sign.
        original = [float(value) for value in attributes[attr].text.split()]
        coordinates = [
            bound(original[i], bound(p[key][i] for p in positions) + location[axis] / 100)
            for i, axis in enumerate("xyz")
        ]
        attributes[attr].text = " ".join(f"{value:.12g}" for value in coordinates)
    ET.register_namespace("", _COLLADA)
    ET.register_namespace("dsattr", _DSATTR)
    dae.write(folder / f"{name}.dae", encoding="utf-8", xml_declaration=True)

    info = ET.parse(_REFERENCE / "Imported.xml")
    info.find("DateTime").text = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    info.write(folder / "Imported.xml", encoding="utf-8", xml_declaration=True)


def _write_thumbnails(folder, image, outline):
    artwork = image.convert("RGBA")
    mask = Image.new("L", artwork.size)
    ImageDraw.Draw(mask).polygon([(u * artwork.width, v * artwork.height) for u, v in outline], fill=255)
    alpha = ImageChops.multiply(artwork.getchannel("A"), mask)
    bounds = alpha.getbbox()
    if bounds is None:
        raise ValueError("The sign outline contains no visible artwork.")
    artwork.putalpha(alpha)
    artwork = artwork.crop(bounds)
    for filename, size, padding in (("Preview.png", 32, 2), ("ToolTip.png", 256, 12)):
        thumb = ImageOps.contain(artwork, (size - 2 * padding,) * 2, Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (size, size), (240, 240, 240))
        canvas.paste(thumb, ((size - thumb.width) // 2, (size - thumb.height) // 2), thumb)
        canvas.save(folder / filename)


def export_sign_package(target, image, outline, depth, width_mm, height_mm, show_bolts):
    """Write a $-prefixed Modeldesk folder, using the reference's native sign axis."""
    target = Path(target)
    name = target.name.removeprefix("$")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as temp:
        folder = Path(temp)
        glb = folder / f"{name}.glb"
        export_sign_glb(str(glb), image, outline, depth, width_mm, height_mm, show_bolts, up_axis="Z")
        with glb.open("rb") as source:
            source.seek(12)
            length, _ = struct.unpack("<II", source.read(8))
            tree = json.loads(source.read(length))
        try:
            _write_metadata(folder, name, tree)
        except ET.ParseError as exc:
            raise ValueError(f"Invalid Modeldesk reference XML: {exc}") from exc
        _write_thumbnails(folder, image, outline)
        target.mkdir(exist_ok=True)
        for file in folder.iterdir():
            file.replace(target / file.name)
