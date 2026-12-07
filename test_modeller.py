import copy
import os
import sys
import tempfile
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image, ImageTk

from modeller import (
    App, BG, FG, IMAGES_PER_PAGE, MODEL_PREVIEW_SIZE, ImagePanel, Open3DPreview,
    Project, ScrollFrame, SignEditor, SignGridPreview,
)


def wait_for_ui(root, ready):
    deadline = time.monotonic() + 3
    while not ready() and time.monotonic() < deadline:
        root.update()
        time.sleep(0.005)
    if not ready():
        raise AssertionError("Timed out waiting for the UI")


class NewProjectTests(unittest.TestCase):
    def test_empty_project_opens_without_optional_icons_or_3d_renderer(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("modeller.PROJECTS_DIR", folder))
        app = App()
        self.addCleanup(app.destroy)
        app.withdraw()
        open_image = Image.open

        def without_icons(path, *args, **kwargs):
            if os.path.dirname(os.fspath(path)).endswith(os.sep + "icons"):
                raise FileNotFoundError(path)
            return open_image(path, *args, **kwargs)

        with patch("modeller.Image.open", side_effect=without_icons), \
                patch("modeller.PromptDialog") as prompt, \
                patch("modeller.Open3DPreview._initialize") as initialize:
            prompt.return_value.show.return_value = "New Sign Project"
            app._page.new_project()
            self.assertIsInstance(app._page, SignEditor)
            self.assertEqual(app._page.image_panel.empty.winfo_manager(), "place")
            self.assertEqual(Project.load(app._page.project.path).name, "New Sign Project")
            elapsed = tk.BooleanVar(app)
            app.after(400, lambda: elapsed.set(True))
            app.wait_variable(elapsed)
            initialize.assert_not_called()

            preview = app._page.model_preview
            preview.request(Image.new("RGBA", (4, 4)), [(0, 0), (1, 0), (1, 1), (0, 1)])
            wait_for_ui(app, lambda: initialize.called)
            initialize.assert_called_once()


class Open3DPreviewTests(unittest.TestCase):
    def test_canvas_resize_reuses_fixed_render_target_and_updates_frame_aspect(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        preview = Open3DPreview(root)
        renderer = Mock()
        renderer.scene.bounding_box.get_extent.return_value = (1.0, 1.0, 1.0)
        renderer.render_to_image.return_value = Image.new(
            "RGB", (MODEL_PREVIEW_SIZE, MODEL_PREVIEW_SIZE), "red")
        create_renderer = Mock(return_value=renderer)
        rendering = SimpleNamespace(
            OffscreenRenderer=create_renderer,
            Camera=SimpleNamespace(FovType=SimpleNamespace(Vertical="vertical")),
        )
        with patch.dict(sys.modules, {"open3d": SimpleNamespace(
                visualization=SimpleNamespace(rendering=rendering))}):
            preview._initialize()

        for width, height, expected_size in (
                (600, 300, (MODEL_PREVIEW_SIZE, MODEL_PREVIEW_SIZE // 2)),
                (300, 600, (MODEL_PREVIEW_SIZE // 2, MODEL_PREVIEW_SIZE))):
            with patch.object(preview._canvas, "winfo_width", return_value=width), \
                    patch.object(preview._canvas, "winfo_height", return_value=height):
                preview._resize_preview(SimpleNamespace(width=width, height=height))
                preview._capture_frame()
            self.assertEqual(preview._frame.size, expected_size)

        create_renderer.assert_called_once_with(MODEL_PREVIEW_SIZE, MODEL_PREVIEW_SIZE)
        self.assertEqual(renderer.render_to_image.call_count, 2)


class SignSettingsInheritanceTests(unittest.TestCase):
    def setUp(self):
        self.previous = os.path.abspath("previous.png")
        self.target = os.path.abspath("target.png")
        self.project = Project(os.getcwd(), {
            "thickness_unit": "mm",
            "thickness": 10.0,
        })
        self.project.set_dimensions(self.previous, 600.0, 300.0, True)
        self.project.set_thickness(self.previous, 12.0)
        self.project.set_show_bolts(self.previous, False)
        self.project.set_dimensions(self.target, 450.0, 450.0, True)
        self.project.set_thickness(self.target, 10.0)
        self.project.set_show_bolts(self.target, True)
        self.editor = SimpleNamespace(
            project=self.project,
            _active_path=self.previous,
            _loading_image=False,
            _resolve_unsaved=Mock(return_value=True),
            canvas_view=SimpleNamespace(load=Mock()),
        )

    def test_unstaged_sign_inherits_previous_settings(self):
        self.assertTrue(SignEditor._load_image(self.editor, self.target))
        self.assertEqual(self.project.settings_for(self.target), (12.0, False))
        self.assertEqual(self.project.data["dimensions"][self.target],
                         self.project.data["dimensions"][self.previous])
        self.assertIsNot(self.project.data["dimensions"][self.target],
                         self.project.data["dimensions"][self.previous])
        self.editor.canvas_view.load.assert_called_once_with(
            self.target, self.project.shape_for(self.target))

    def test_linked_height_uses_new_sign_aspect_ratio(self):
        SignEditor._load_image(self.editor, self.target)
        outline = [[0, 0], [1, 0], [1, 1], [0, 1]]
        self.assertEqual(
            self.project.dimensions_for(self.target, outline, (100, 200)),
            (600.0, 1200.0, True))

    def test_unlinked_sign_keeps_both_dimensions(self):
        self.project.set_dimensions(self.previous, 600.0, 300.0, False)
        SignEditor._load_image(self.editor, self.target)
        outline = [[0, 0], [1, 0], [1, 1], [0, 1]]
        self.assertEqual(
            self.project.dimensions_for(self.target, outline, (100, 200)),
            (600.0, 300.0, False))

    def test_staged_sign_keeps_own_settings(self):
        self.project.edited_images.append(self.target)
        SignEditor._load_image(self.editor, self.target)
        self.assertEqual(self.project.settings_for(self.target), (10.0, True))
        self.assertEqual(self.project.data["dimensions"][self.target]["width_mm"], 450.0)

    def test_first_sign_keeps_defaults(self):
        self.editor._active_path = None
        SignEditor._load_image(self.editor, self.target)
        self.assertEqual(self.project.settings_for(self.target), (10.0, True))
        self.assertEqual(self.project.data["dimensions"][self.target]["width_mm"], 450.0)

    def test_cancel_does_not_change_sign_or_settings(self):
        self.editor._resolve_unsaved.return_value = False
        before = copy.deepcopy(self.project.data)
        self.assertFalse(SignEditor._load_image(self.editor, self.target))
        self.assertEqual(self.project.data, before)
        self.assertEqual(self.editor._active_path, self.previous)
        self.editor.canvas_view.load.assert_not_called()

    def test_discarded_settings_are_not_inherited(self):
        def discard(reload_current):
            self.assertFalse(reload_current)
            self.project.set_dimensions(self.previous, 500.0, 250.0, True)
            self.project.set_thickness(self.previous, 8.0)
            return True

        self.editor._resolve_unsaved.side_effect = discard
        SignEditor._load_image(self.editor, self.target)
        self.assertEqual(self.project.settings_for(self.target), (8.0, False))
        self.assertEqual(self.project.data["dimensions"][self.target]["width_mm"], 500.0)


class ImageSearchTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.paths = [os.path.abspath(f"sign-{i:03}.png") for i in range(IMAGES_PER_PAGE + 1)]
        self.folder = os.path.abspath("test-images")
        self.folder_image = os.path.join(self.folder, "STOP.PNG")
        self.project = Project(os.getcwd(), {
            "thickness_unit": "mm",
            "images": self.paths,
            "folders": [self.folder],
        })
        self.on_select = Mock()
        self.folder_listing = self.enterContext(
            patch("modeller.list_folder_images", return_value=[self.folder_image]))
        self.panel = ImagePanel(self.root, self.project, Mock(), self.on_select)

    def search(self, query):
        self.panel._search_var.set(query)
        wait_for_ui(self.root, lambda: self.panel._search_after_id is None)

    def test_search_filters_all_pages_and_folders_case_insensitively(self):
        self.panel._go_to(1)
        self.search("  stop  ")
        self.assertEqual(self.panel._page, 0)
        self.assertEqual(self.panel._sections[0][2], [self.folder_image])
        self.assertEqual(len(self.panel._sections), 1)
        self.folder_listing.assert_called_once_with(self.folder)

    def test_clear_restores_images_and_pagination(self):
        self.search("stop")
        self.search("")
        self.assertEqual(self.panel._sections, self.panel._all_sections)
        self.assertEqual(len(self.panel._pages), 2)

    def test_no_matches_displays_message_and_preserves_selection(self):
        self.panel.select(self.paths[0])
        self.search("not-a-sign")
        self.assertEqual(self.panel._sections, [])
        self.assertEqual(self.panel.page_label.cget("text"), "PAGE 1 / 1")
        self.assertEqual(self.panel.scroll.inner.pack_slaves()[0].cget("text"), "NO MATCHING IMAGES")
        self.assertEqual(self.panel._selected, self.paths[0])
        self.on_select.assert_called_once_with(self.paths[0])

    def test_staged_sign_can_be_opened_when_filtered_out(self):
        target = self.paths[-1]
        self.project.edited_images.append(target)
        self.panel.refresh_edited_state()
        self.search("stop")
        self.assertIn(target, self.panel._staged_rows)
        self.panel._open_staged(target)
        self.assertEqual(self.panel._search_var.get(), "")
        self.assertEqual(self.panel._selected, target)
        self.on_select.assert_called_once_with(target)

    def test_typing_renders_only_last_query_and_keeps_staging_rows(self):
        target = self.paths[-1]
        self.project.edited_images.append(target)
        self.panel.refresh_edited_state()
        staged_row = self.panel._staged_rows[target]
        with patch.object(self.panel, "_render_page", wraps=self.panel._render_page) as render:
            for query in ("s", "st", "sto", "stop"):
                self.panel._search_var.set(query)
            render.assert_not_called()
            wait_for_ui(self.root, lambda: self.panel._search_after_id is None)
            render.assert_called_once()
        self.assertEqual(self.panel._sections[0][2], [self.folder_image])
        self.assertIs(self.panel._staged_rows[target], staged_row)

    def test_large_page_yields_then_builds_remaining_cells(self):
        first = self.panel._groups[0]
        cell_counts = []
        self.root.after(0, lambda: cell_counts.append(len(first._cells)))
        wait_for_ui(self.root, lambda: bool(cell_counts))
        self.assertLess(cell_counts[0], IMAGES_PER_PAGE)
        wait_for_ui(self.root, lambda: len(first._cells) == IMAGES_PER_PAGE)
        self.assertIn(self.paths[IMAGES_PER_PAGE - 1], first._thumbs)

    def test_switching_pages_cancels_incomplete_gallery_build(self):
        first = self.panel._groups[0]
        self.assertLess(len(first._cells), IMAGES_PER_PAGE)
        self.panel._go_to(1)
        self.assertEqual(first.winfo_manager(), "")
        self.assertIn(self.paths[-1], self.panel._groups[0]._thumbs)
        wait_for_ui(self.root, lambda: not first.winfo_exists())

    def test_refresh_preserves_search(self):
        self.panel._search_var.set("stop")
        self.panel.refresh()
        self.assertEqual(self.panel._search_var.get(), "stop")
        self.assertEqual(self.panel._sections[0][2], [self.folder_image])

    def test_search_displays_cached_thumbnails_after_layout(self):
        photo = ImageTk.PhotoImage(Image.new("RGB", (64, 64), "red"), master=self.root)
        self.panel.loader.request.side_effect = lambda path, callback: callback(photo)
        self.panel.pack(fill="both", expand=True)
        self.root.geometry("600x850")
        self.root.deiconify()
        self.panel.refresh()
        self.root.update()
        for query in ("stop", "sign-100", "stop"):
            self.search(query)
            self.root.update()
            thumb = next(iter(self.panel._groups[0]._thumbs.values()))
            displayed = ImageTk.getimage(thumb._photo).convert("RGB")
            self.assertEqual(displayed.getpixel((32, 32)), (255, 0, 0))

    def test_image_area_and_export_separators_are_invisible(self):
        toolbar_children = self.panel.toolbar.winfo_children()
        footer_children = self.panel.footer.winfo_children()
        separators = [toolbar_children[-1], footer_children[0], footer_children[-2]]
        for separator in separators:
            self.assertIsInstance(separator, tk.Frame)
            self.assertEqual(separator.cget("bg"), BG)
            self.assertEqual(int(separator.cget("height")), 1)
        self.assertEqual(footer_children[2].cget("bg"), FG)

    def test_staging_uses_smaller_images_and_fits_five_rows(self):
        self.project.edited_images.extend(self.paths[:5])
        self.panel.refresh_edited_state()
        photo = ImageTk.PhotoImage(Image.new("RGB", (64, 32), "red"), master=self.root)
        for call in self.panel.loader.request.call_args_list[-5:]:
            call.args[1](photo)
        for row, thumb, _, _, _ in self.panel._staged_rows.values():
            self.assertEqual((thumb._photo.width(), thumb._photo.height()), (32, 16))
            self.assertEqual(int(thumb.cget("width")), 32)
            self.assertEqual(int(row.pack_info()["pady"]), 2)
        self.assertEqual((photo.width(), photo.height()), (64, 32))
        self.root.update_idletasks()
        total_height = sum(row.winfo_reqheight() + 4
                           for row, _, _, _, _ in self.panel._staged_rows.values())
        self.assertLessEqual(total_height, int(self.panel.staging_scroll.canvas.cget("height")))


class StagingAutosaveTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = os.path.abspath("sign.png")
        self.project = Project(folder, {"thickness_unit": "mm", "thickness": 10.0})
        self.project.save()
        self.editor = SimpleNamespace(
            project=self.project,
            SIGN_DATA_KEYS=SignEditor.SIGN_DATA_KEYS,
            _dirty=True,
            _save_status=Mock(),
            _capture_sign_state=lambda: SignEditor._capture_sign_state(self.editor),
        )
        self.editor._saved_sign_state = self.editor._capture_sign_state()
        self.panel = SimpleNamespace(
            project=self.project,
            _on_stage_add=lambda: SignEditor.save_sign(self.editor),
            _on_stage_change=Mock(),
            refresh_edited_state=Mock(),
        )

    def test_adding_sign_persists_staging_and_sign_settings(self):
        outline = [[0, 0], [1, 0], [1, 1]]
        self.project.set_shape(self.path, outline)
        self.project.set_dimensions(self.path, 600.0, 300.0, False)
        self.project.set_thickness(self.path, 12.0)
        self.project.set_show_bolts(self.path, False)

        ImagePanel.toggle_staged(self.panel, self.path)

        saved = Project.load(self.project.path)
        self.assertIn(self.path, saved.edited_images)
        self.assertEqual(saved.shape_for(self.path), outline)
        self.assertEqual(saved.settings_for(self.path), (12.0, False))
        self.assertEqual(saved.data["dimensions"][self.path],
                         {"width_mm": 600.0, "height_mm": 300.0, "linked": False})
        self.assertFalse(self.editor._dirty)
        self.editor._save_status.configure.assert_called_once_with(text="SAVED")
        self.assertIn(self.path, self.editor._saved_sign_state["edited_images"])
        self.panel._on_stage_change.assert_not_called()
        self.panel.refresh_edited_state.assert_called_once()

    def test_failed_save_rolls_back_staging_and_preserves_edits(self):
        before = copy.deepcopy(self.editor._saved_sign_state)
        self.project.set_thickness(self.path, 12.0)
        with patch.object(self.project, "save", side_effect=OSError("disk full")), \
                patch("modeller.show_message") as message:
            ImagePanel.toggle_staged(self.panel, self.path)

        self.assertNotIn(self.path, self.project.edited_images)
        self.assertNotIn(self.path, Project.load(self.project.path).edited_images)
        self.assertEqual(self.project.settings_for(self.path)[0], 12.0)
        self.assertTrue(self.editor._dirty)
        self.assertEqual(self.editor._saved_sign_state, before)
        message.assert_called_once()
        self.panel.refresh_edited_state.assert_not_called()
        self.panel._on_stage_change.assert_not_called()

    def test_removing_sign_keeps_existing_unsaved_behavior(self):
        self.project.edited_images.append(self.path)
        self.project.export_excluded.append(self.path)
        self.project.save()
        ImagePanel.toggle_staged(self.panel, self.path)
        self.assertNotIn(self.path, self.project.edited_images)
        self.assertNotIn(self.path, self.project.export_excluded)
        self.assertIn(self.path, Project.load(self.project.path).edited_images)
        self.panel._on_stage_change.assert_called_once()
        self.editor._save_status.configure.assert_not_called()


class ScrollFadeTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.scroll = ScrollFrame(self.root, fade_images=True)
        self.label = tk.Label(self.scroll.inner)
        self.photo = ImageTk.PhotoImage(Image.new("RGB", (32, 30), "white"), master=self.root)
        self.scroll.set_thumbnail(self.label, self.photo)
        self.scroll.after_cancel(self.scroll._fade_after_id)
        self.scroll._fade_after_id = None

    def render_at(self, top):
        with patch.object(self.scroll.canvas, "winfo_height", return_value=100), \
                patch.object(self.scroll.canvas, "winfo_rooty", return_value=0), \
                patch.object(self.label, "winfo_height", return_value=30), \
                patch.object(self.label, "winfo_rooty", return_value=top):
            self.scroll._update_fades()
        return ImageTk.getimage(self.label._photo).convert("RGB")

    def test_top_fade_is_ten_pixels(self):
        image = self.render_at(0)
        self.assertEqual(image.getpixel((0, 0)), (0, 0, 0))
        self.assertEqual(image.getpixel((0, 4)), (113, 113, 113))
        self.assertEqual(image.getpixel((0, 9)), (255, 255, 255))
        self.assertEqual(image.getpixel((0, 10)), (255, 255, 255))

    def test_bottom_fade_and_scroll_restore_original(self):
        image = self.render_at(80)
        self.assertEqual(image.getpixel((0, 10)), (255, 255, 255))
        self.assertEqual(image.getpixel((0, 15)), (113, 113, 113))
        self.assertEqual(image.getpixel((0, 19)), (0, 0, 0))
        image = self.render_at(30)
        self.assertIs(self.label._photo, self.photo)
        self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
        self.assertEqual(ImageTk.getimage(self.photo).getpixel((0, 0))[:3], (255, 255, 255))

    def test_destroyed_thumbnails_are_removed(self):
        self.label.destroy()
        self.scroll._update_fades()
        self.assertFalse(self.scroll._thumbnails)


class SignGridPreviewTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.project = Project(self.folder, {"thickness_unit": "mm"})
        self.paths = []
        for index, (width, height) in enumerate(((600, 300), (150, 450), (900, 900))):
            path = os.path.join(self.folder, f"sign-{index}.png")
            Image.new("RGBA", (100, 100), "red").save(path)
            self.paths.append(path)
            self.project.edited_images.append(path)
            self.project.set_shape(path, [[0.25, 0.25], [0.75, 0.25], [0.75, 0.75], [0.25, 0.75]])
            self.project.set_dimensions(path, width, height, False)
        self.project.export_excluded.append(self.paths[-1])
        self.panel = ImagePanel(self.root, self.project, Mock(), Mock())

    def test_preview_uses_export_selection_and_cropped_sign_dimensions(self):
        with patch("modeller.SignGridPreview") as preview:
            self.panel.preview_edited()
        signs = preview.call_args.args[1]
        self.assertEqual([sign[0] for sign in signs], self.paths[:2])
        self.assertEqual([sign[1].size for sign in signs], [(50, 50), (50, 50)])
        self.assertEqual([sign[2:] for sign in signs], [(600, 300), (150, 450)])

    def test_grid_cells_and_images_share_one_physical_scale(self):
        signs = [(self.paths[0], Image.new("RGBA", (50, 50), "red"), 600, 300),
                 (self.paths[1], Image.new("RGBA", (50, 50), "blue"), 150, 450)]
        preview = SignGridPreview(self.panel, signs)
        preview.update()
        self.assertEqual(len(preview._photos), 2)
        preview._draw_grid(400)
        self.assertEqual(preview._cell_mm, 600)
        self.assertEqual([(photo.width(), photo.height()) for photo in preview._photos],
                         [(200, 100), (50, 150)])
        self.assertEqual(int(preview._canvas.cget("height")), 200)
        preview._draw_grid(200)
        self.assertEqual(int(preview._canvas.cget("height")), 400)
        self.assertEqual([(photo.width(), photo.height()) for photo in preview._photos],
                         [(200, 100), (50, 150)])
        preview.destroy()

    def test_click_selects_sign_and_dimension_edit_autosaves_and_rescales(self):
        signs = [(self.paths[0], Image.new("RGBA", (50, 50), "red"), 600, 300),
                 (self.paths[1], Image.new("RGBA", (50, 50), "blue"), 150, 450)]
        preview = SignGridPreview(self.panel, signs)
        preview._draw_grid(400)
        item = next(item for item in preview._canvas.find_all()
                    if preview._canvas.type(item) == "image")
        self.assertTrue(preview._canvas.tag_bind(item, "<Button-1>"))
        preview._select_sign(0)
        preview._entries["width"].delete(0, "end")
        preview._entries["width"].insert(0, "900")
        preview._commit_options("width")
        saved = Project.load(self.folder)
        self.assertEqual(saved.data["dimensions"][self.paths[0]]["width_mm"], 900)
        self.assertEqual(preview._cell_mm, 900)
        self.assertEqual(preview._signs[1][2:], (150, 450))
        preview.destroy()

    def test_preview_option_toggles_and_linked_dimensions_autosave(self):
        signs = [(self.paths[0], Image.new("RGBA", (100, 50), "red"), 600, 300)]
        preview = SignGridPreview(self.panel, signs)
        preview._select_sign(0)
        preview._linked_var.set(True)
        preview._commit_options("linked")
        preview._entries["width"].delete(0, "end")
        preview._entries["width"].insert(0, "800")
        preview._commit_options("width")
        preview._entries["thickness"].delete(0, "end")
        preview._entries["thickness"].insert(0, "15")
        preview._bolts_var.set(False)
        preview._commit_options("bolts")
        saved = Project.load(self.folder)
        self.assertEqual(saved.data["dimensions"][self.paths[0]],
                         {"width_mm": 800, "height_mm": 400, "linked": True})
        self.assertEqual(saved.settings_for(self.paths[0]), (15, False))
        preview.destroy()

    def test_preview_save_failure_restores_previous_options(self):
        signs = [(self.paths[0], Image.new("RGBA", (50, 50), "red"), 600, 300)]
        preview = SignGridPreview(self.panel, signs)
        preview._select_sign(0)
        before = copy.deepcopy(self.project.data)
        preview._entries["width"].delete(0, "end")
        preview._entries["width"].insert(0, "900")
        with patch.object(self.project, "save", side_effect=OSError("disk full")), \
                patch("modeller.show_message") as message:
            preview._commit_options("width")
        self.assertEqual(self.project.data, before)
        self.assertEqual(preview._signs[0][2:], (600, 300))
        message.assert_called_once()
        preview.destroy()

    def test_preview_edit_uses_editor_save_callback(self):
        signs = [(self.paths[0], Image.new("RGBA", (50, 50), "red"), 600, 300)]
        callback = Mock(side_effect=lambda path: self.project.save() or True)
        preview = SignGridPreview(self.panel, signs, on_options_save=callback)
        preview._select_sign(0)
        preview._bolts_var.set(False)
        preview._commit_options("bolts")
        callback.assert_called_once_with(self.paths[0])
        self.assertFalse(Project.load(self.folder).settings_for(self.paths[0])[1])
        preview.destroy()

    def test_no_export_selection_does_not_open_preview(self):
        self.project.export_excluded.extend(self.paths[:2])
        with patch("modeller.SignGridPreview") as preview, patch("modeller.show_message") as message:
            self.panel.preview_edited()
        preview.assert_not_called()
        message.assert_called_once()

    def test_image_read_failure_is_reported(self):
        with open(self.paths[0], "wb") as target:
            target.write(b"invalid image")
        with patch("modeller.SignGridPreview") as preview, patch("modeller.show_message") as message:
            self.panel.preview_edited()
        preview.assert_not_called()
        message.assert_called_once()
        self.assertEqual(message.call_args.args[1], "Preview failed")


if __name__ == "__main__":
    unittest.main()
