import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as aviario
from werkzeug.security import generate_password_hash


class AuthValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "aviario.sqlite3"
        self.db_path_patch = patch.object(aviario, "DB_PATH", self.db_path)
        self.db_path_patch.start()
        aviario.app.config.update(TESTING=True, SECRET_KEY="test-secret")
        aviario.init_db()
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "INSERT INTO users(first_name,last_name,username,email,password_hash,role) "
            "VALUES(?,?,?,?,?,'superadmin')",
            (
                "Admin",
                "Test",
                "admin",
                "admin@example.com",
                generate_password_hash("ContrasenaLarga"),
            ),
        )
        conn.commit()
        conn.close()
        self.client = aviario.app.test_client()
        self.admin_id = 1
        with self.client.session_transaction() as session:
            session["user_id"] = self.admin_id
            session["csrf_token"] = "test-csrf"

    def tearDown(self):
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def test_password_accepts_10_to_20_letters_and_digits(self):
        self.assertTrue(aviario.valid_password("ABCDEFGHIJ"))
        self.assertTrue(aviario.valid_password("Password1234"))
        self.assertTrue(aviario.valid_password("ÁrbolesLargos"))
        self.assertFalse(aviario.valid_password("ABCDEFGHI"))
        self.assertTrue(aviario.valid_password("ABCDEFGHIJKLMNOP1234"))
        self.assertFalse(aviario.valid_password("ABCDEFGHIJKLMNOP12345"))
        self.assertFalse(aviario.valid_password("Abcdef-ghij"))
        self.assertFalse(aviario.valid_password("Abcdefghij!"))

    def test_login_accepts_registered_email_and_rejects_wrong_password(self):
        valid = self.client.post(
            "/login",
            data={
                "csrf_token": "test-csrf",
                "email": "ADMIN@example.com",
                "password": "ContrasenaLarga",
            },
        )
        self.assertEqual(valid.status_code, 302)
        self.assertEqual(valid.location, "/")

        with self.client.session_transaction() as session:
            session.clear()
            session["csrf_token"] = "test-csrf"
        invalid = self.client.post(
            "/login",
            data={
                "csrf_token": "test-csrf",
                "email": "admin@example.com",
                "password": "Otra-Clave!2026",
            },
        )
        self.assertEqual(invalid.status_code, 200)
        self.assertIn("Correo o contraseña incorrectos.", invalid.get_data(as_text=True))

    def test_login_accepts_legacy_passwords_with_symbols(self):
        legacy_password = "Clave-Segura!2026"
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "UPDATE users SET password_hash=? WHERE id=?",
            (generate_password_hash(legacy_password), self.admin_id),
        )
        conn.commit()
        conn.close()
        with self.client.session_transaction() as session:
            session.clear()
            session["csrf_token"] = "test-csrf"

        response = self.client.post(
            "/login",
            data={
                "csrf_token": "test-csrf",
                "email": "admin@example.com",
                "password": legacy_password,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/")

    def test_login_rejects_malformed_email(self):
        response = self.client.post(
            "/login",
            data={
                "csrf_token": "test-csrf",
                "email": "not-an-email",
                "password": "Password1234",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("correo electrónico válido", response.get_data(as_text=True))

    def test_user_creation_rejects_invalid_email(self):
        response = self.client.post(
            "/usuarios",
            data={
                "csrf_token": "test-csrf",
                "first_name": "Nuevo",
                "last_name": "Usuario",
                "username": "nuevo",
                "email": "not-an-email",
                "password": "Password1234",
                "role": "usuario",
            },
        )
        self.assertEqual(response.status_code, 302)
        conn = sqlite3.connect(self.db_path)
        count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        conn.close()
        self.assertEqual(count, 1)

    def test_user_creation_rejects_invalid_password(self):
        response = self.client.post(
            "/usuarios",
            data={
                "csrf_token": "test-csrf",
                "first_name": "Nuevo",
                "last_name": "Usuario",
                "username": "nuevo",
                "email": "new@example.com",
                "password": "Abcdef-ghij",
                "role": "usuario",
            },
        )
        self.assertEqual(response.status_code, 302)
        conn = sqlite3.connect(self.db_path)
        count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        conn.close()
        self.assertEqual(count, 1)

    def test_user_creation_accepts_valid_email_and_password(self):
        response = self.client.post(
            "/usuarios",
            data={
                "csrf_token": "test-csrf",
                "first_name": "Nuevo",
                "last_name": "Usuario",
                "username": "nuevo",
                "email": "persona+aviario@example.org",
                "password": "Password1234",
                "role": "usuario",
            },
        )
        self.assertEqual(response.status_code, 302)
        conn = sqlite3.connect(self.db_path)
        user = conn.execute(
            "SELECT email, password_hash FROM users WHERE username='nuevo'"
        ).fetchone()
        conn.close()
        self.assertEqual(user[0], "persona+aviario@example.org")
        self.assertTrue(aviario.check_password_hash(user[1], "Password1234"))


if __name__ == "__main__":
    unittest.main()
