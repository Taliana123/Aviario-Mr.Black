import io
import json
import sqlite3
import tempfile
import unittest
from datetime import date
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
        self.assertEqual(
            app.gallery_urls('["/uploads/a.png","/uploads/b.jpg"]'),
            ["/uploads/a.png", "/uploads/b.jpg"],
        )
        self.assertEqual(
            app.gallery_urls("/uploads/a.png, /uploads/b.jpg"),
            ["/uploads/a.png", "/uploads/b.jpg"],
        )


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
                "species": "Ninfa",
                "price": "120000",
                "photo_file": (io.BytesIO(main_image), "luna.png"),
                "gallery_files": [(io.BytesIO(gallery_image), "luna-extra.jpg")],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 302)

        connection = sqlite3.connect(self.db_path)
        try:
            code, name, photo, gallery, price = connection.execute(
                "SELECT code,name,photo,gallery,price FROM birds WHERE id=1"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(code, "Ave-0001")
        self.assertEqual(name, "Ninfa")
        self.assertEqual(price, 120000)
        self.assertTrue(photo.startswith("/uploads/"))
        self.assertEqual(len(json.loads(gallery)), 1)

        inventory = self.client.get("/aves")
        self.assertEqual(inventory.status_code, 200)
        inventory_html = inventory.get_data(as_text=True)
        self.assertIn('name="photo_file" type="file"', inventory_html)
        self.assertIn("$ 120.000 COP", inventory_html)
        self.assertNotIn("Disponibilidad", inventory_html)
        self.assertNotIn("Cuidados", inventory_html)
        self.assertNotIn("Nombre del ave", inventory_html)
        served_photo = self.client.get(photo)
        self.assertEqual(served_photo.status_code, 200)
        self.assertEqual(served_photo.data, main_image)
        served_photo.close()

    def test_edit_without_new_photo_keeps_image_code_and_availability(self):
        self.client.post(
            "/aves",
            data={
                "csrf_token": "test-csrf",
                "species": "Ninfa",
                "price": "95000",
                "photo_file": (io.BytesIO(b"\xff\xd8\xffexisting"), "sol.jpg"),
            },
            content_type="multipart/form-data",
        )
        connection = sqlite3.connect(self.db_path)
        try:
            code, original_photo = connection.execute(
                "SELECT code,photo FROM birds WHERE id=1"
            ).fetchone()
        finally:
            connection.close()

        response = self.client.post(
            "/aves/1/editar",
            data={
                "csrf_token": "test-csrf",
                "species": "Ninfa perlada",
                "price": "95000",
            },
        )
        self.assertEqual(response.status_code, 302)

        connection = sqlite3.connect(self.db_path)
        try:
            updated_code, updated_photo, species, availability = connection.execute(
                "SELECT code,photo,species,availability FROM birds WHERE id=1"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(updated_code, code)
        self.assertEqual(updated_photo, original_photo)
        self.assertEqual(species, "Ninfa perlada")
        self.assertEqual(availability, "Disponible")

    def test_create_rejects_unsupported_image(self):
        response = self.client.post(
            "/aves",
            data={
                "csrf_token": "test-csrf",
                "species": "Ninfa",
                "price": "100000",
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

    def test_codes_are_sequential_and_birth_date_overrides_manual_age(self):
        for species in ("Ninfa", "Cacatúa"):
            self.client.post(
                "/aves",
                data={
                    "csrf_token": "test-csrf",
                    "species": species,
                    "price": "125000",
                    "birth_date": "2024-01-01",
                    "age": "edad antigua que no debe prevalecer",
                },
            )

        connection = sqlite3.connect(self.db_path)
        try:
            birds = connection.execute(
                "SELECT code,age,birth_date FROM birds ORDER BY id"
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual([bird[0] for bird in birds], ["Ave-0001", "Ave-0002"])
        self.assertIsNone(birds[0][1])
        self.assertEqual(birds[0][2], "2024-01-01")
        self.assertIn(
            app.calculate_bird_age("2024-01-01"),
            self.client.get("/aves").get_data(as_text=True),
        )

    def test_approximate_age_is_saved_when_birth_date_is_missing(self):
        self.client.post(
            "/aves",
            data={
                "csrf_token": "test-csrf",
                "species": "Ninfa",
                "price": "125000",
                "age": "aproximadamente 8 meses",
            },
        )
        connection = sqlite3.connect(self.db_path)
        try:
            age, birth_date = connection.execute(
                "SELECT age,birth_date FROM birds WHERE id=1"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(age, "aproximadamente 8 meses")
        self.assertIsNone(birth_date)

    def test_birth_date_and_cop_price_are_validated(self):
        response = self.client.post(
            "/aves",
            data={
                "csrf_token": "test-csrf",
                "species": "Ninfa",
                "price": "100000",
                "birth_date": date(date.today().year + 1, 1, 1).isoformat(),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(app.parse_cop_amount("120000"), 120000)
        with self.assertRaises(ValueError):
            app.parse_cop_amount("120000.50")
        with self.assertRaises(ValueError):
            app.parse_cop_amount("-1")
        connection = sqlite3.connect(self.db_path)
        try:
            bird_count = connection.execute("SELECT COUNT(*) FROM birds").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(bird_count, 0)

    def test_sales_still_use_internal_availability_and_display_cop(self):
        self.client.post(
            "/aves",
            data={
                "csrf_token": "test-csrf",
                "species": "Ninfa",
                "price": "120000",
            },
        )
        inventory = self.client.get("/aves").get_data(as_text=True)
        self.assertNotIn("Disponibilidad", inventory)

        response = self.client.post(
            "/ventas",
            data={"csrf_token": "test-csrf", "bird_id": "1"},
        )
        self.assertEqual(response.status_code, 302)
        sales_page = self.client.get("/ventas")
        self.assertEqual(sales_page.status_code, 200)
        self.assertIn("Ninfa", sales_page.get_data(as_text=True))
        self.assertIn("$ 120.000 COP", sales_page.get_data(as_text=True))

        connection = sqlite3.connect(self.db_path)
        try:
            availability, amount = connection.execute(
                "SELECT availability,(SELECT amount FROM sales WHERE bird_id=birds.id) "
                "FROM birds WHERE id=1"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(availability, "Vendida")
        self.assertEqual(amount, 120000)


class BirdAgeTests(unittest.TestCase):
    def test_calculates_years_and_remaining_months(self):
        self.assertEqual(
            app.calculate_bird_age("2024-12-01", today=date(2026, 1, 1)),
            "1 año y 1 mes",
        )

    def test_formats_colombian_pesos_without_decimal_places(self):
        self.assertEqual(app.format_cop(120000), "$ 120.000 COP")
        self.assertEqual(app.format_cop(120000.50), "$ 120.001 COP")


if __name__ == "__main__":
    unittest.main()
