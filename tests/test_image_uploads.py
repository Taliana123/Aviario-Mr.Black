import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.datastructures import FileStorage

import app


class ImageUploadTests(unittest.TestCase):
    def test_valid_png_is_saved_with_generated_filename(self):
        image_data = b"\x89PNG\r\n\x1a\n" + b"test-image"
        upload = FileStorage(stream=io.BytesIO(image_data), filename="my bird.png")
        validated = app._validate_image_upload(upload)

        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "UPLOAD_FOLDER", Path(directory)):
                with app.app.test_request_context():
                    image_url = app._save_validated_image(validated)

            filename = image_url.rsplit("/", 1)[-1]
            self.assertNotEqual(filename, "my bird.png")
            self.assertTrue((Path(directory) / filename).is_file())
            self.assertEqual((Path(directory) / filename).read_bytes(), image_data)

    def test_upload_rejects_unsupported_and_mismatched_formats(self):
        uploads = (
            FileStorage(stream=io.BytesIO(b"<svg></svg>"), filename="bird.svg"),
            FileStorage(stream=io.BytesIO(b"not a png"), filename="bird.png"),
        )
        for upload in uploads:
            with self.subTest(filename=upload.filename):
                with self.assertRaises(ValueError):
                    app._validate_image_upload(upload)

    def test_upload_rejects_images_over_the_size_limit(self):
        image_data = b"\x89PNG\r\n\x1a\n" + b"x" * app.MAX_IMAGE_SIZE
        upload = FileStorage(stream=io.BytesIO(image_data), filename="large.png")

        with self.assertRaisesRegex(ValueError, "8 MB"):
            app._validate_image_upload(upload)

    def test_gallery_parser_reads_json_and_legacy_comma_separated_values(self):
        self.assertEqual(app.gallery_urls('["/uploads/a.png","/uploads/b.jpg"]'),
                         ["/uploads/a.png", "/uploads/b.jpg"])
        self.assertEqual(app.gallery_urls("/uploads/a.png, /uploads/b.jpg"),
                         ["/uploads/a.png", "/uploads/b.jpg"])


class BirdImageRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "aviario.sqlite3"
        self.upload_path = Path(self.temp_dir.name) / "uploads"
        self.db_path_patch = patch.object(app, "DB_PATH", self.db_path)
        self.upload_path_patch = patch.object(app, "UPLOAD_FOLDER", self.upload_path)
        self.db_path_patch.start()
        self.upload_path_patch.start()
        app.app.config.update(TESTING=True, SECRET_KEY="test-secret")
        app.init_db()
        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute(
                "INSERT INTO users(first_name,last_name,username,email,password_hash,role) "
                "VALUES('Admin','Test','admin','admin@example.com','unused','superadmin')"
            )
            connection.commit()
        finally:
            connection.close()
        self.client = app.app.test_client()
        with self.client.session_transaction() as session:
            session["user_id"] = 1
            session["csrf_token"] = "test-csrf"

    def tearDown(self):
        self.upload_path_patch.stop()
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def test_create_bird_uploads_main_and_gallery_and_serves_saved_photo(self):
        main_image = b"\x89PNG\r\n\x1a\nmain-image"
        gallery_image = b"\xff\xd8\xffgallery-image"
        response = self.client.post(
            "/aves",
            data={
                "csrf_token": "test-csrf",
                "code": "AVE-001",
                "name": "Luna",
                "species": "Ninfa",
                "price": "120",
                "photo_file": (io.BytesIO(main_image), "luna.png"),
                "gallery_files": [(io.BytesIO(gallery_image), "luna-extra.jpg")],
            },
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 302)
        connection = sqlite3.connect(self.db_path)
        try:
            photo, gallery = connection.execute(
                "SELECT photo,gallery FROM birds WHERE code='AVE-001'"
            ).fetchone()
        finally:
            connection.close()
        self.assertTrue(photo.startswith("/uploads/"))
        self.assertEqual(len(json.loads(gallery)), 1)
        inventory = self.client.get("/aves")
        self.assertEqual(inventory.status_code, 200)
        self.assertIn('name="photo_file" type="file"', inventory.get_data(as_text=True))
        served_photo = self.client.get(photo)
        self.assertEqual(served_photo.status_code, 200)
        self.assertEqual(served_photo.data, main_image)
        served_photo.close()

    def test_edit_without_new_photo_keeps_the_existing_image(self):
        self.client.post(
            "/aves",
            data={
                "csrf_token": "test-csrf",
                "code": "AVE-002",
                "name": "Sol",
                "species": "Ninfa",
                "photo_file": (io.BytesIO(b"\xff\xd8\xffexisting"), "sol.jpg"),
            },
            content_type="multipart/form-data",
        )
        connection = sqlite3.connect(self.db_path)
        try:
            original_photo = connection.execute(
                "SELECT photo FROM birds WHERE code='AVE-002'"
            ).fetchone()[0]
        finally:
            connection.close()

        response = self.client.post(
            "/aves/1/editar",
            data={
                "csrf_token": "test-csrf",
                "name": "Sol actualizado",
                "species": "Ninfa",
            },
        )

        self.assertEqual(response.status_code, 302)
        connection = sqlite3.connect(self.db_path)
        try:
            updated_photo = connection.execute(
                "SELECT photo FROM birds WHERE code='AVE-002'"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(updated_photo, original_photo)

    def test_create_rejects_unsupported_image(self):
        response = self.client.post(
            "/aves",
            data={
                "csrf_token": "test-csrf",
                "code": "AVE-003",
                "name": "Nube",
                "species": "Ninfa",
                "photo_file": (io.BytesIO(b"<svg></svg>"), "nube.svg"),
            },
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 302)
        connection = sqlite3.connect(self.db_path)
        try:
            bird_count = connection.execute("SELECT COUNT(*) FROM birds").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(bird_count, 0)
        self.assertFalse(self.upload_path.exists())


if __name__ == "__main__":
    unittest.main()
