# Sign Modeller

Create textured 3D signs from images using the Tkinter editor and Open3D preview.

## Run

Install the dependencies in `requirements.txt`, then run:

```powershell
python main.py
```

## Browse images

Search filters filenames and layered sign names across all pages after a brief
pause in typing. **CLEAR** or **Esc** restores the full library without changing
the staging area. The live 3D preview renders offscreen, without opening a
separate window, and starts only when there is a sign to preview.

## Combine images on one sign

1. Open a project and select the image that defines the sign's background.
2. Click **CREATE LAYERED SIGN** in the inspector and give the design a name.
   The original image is not modified. Designs appear under **LAYERED SIGNS**.
3. Use **+ LIBRARY** or **+ FILES** to add artwork. Transparent PNGs work well
   for symbols and image-based text. Opaque image backgrounds are not removed.
4. In **ARTWORK** mode, click artwork to select it and drag to move it. Drag a
   corner to resize proportionally. Arrow keys move one background-image pixel;
   Shift + arrow moves ten. Middle-drag pans; the mouse wheel zooms.
5. The layer list shows the frontmost layer first. **UP** and **DOWN** change
   stacking order, **CENTER** centers artwork within the sign outline, and
   **REMOVE** removes only the selected overlay. The background stays locked.
   **SHOW** controls visibility.
6. For exact placement, **X %** and **Y %** specify the layer center relative
   to the full background image. **SIZE %** is the layer width relative to the
   background width; **DEG** rotates clockwise; **OPACITY %** controls opacity.
7. Switch to **OUTLINE** to edit the physical sign boundary. Drag nodes, click
   an edge to add a node, or right-click a node to remove it. Artwork is clipped
   to this outline and never changes the sign's geometry by itself.
8. **SAVE** preserves the editable layers. **COPY** makes an independent design
   using the same source images. Switching signs or closing the project offers
   Save, Discard, or Cancel when there are unsaved changes.
9. Add the design to the staging area with its thumbnail's **+** button. Staging
   also saves it. Preview and export use the same composed artwork as the editor.
   GLB export produces one physical sign with a combined face texture, not
   overlapping plates.

Width, height, thickness, bolts, and export up-axis continue to work as for
single-image signs. The inspector scrolls when the window is short.

Layer recipes are stored in the project's `project.json`. Keep the referenced
source images available at their saved paths; missing images are reported rather
than silently omitted. Existing single-image projects need no conversion.

## Export to Modeldesk

Stage the signs you want, leave their export boxes checked, and click
**EXPORT MODELDESK**. Each sign gets its own `$<sign-name>` folder in the
project's `models_model_desk` directory. The package uses the name before the
first dot, so `Stop.svg.png` exports as `$Stop`. Copy the complete folder into
your Modeldesk asset library.

Each package contains a GLB, DAE, JSON, `Imported.xml`, and two PNGs made from the
finished sign artwork (including layers): a 32 x 32 preview and a 256 x 256
tooltip. The exporter uses the metadata in
[`example_signs/$Test-sign-import`](./example_signs/$Test-sign-import) as its
template and uses the example's fixed sign orientation. The up-axis selector
still applies to ordinary GLB export.

## Tests

```powershell
python -m unittest test_modeller test_sign_model test_composition
```

The UI tests require a graphical desktop with Tkinter available.
