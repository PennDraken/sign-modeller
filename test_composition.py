import copy
import os
import tempfile
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw, ImageTk

import sign_composition as composition
from modeller import LibraryLayerDialog, Project, SignEditor, ThumbnailLoader, setup_theme
from sign_model import export_sign_glb


RECTANGLE = [[0, 0], [1, 0], [1, 1], [0, 1]]


def layer(path="art", **changes):
    result = {"path": path, "x": 0.5, "y": 0.5, "width": 1.0,
              "angle": 0.0, "opacity": 1.0, "visible": True}
    result.update(changes)
    return result


class CompositionRenderingTests(unittest.TestCase):
    def render(self, layers, sources=None, outline=None):
        if sources is None:
            sources = {"base": Image.new("RGBA", (40, 40), "white"),
                       "art": Image.new("RGBA", (40, 40), (255, 0, 0, 128))}
        return composition.render_composition(
            {"name": "Design", "base": "base", "layers": layers}, outline, sources)

    def test_alpha_order_visibility_and_opacity(self):
        sources = {"base": Image.new("RGBA", (40, 40), "white"),
                   "art": Image.new("RGBA", (40, 40), (255, 0, 0, 128)),
                   "blue": Image.new("RGBA", (40, 40), "blue")}
        self.assertEqual(self.render([layer()], sources).getpixel((20, 20)), (255, 127, 127, 255))
        self.assertEqual(self.render([layer(), layer("blue")], sources).getpixel((20, 20)),
                         (0, 0, 255, 255))
        self.assertEqual(self.render([layer(), layer("blue", visible=False)], sources).getpixel((20, 20)),
                         (255, 127, 127, 255))
        self.assertEqual(self.render([layer(opacity=0)], sources).getpixel((20, 20)), (255, 255, 255, 255))
        self.assertEqual(self.render([layer("blue", opacity=0.5)], sources).getpixel((20, 20)),
                         (127, 127, 255, 255))

    def test_transparent_artwork_does_not_cover_background(self):
        art = Image.new("RGBA", (40, 40))
        ImageDraw.Draw(art).rectangle((10, 10, 29, 29), fill="red")
        rendered = self.render([layer()], {"base": Image.new("RGBA", (40, 40), "blue"), "art": art})
        self.assertEqual(rendered.getpixel((1, 1)), (0, 0, 255, 255))
        self.assertEqual(rendered.getpixel((20, 20)), (255, 0, 0, 255))

    def test_position_aspect_ratio_scale_and_clockwise_rotation(self):
        sources = {"base": Image.new("RGBA", (80, 40), "white"),
                   "art": Image.new("RGBA", (20, 10), "red")}
        rendered = self.render([layer(x=0.25, width=0.25)], sources)
        self.assertEqual(rendered.getpixel((20, 20)), (255, 0, 0, 255))
        self.assertEqual(rendered.getpixel((40, 20)), (255, 255, 255, 255))
        self.assertEqual(rendered.getpixel((20, 10)), (255, 255, 255, 255))
        rendered = self.render([layer(x=0.25, width=0.25, angle=90)], sources)
        self.assertEqual(rendered.getpixel((20, 12)), (255, 0, 0, 255))
        self.assertEqual(rendered.getpixel((12, 20)), (255, 255, 255, 255))
        art = Image.new("RGBA", (20, 10), "blue")
        ImageDraw.Draw(art).rectangle((0, 0, 9, 9), fill="red")
        sources["art"] = art
        rendered = self.render([layer(x=0.25, width=0.25, angle=90)], sources)
        self.assertEqual(rendered.getpixel((20, 12)), (255, 0, 0, 255))
        self.assertEqual(rendered.getpixel((20, 27)), (0, 0, 255, 255))

    def test_clip_uses_explicit_outline_not_artwork_alpha(self):
        triangle = [[0.5, 0], [1, 1], [0, 1]]
        rendered = self.render([layer(width=2)], outline=triangle)
        self.assertEqual(rendered.getpixel((0, 0))[3], 0)
        self.assertEqual(rendered.getpixel((20, 20))[3], 255)
        self.assertEqual(rendered.size, (40, 40))

    def test_layer_placement_fits_visible_background_without_stretching(self):
        result = composition.new_layer("art", (10, 100), (200, 100),
                                       [[0.1, 0.2], [0.9, 0.2], [0.9, 0.8], [0.1, 0.8]])
        self.assertAlmostEqual(result["x"], 0.5)
        self.assertAlmostEqual(result["y"], 0.5)
        corners = composition.layer_corners(result, (10, 100), (200, 100))
        self.assertAlmostEqual(corners[2][1] - corners[0][1], 36)
        self.assertAlmostEqual(corners[2][0] - corners[0][0], 3.6)

    def test_invalid_transforms_raise_instead_of_silently_rendering(self):
        for changes in ({"x": float("nan")}, {"angle": float("inf")}, {"width": 0},
                        {"opacity": 2}, {"y": 11}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.render([layer(**changes)])

    def test_far_outside_layer_is_clipped_without_large_intermediate_image(self):
        image = self.render([layer(x=-10, y=10, width=10)])
        self.assertEqual(image.getpixel((20, 20)), (255, 255, 255, 255))


class CompositionFixture:
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.base = os.path.join(self.folder, "background.png")
        self.art = os.path.join(self.folder, "symbol.png")
        Image.new("RGBA", (200, 120), "white").save(self.base)
        Image.new("RGBA", (40, 40), "red").save(self.art)
        self.project = Project(self.folder, {"images": [self.base, self.art], "thickness_unit": "mm"})
        self.project.set_shape(self.base, RECTANGLE)
        self.project.set_dimensions(self.base, 600, 360, False)
        self.project.set_thickness(self.base, 12)
        self.project.set_show_bolts(self.base, False)
        self.key = self.project.create_composition(self.base, "My sign")
        self.recipe = self.project.composition_for(self.key)
        self.recipe["layers"].append(layer(self.art, width=0.3))


class CompositionProjectTests(CompositionFixture, unittest.TestCase):
    def test_save_reload_preserves_every_layer_and_does_not_flatten_sources(self):
        self.recipe["layers"][0].update(x=0.4, y=0.6, angle=25, opacity=0.8)
        self.project.edited_images.append(self.key)
        original_pixels = np.asarray(Image.open(self.base)).copy()
        expected = np.asarray(self.project.load_sign(self.key))
        self.project.save()
        loaded = Project.load(self.folder)
        self.assertEqual(loaded.composition_for(self.key), self.recipe)
        self.assertEqual(loaded.shape_for(self.key), RECTANGLE)
        self.assertEqual(loaded.dimensions_for(self.key, RECTANGLE), (600, 360, False))
        self.assertEqual(loaded.settings_for(self.key), (12, False))
        self.assertIn(self.key, loaded.edited_images)
        np.testing.assert_array_equal(np.asarray(loaded.load_sign(self.key)), expected)
        np.testing.assert_array_equal(np.asarray(Image.open(self.base)), original_pixels)
        self.assertFalse(os.path.exists(self.key))

    def test_multiple_designs_and_duplicates_are_independent(self):
        second = self.project.create_composition(self.base, "Other sign")
        duplicate = self.project.create_composition(self.key, "Copy")
        self.project.composition_for(duplicate)["layers"][0]["width"] = 0.8
        self.project.shape_for(duplicate)[0][0] = 0.1
        self.assertEqual(self.recipe["layers"][0]["width"], 0.3)
        self.assertEqual(self.project.shape_for(self.key), RECTANGLE)
        self.assertEqual(self.project.composition_for(second)["layers"], [])
        self.assertNotEqual(second, self.key)
        self.assertNotEqual(duplicate, self.key)

    def test_missing_source_names_the_image_and_fails(self):
        self.recipe["layers"][0]["path"] = os.path.join(self.folder, "missing.png")
        with self.assertRaisesRegex(ValueError, "missing.png"):
            self.project.load_sign(self.key)

    def test_legacy_single_image_still_loads_unchanged(self):
        old = Project(self.folder, {"images": [self.base], "thickness_unit": "mm"})
        self.assertEqual(old.data["compositions"], {})
        self.assertEqual(old.sign_name(self.base), "background.png")
        np.testing.assert_array_equal(np.asarray(old.load_sign(self.base)), np.asarray(Image.open(self.base)))

    def test_glb_contains_composited_texture_and_original_dimensions(self):
        import trimesh

        image = self.project.load_sign(self.key)
        target = os.path.join(self.folder, "design.glb")
        export_sign_glb(target, image, self.project.shape_for(self.key), 12, 600, 360, False)
        scene = trimesh.load(target, force="scene")
        np.testing.assert_allclose(scene.extents, (0.6, 0.012, 0.36), atol=1e-6)
        textured = [geometry for geometry in scene.geometry.values()
                    if geometry.visual.kind == "texture"]
        textures = [geometry.visual.material.baseColorTexture for geometry in textured]
        self.assertTrue(any(texture.getpixel((100, 60))[:3] == (255, 0, 0) for texture in textures))
        self.assertTrue(any(texture.getpixel((5, 5))[:3] == (255, 255, 255) for texture in textures))


class PreviewStub(tk.Frame):
    def __init__(self, parent, *args):
        super().__init__(parent)
        self._image = None
        self._outline = []
        self.requests = []

    def clear(self):
        self._image = None
        self._outline = []

    def request(self, image, outline, *args, **kwargs):
        self._image = image
        self._outline = outline
        self.requests.append((image, outline, args, kwargs))


class CompositionEditorTests(CompositionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.project.save()
        self.root = tk.Tk()
        self.root.withdraw()
        setup_theme(self.root)
        self.addCleanup(self.root.destroy)
        self.preview_patch = self.enterContext(patch("modeller.Open3DPreview", PreviewStub))
        self.editor = SignEditor(self.root, SimpleNamespace(thumbnails=Mock()), self.project)
        self.editor.pack(fill="both", expand=True)
        self.root.geometry("1200x800")
        self.root.deiconify()
        self.editor.image_panel.select(self.key)
        self.wait_loaded()
        self.canvas = self.editor.canvas_view
        self.panel = self.editor.layer_panel

    def wait_loaded(self):
        deadline = time.monotonic() + 5
        while self.editor._loading_image and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertFalse(self.editor._loading_image, self.editor.canvas_view._message)
        self.root.update()

    def test_canvas_preview_project_and_batch_export_share_texture(self):
        self.panel.add_layers([self.art])
        expected = np.asarray(self.project.load_sign(self.key))
        np.testing.assert_array_equal(np.asarray(self.canvas._source), expected)
        np.testing.assert_array_equal(np.asarray(self.editor.model_preview._image), expected)
        self.project.edited_images.append(self.key)
        with patch("modeller.SignGridPreview") as preview:
            self.editor.image_panel.preview_edited()
        preview_image = preview.call_args.args[1][0][1]
        self.assertEqual(preview_image.getpixel((99, 59))[:3], (255, 0, 0))
        with patch("modeller.filedialog.askdirectory", return_value=self.folder), \
                patch("modeller.show_message"), patch("modeller.sign_model.export_sign_glb") as export:
            self.editor.image_panel.export_edited()
        np.testing.assert_array_equal(np.asarray(export.call_args.args[1]), expected)
        self.assertEqual(os.path.basename(export.call_args.args[0]), "My_sign.glb")

    def test_drag_resize_nudge_and_mode_do_not_change_geometry(self):
        outline = copy.deepcopy(self.canvas._outline)
        dimensions = copy.deepcopy(self.project.data["dimensions"][self.key])
        selected = self.recipe["layers"][0]
        cx = (selected["x"] * 200 - self.canvas._ox) * self.canvas._scale
        cy = (selected["y"] * 120 - self.canvas._oy) * self.canvas._scale
        self.canvas._start_node_edit(SimpleNamespace(x=cx, y=cy))
        self.assertEqual(self.canvas.selected_layer, 0)
        self.canvas._drag_node_edit(SimpleNamespace(x=cx + 20, y=cy + 10))
        self.canvas._end_left_drag(None)
        self.assertAlmostEqual(selected["x"], 0.6)
        self.assertAlmostEqual(selected["y"], 0.5 + 10 / 120)
        corner_x, corner_y = self.canvas._screen_corners(selected)[2]
        self.canvas._start_node_edit(SimpleNamespace(x=corner_x, y=corner_y))
        self.canvas._drag_node_edit(SimpleNamespace(x=corner_x + 20, y=corner_y + 20))
        self.canvas._end_left_drag(None)
        self.assertGreater(selected["width"], 0.3)
        old_x = selected["x"]
        self.canvas._nudge(SimpleNamespace(state=1), 1, 0)
        self.assertAlmostEqual(selected["x"], old_x + 10 / 200)
        self.assertEqual(self.canvas._outline, outline)
        self.assertEqual(self.project.data["dimensions"][self.key], dimensions)
        self.assertTrue(self.editor.model_preview.requests[-1][3]["preserve_camera"])
        self.panel._mode.set("outline")
        self.panel._set_mode()
        old_x = selected["x"]
        self.canvas._nudge(SimpleNamespace(state=0), 1, 0)
        self.assertEqual(selected["x"], old_x)
        self.assertTrue(self.canvas._outline_edit)

    def test_layer_list_order_visibility_controls_and_remove(self):
        self.panel.add_layers([self.art])
        self.assertEqual(self.canvas.selected_layer, 1)
        self.panel._fields["angle"][0].set("90")
        self.panel._fields["opacity"][0].set("50")
        self.panel._commit()
        self.assertEqual(self.recipe["layers"][1]["angle"], 90)
        self.assertEqual(self.recipe["layers"][1]["opacity"], 0.5)
        self.panel._visible.set(False)
        self.panel._visibility()
        self.assertFalse(self.recipe["layers"][1]["visible"])
        self.assertTrue(self.panel._list.get(0).startswith("[HIDDEN]"))
        self.panel._reorder(-1)
        self.assertEqual(self.canvas.selected_layer, 0)
        self.assertEqual(self.recipe["layers"][0]["angle"], 90)
        self.panel._remove()
        self.assertEqual(len(self.recipe["layers"]), 1)
        self.assertIsNone(self.canvas.selected_layer)
        self.assertTrue(self.editor._dirty)

    def test_invalid_numeric_edit_is_reported_without_mutation(self):
        self.canvas.select_layer(0)
        previous = copy.deepcopy(self.recipe["layers"][0])
        self.panel._fields["width"][0].set("nan")
        with patch("modeller.show_message") as message:
            self.panel._commit()
        message.assert_called_once()
        self.assertEqual(self.recipe["layers"][0], previous)

    def test_save_commits_focused_fields_and_name_without_focus_out(self):
        self.canvas.select_layer(0)
        self.panel._fields["angle"][0].set("45")
        self.panel._sign_name_var.set("Renamed sign")
        self.assertTrue(self.editor.save_sign())
        saved = Project.load(self.folder).composition_for(self.key)
        self.assertEqual(saved["name"], "Renamed sign")
        self.assertEqual(saved["layers"][0]["angle"], 45)
        self.assertFalse(self.editor._dirty)

    def test_selecting_layer_does_not_round_saved_transforms_or_mark_dirty(self):
        self.recipe["layers"][0]["width"] = 0.123456789
        self.editor.save_sign()
        self.canvas.select_layer(0)
        self.assertTrue(self.panel.commit_pending())
        self.assertFalse(self.editor._dirty)
        self.assertEqual(self.recipe["layers"][0]["width"], 0.123456789)

    def test_selecting_another_layer_commits_pending_transform_to_previous_layer(self):
        self.panel.add_layers([self.art])
        self.canvas.select_layer(0)
        self.panel._fields["angle"][0].set("35")
        self.canvas.select_layer(1)
        self.assertEqual(self.recipe["layers"][0]["angle"], 35)
        self.assertEqual(self.recipe["layers"][1]["angle"], 0)
        self.assertEqual(self.panel._fields["angle"][0].get(), "0")

    def test_library_picker_filters_previews_and_accepts_multiple_layers(self):
        dialog = LibraryLayerDialog(self.panel, self.project)
        dialog._search.set("symbol")
        self.assertEqual(dialog._matches, [self.art])
        dialog._list.selection_set(0)
        dialog._show_preview()
        self.assertIsNotNone(dialog._photo)
        dialog._search.set("")
        dialog._list.selection_set(0, "end")
        dialog.after(30, dialog._add)
        self.assertEqual(dialog.show(), [self.base, self.art])

    def test_adding_unreadable_image_is_atomic(self):
        before = copy.deepcopy(self.recipe["layers"])
        with patch("modeller.show_message") as message:
            self.panel.add_layers([self.art, os.path.join(self.folder, "missing.png")])
        message.assert_called_once()
        self.assertEqual(self.recipe["layers"], before)

    def test_real_thumbnail_loader_invalidates_when_recipe_changes(self):
        loader = ThumbnailLoader(self.root, 64)
        received = []
        loader.request(self.key, received.append, self.recipe, RECTANGLE)
        deadline = time.monotonic() + 5
        while not received and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertTrue(received)
        first = received[-1]
        self.assertEqual(ImageTk.getimage(first).getpixel((32, 19))[:3], (255, 0, 0))
        self.recipe["layers"][0]["visible"] = False
        loader.request(self.key, received.append, self.recipe, RECTANGLE)
        while len(received) < 2 and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertEqual(len(received), 2)
        self.assertIsNot(received[-1], first)
        self.assertEqual(ImageTk.getimage(received[-1]).getpixel((32, 19))[:3], (255, 255, 255))

    def test_save_discard_and_cancel_cover_layer_changes(self):
        self.canvas.select_layer(0)
        self.canvas._nudge(SimpleNamespace(state=0), 1, 0)
        self.assertTrue(self.editor.save_sign())
        saved = copy.deepcopy(self.recipe)
        self.canvas._nudge(SimpleNamespace(state=1), 1, 0)
        with patch("modeller.UnsavedChangesDialog") as dialog:
            dialog.return_value.show.return_value = "cancel"
            self.assertFalse(self.editor._load_image(self.art))
        self.assertEqual(self.editor._active_path, self.key)
        with patch("modeller.UnsavedChangesDialog") as dialog:
            dialog.return_value.show.return_value = "discard"
            self.assertTrue(self.editor._resolve_unsaved())
        self.wait_loaded()
        self.assertEqual(self.project.composition_for(self.key), saved)
        self.assertEqual(Project.load(self.folder).composition_for(self.key), saved)
        self.assertFalse(self.editor._dirty)
        np.testing.assert_array_equal(np.asarray(self.canvas._source),
                                      np.asarray(self.project.load_sign(self.key)))

    def test_creating_and_discarding_new_design_restores_background(self):
        with patch("modeller.PromptDialog") as prompt:
            prompt.return_value.show.return_value = "Independent copy"
            self.editor.create_composition()
        self.wait_loaded()
        created = self.editor._active_path
        self.assertNotEqual(created, self.key)
        self.assertTrue(self.editor._dirty)
        with patch("modeller.UnsavedChangesDialog") as dialog:
            dialog.return_value.show.return_value = "discard"
            self.editor._resolve_unsaved()
        self.wait_loaded()
        self.assertNotIn(created, self.project.data["compositions"])
        self.assertEqual(self.editor._active_path, self.base)
        self.assertIsNone(self.canvas.composition)

    def test_small_window_keeps_inspector_scrollable(self):
        self.root.geometry("800x500")
        self.root.update()
        self.assertGreater(self.panel._scroll.inner.winfo_reqheight(),
                           self.panel._scroll.canvas.winfo_height())
        self.panel._scroll.canvas.yview_moveto(1)
        self.root.update()
        self.assertGreater(self.panel._scroll.canvas.yview()[0], 0)

    def test_default_window_shows_all_transform_controls_without_scrolling(self):
        self.root.geometry("1200x800")
        self.root.update()
        viewport = self.panel._scroll.canvas
        opacity_entry = self.panel._fields["opacity"][1]
        self.assertLessEqual(opacity_entry.winfo_rooty() + opacity_entry.winfo_height(),
                             viewport.winfo_rooty() + viewport.winfo_height())

    def test_missing_layer_preview_and_export_are_explicit_errors(self):
        self.project.edited_images.append(self.key)
        self.recipe["layers"][0]["path"] = os.path.join(self.folder, "missing.png")
        with patch("modeller.show_message") as message, patch("modeller.SignGridPreview") as preview:
            self.editor.image_panel.preview_edited()
        self.assertIn("missing.png", message.call_args.args[2])
        preview.assert_not_called()
        with patch("modeller.filedialog.askdirectory", return_value=self.folder), \
                patch("modeller.show_message") as message, patch("modeller.sign_model.export_sign_glb") as export:
            self.editor.image_panel.export_edited()
        self.assertIn("missing.png", message.call_args.args[2])
        export.assert_not_called()

    def test_export_preserves_periods_in_design_name(self):
        self.recipe["name"] = "Design 1.5"
        self.panel.refresh()
        self.project.edited_images.append(self.key)
        with patch("modeller.filedialog.askdirectory", return_value=self.folder), \
                patch("modeller.show_message"), patch("modeller.sign_model.export_sign_glb") as export:
            self.editor.image_panel.export_edited()
        self.assertEqual(os.path.basename(export.call_args.args[0]), "Design_1.5.glb")

    def test_modeldesk_exports_only_selected_signs_to_separate_project_folders(self):
        panel = self.editor.image_panel
        self.recipe["name"] = "Design 1.5"
        self.panel.refresh()
        second = os.path.join(self.folder, "design 1.svg.png")
        with Image.open(self.base) as source:
            source.save(second)
        self.project.edited_images.extend([self.key, self.base, second])
        self.project.export_excluded.append(self.base)
        with patch("modeller.filedialog.askdirectory") as choose_folder, \
                patch("modeller.show_message") as message:
            panel.export_modeldesk()
        choose_folder.assert_not_called()
        destination = os.path.join(self.folder, "models_model_desk")
        self.assertEqual(set(os.listdir(destination)), {"$Design_1", "$design_1_2"})
        self.assertTrue(os.path.isfile(os.path.join(destination, "$Design_1", "Design_1.glb")))
        self.assertTrue(os.path.isfile(os.path.join(destination, "$design_1_2", "design_1_2.glb")))
        self.assertEqual(message.call_args.args[1], "Export complete")

    def test_missing_staged_single_image_is_not_silently_skipped(self):
        missing = os.path.join(self.folder, "gone.png")
        self.project.edited_images.append(missing)
        with patch("modeller.show_message") as message:
            self.editor.image_panel.preview_edited()
        self.assertEqual(message.call_args.args[1], "Preview failed")

    def test_failed_composition_load_clears_previous_preview(self):
        second = self.project.create_composition(self.base, "Missing artwork")
        self.project.composition_for(second)["layers"].append(
            layer(os.path.join(self.folder, "missing.png")))
        self.assertIsNotNone(self.editor.model_preview._image)
        self.editor.image_panel.select(second)
        self.wait_loaded()
        self.assertIsNone(self.editor.model_preview._image)
        self.assertIsNone(self.canvas._source)
        self.assertIn("missing.png", self.canvas._message)

    def test_staged_thumbnail_and_search_resolve_composition_names(self):
        self.project.edited_images.append(self.key)
        self.editor.image_panel.refresh()
        self.editor.image_panel._search_var.set("my sign")
        self.editor.image_panel._apply_search()
        sections = self.editor.image_panel._sections
        self.assertEqual(len(sections), 1, (self.project.sign_name(self.key),
                                          self.editor.image_panel._all_sections))
        self.assertEqual(sections[0][2], [self.key])
        self.editor.image_panel.request(self.key, Mock())
        request = self.editor.loader.request.call_args.args
        self.assertEqual(request[2], self.recipe)
        self.assertEqual(request[3], RECTANGLE)

    def test_stale_worker_results_cannot_replace_current_design(self):
        canvas = self.canvas
        canvas._results.put((object(), ValueError("obsolete")))
        canvas._results.put((canvas._token, (canvas._image, canvas._source,
                                           canvas._outline, canvas.sources)))
        canvas._poll()
        self.assertIsNotNone(canvas._source)
        self.assertNotIn("obsolete", canvas._message)


if __name__ == "__main__":
    unittest.main()
