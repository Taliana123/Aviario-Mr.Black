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

    def test_only_three_superadmins_can_be_active_or_promoted(self):
        for index in (2, 3):
            response = self.client.post(
                "/usuarios",
                data={
                    "csrf_token": "test-csrf",
                    "first_name": "Admin",
                    "last_name": str(index),
                    "username": f"admin{index}",
                    "email": f"admin{index}@example.com",
                    "password": "Password1234",
                    "role": "superadmin",
                },
            )
            self.assertEqual(response.status_code, 302)

        rejected = self.client.post(
            "/usuarios",
            data={
                "csrf_token": "test-csrf",
                "first_name": "Admin",
                "last_name": "Four",
                "username": "admin4",
                "email": "admin4@example.com",
                "password": "Password1234",
                "role": "superadmin",
            },
        )
        self.assertEqual(rejected.status_code, 302)

        conn = sqlite3.connect(self.db_path)
        count = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role='superadmin' AND active=1"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO users(first_name,last_name,username,email,password_hash,role) "
            "VALUES('Pending','Admin','pending-admin','pending@example.com','hash','usuario')"
        )
        pending_id = conn.execute("SELECT id FROM users WHERE username='pending-admin'").fetchone()[0]
        conn.execute(
            "INSERT INTO users(first_name,last_name,username,email,password_hash,role,active) "
            "VALUES('Inactive','Admin','inactive-admin','inactive@example.com','hash','superadmin',0)"
        )
        inactive_id = conn.execute("SELECT id FROM users WHERE username='inactive-admin'").fetchone()[0]
        conn.commit()
        conn.close()
        self.assertEqual(count, 3)

        promoted = self.client.post(
            f"/usuarios/{pending_id}/editar",
            data={
                "csrf_token": "test-csrf",
                "first_name": "Pending",
                "last_name": "Admin",
                "username": "pending-admin",
                "email": "pending@example.com",
                "role": "superadmin",
            },
        )
        self.assertEqual(promoted.status_code, 302)

        reactivated = self.client.post(
            f"/usuarios/{inactive_id}/estado",
            data={"csrf_token": "test-csrf"},
        )
        self.assertEqual(reactivated.status_code, 302)
        conn = sqlite3.connect(self.db_path)
        self.assertEqual(
            conn.execute(
                "SELECT role,active FROM users WHERE id=?", (pending_id,)
            ).fetchone(),
            ("usuario", 1),
        )
        self.assertEqual(
            conn.execute("SELECT active FROM users WHERE id=?", (inactive_id,)).fetchone()[0],
            0,
        )
        conn.close()

    def test_colombian_timestamp_includes_local_time_and_period(self):
        self.assertEqual(
            aviario.format_colombian_datetime("2026-04-15T03:30:00Z"),
            "14/04/2026 · 10:30 p. m. · Noche",
        )
        self.assertEqual(
            aviario.format_colombian_datetime("2026-04-15T13:00:00Z"),
            "15/04/2026 · 8:00 a. m. · Mañana",
        )

    def test_existing_active_accounts_are_not_marked_email_verified_by_migration(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.sqlite3"
        conn = sqlite3.connect(legacy_path)
        conn.execute(
            "CREATE TABLE users("
            "id INTEGER PRIMARY KEY, first_name TEXT NOT NULL, last_name TEXT NOT NULL, "
            "username TEXT NOT NULL UNIQUE, email TEXT NOT NULL UNIQUE, phone TEXT, "
            "password_hash TEXT NOT NULL, role TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, "
            "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, last_login TEXT)"
        )
        conn.execute(
            "INSERT INTO users(first_name,last_name,username,email,password_hash,role,active) "
            "VALUES('Legacy','Account','legacy','legacy@example.com','hash','superadmin',1)"
        )
        conn.commit()
        conn.close()

        with patch.object(aviario, "DB_PATH", legacy_path):
            aviario.init_db()

        conn = sqlite3.connect(legacy_path)
        account = conn.execute(
            "SELECT active,email_verified FROM users WHERE username='legacy'"
        ).fetchone()
        conn.close()
        self.assertEqual(account, (1, 0))

    def test_dashboard_accounts_and_activity_pages_render_colombian_time(self):
        dashboard = self.client.get("/")
        users = self.client.get("/usuarios")
        reports = self.client.get("/reportes")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn("Hora Colombia:", dashboard.get_data(as_text=True))
        self.assertEqual(users.status_code, 200)
        self.assertIn("Administradores activos: 1/3", users.get_data(as_text=True))
        self.assertIn("Superadministrador", users.get_data(as_text=True))
        self.assertEqual(reports.status_code, 200)


if __name__ == "__main__":
    unittest.main()
