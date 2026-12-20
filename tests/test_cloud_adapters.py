import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app


class FakePostgreSQLCursor:
    def __init__(self):
        self.rowcount = 1
        self.description = None
        self.query = None
        self.parameters = None
        self.closed = False

    def execute(self, query, parameters):
        self.query = query
        self.parameters = parameters
        self.description = ("id",) if "RETURNING id" in query else None

    def fetchone(self):
        return {"id": 42}

    def fetchall(self):
        return [{"id": 42, "permission": "birds_view"}]

    def close(self):
        self.closed = True


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


class PostgreSQLAdapterTests(unittest.TestCase):
    def test_insert_returns_generated_id_and_converts_placeholders(self):
        cursor = FakePostgreSQLCursor()
        adapter = app.PostgreSQLCursor(cursor).execute(
            "INSERT INTO users(email) VALUES(?)",
            ("bird@example.com",),
        )

        self.assertEqual(cursor.query, "INSERT INTO users(email) VALUES(%s) RETURNING id")
        self.assertEqual(cursor.parameters, ("bird@example.com",))
        self.assertEqual(adapter.lastrowid, 42)
        self.assertTrue(cursor.closed)

    def test_ignore_insert_uses_postgres_conflict_syntax(self):
        cursor = FakePostgreSQLCursor()
        adapter = app.PostgreSQLCursor(cursor).execute(
            "INSERT OR IGNORE INTO user_permissions(user_id, permission) VALUES(?, ?)",
            (7, "birds_view"),
        )

        self.assertEqual(
            cursor.query,
            "INSERT INTO user_permissions(user_id, permission) VALUES(%s, %s) ON CONFLICT DO NOTHING",
        )
        self.assertIsNone(adapter.lastrowid)
        self.assertTrue(cursor.closed)

    def test_postgres_schema_includes_all_application_tables(self):
        statements = app.postgres_schema_statements()
        self.assertEqual(
            sum(statement.upper().startswith("CREATE TABLE") for statement in statements),
            12,
        )
        self.assertTrue(all(statement.startswith("CREATE ") for statement in statements))


class SupabaseStorageTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {
            "AVIARIO_SUPABASE_URL": "https://project.supabase.co",
            "AVIARIO_SUPABASE_STORAGE_KEY": "server-only-test-key",
            "AVIARIO_SUPABASE_BUCKET": "aviario-images",
        })
        self.environment.start()

    def tearDown(self):
        self.environment.stop()

    def test_upload_saves_image_remotely_without_writing_local_files(self):
        image_data = b"\x89PNG\r\n\x1a\nbird-image"
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "UPLOAD_FOLDER", Path(directory)):
                with patch.object(app.urlrequest, "urlopen", return_value=FakeResponse(b"{}")) as urlopen:
                    with app.app.test_request_context():
                        image_url = app._save_validated_image((".png", image_data))

            request = urlopen.call_args.args[0]
            headers = {key.lower(): value for key, value in request.header_items()}
            self.assertTrue(image_url.startswith("/uploads/"))
            self.assertEqual(request.get_method(), "POST")
            self.assertIn("/storage/v1/object/aviario-images/", request.full_url)
            self.assertEqual(request.data, image_data)
            self.assertEqual(headers["content-type"], "image/png")
            self.assertEqual(headers["authorization"], "Bearer server-only-test-key")
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_download_proxy_serves_remote_image(self):
        image_data = b"\xff\xd8\xffbird-image"
        with patch.object(app.urlrequest, "urlopen", return_value=FakeResponse(image_data)):
            response = app.app.test_client().get("/uploads/" + "a" * 32 + ".jpg")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, image_data)
        self.assertEqual(response.mimetype, "image/jpeg")

    def test_storage_requires_both_project_url_and_server_key(self):
        with patch.dict(os.environ, {"AVIARIO_SUPABASE_STORAGE_KEY": ""}):
            with self.assertRaises(app.ImageStorageError):
                app.supabase_storage_config()


class BrevoEmailTests(unittest.TestCase):
    def test_transactional_email_uses_server_key_and_escaped_html(self):
        with patch.dict(os.environ, {
            "AVIARIO_BREVO_API_KEY": "test-key",
            "AVIARIO_EMAIL_FROM": "verified@example.com",
        }):
            with patch.object(app.urlrequest, "urlopen", return_value=FakeResponse(b"{}")) as urlopen:
                app.send_brevo_email("bird@example.com", "A <safe> subject", "<script>unsafe</script>")

        request = urlopen.call_args.args[0]
        headers = {key.lower(): value for key, value in request.header_items()}
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, "https://api.brevo.com/v3/smtp/email")
        self.assertEqual(headers["api-key"], "test-key")
        self.assertEqual(payload["to"], [{"email": "bird@example.com"}])
        self.assertIn("&lt;script&gt;", payload["htmlContent"])
        self.assertEqual(payload["textContent"], "<script>unsafe</script>")

    def test_brevo_requires_a_sender_and_api_key(self):
        with patch.dict(os.environ, {
            "AVIARIO_BREVO_API_KEY": "",
            "AVIARIO_EMAIL_FROM": "",
        }):
            with self.assertRaisesRegex(RuntimeError, "clave de Brevo"):
                app.send_brevo_email("bird@example.com", "Test", "Test")


if __name__ == "__main__":
    unittest.main()
