import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as aviario
from werkzeug.security import check_password_hash, generate_password_hash


class AccountRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "aviario.sqlite3"
        self.db_path_patch = patch.object(aviario, "DB_PATH", self.db_path)
        self.db_path_patch.start()
        aviario.app.config.update(TESTING=True, SECRET_KEY="test-recovery-secret")
        aviario.init_db()
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "INSERT INTO users(first_name,last_name,username,email,password_hash,role,active) "
            "VALUES(?,?,?,?,?,'usuario',1)",
            (
                "Cuenta",
                "Prueba",
                "cuenta-prueba",
                "cuenta@example.com",
                generate_password_hash("OldPassword123"),
            ),
        )
        conn.commit()
        conn.close()
        self.client = aviario.app.test_client()
        with self.client.session_transaction() as session:
            session["csrf_token"] = "test-csrf"

    def tearDown(self):
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def test_account_owner_can_request_and_complete_email_verification(self):
        with self.client.session_transaction() as session:
            session["user_id"] = 1
        with patch.dict(
            os.environ,
            {"AVIARIO_SMTP_USER": "mailer@example.com", "AVIARIO_SMTP_PASSWORD": "private-test-value"},
        ), patch.object(aviario, "send_verification_email") as send_email:
            response = self.client.post(
                "/mi-cuenta",
                data={"csrf_token": "test-csrf"},
            )
        self.assertEqual(response.status_code, 302)
        code = send_email.call_args.args[1]

        response = self.client.post(
            "/verificar-correo",
            data={
                "csrf_token": "test-csrf",
                "email": "cuenta@example.com",
                "code": code,
            },
        )
        self.assertEqual(response.status_code, 302)
        conn = sqlite3.connect(self.db_path)
        verified = conn.execute("SELECT email_verified FROM users WHERE id=1").fetchone()[0]
        conn.close()
        self.assertEqual(verified, 1)

    def test_reset_code_changes_password_and_verifies_email(self):
        with patch.dict(
            os.environ,
            {"AVIARIO_SMTP_USER": "mailer@example.com", "AVIARIO_SMTP_PASSWORD": "private-test-value"},
        ), patch.object(aviario, "send_password_reset_email") as send_email:
            response = self.client.post(
                "/recuperar",
                data={
                    "csrf_token": "test-csrf",
                    "action": "request",
                    "email": "cuenta@example.com",
                },
            )
            self.assertEqual(response.status_code, 302)
            code = send_email.call_args.args[1]

        response = self.client.post(
            "/recuperar",
            data={
                "csrf_token": "test-csrf",
                "action": "reset",
                "email": "cuenta@example.com",
                "code": code,
                "password": "NewPassword456",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/login")
        conn = sqlite3.connect(self.db_path)
        password_hash, verified = conn.execute(
            "SELECT password_hash,email_verified FROM users WHERE id=1"
        ).fetchone()
        conn.close()
        self.assertTrue(check_password_hash(password_hash, "NewPassword456"))
        self.assertEqual(verified, 1)

        response = self.client.post(
            "/login",
            data={
                "csrf_token": "test-csrf",
                "email": "cuenta@example.com",
                "password": "NewPassword456",
            },
        )
        self.assertEqual(response.status_code, 302)


if __name__ == "__main__":
    unittest.main()
