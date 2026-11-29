import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import app as aviario
from werkzeug.security import generate_password_hash


class PublicPurchaseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path_patch = patch.object(
            aviario, "DB_PATH", Path(self.temp_dir.name) / "aviario.sqlite3"
        )
        self.engine_patch = patch.object(aviario, "DB_ENGINE", "sqlite")
        self.db_path_patch.start()
        self.engine_patch.start()
        aviario.app.config.update(TESTING=True, SECRET_KEY="test-secret")
        aviario.init_db()
        self.client = aviario.app.test_client()
        self.client.get("/registro")
        with self.client.session_transaction() as session:
            session["csrf_token"] = "test-csrf"

    def tearDown(self):
        self.engine_patch.stop()
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def connect(self):
        return sqlite3.connect(aviario.DB_PATH)

    def create_user(self, email, role="usuario"):
        conn = self.connect()
        cursor = conn.execute(
            "INSERT INTO users(first_name,last_name,username,email,password_hash,role) "
            "VALUES('Test','User',?,?,?,?)",
            (
                f"user-{email.split('@')[0]}",
                email,
                generate_password_hash("Password1234"),
                role,
            ),
        )
        user_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return user_id

    def create_bird(self, species, price):
        conn = self.connect()
        cursor = conn.execute(
            "INSERT INTO birds(code,name,species,price) VALUES(?,?,?,?)",
            (f"Bird-{species}", species, species, price),
        )
        bird_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return bird_id

    def sign_in_as(self, user_id):
        with self.client.session_transaction() as session:
            session["user_id"] = user_id
            session["csrf_token"] = "test-csrf"

    def test_registration_verifies_email_and_creates_unprivileged_account(self):
        with patch.object(aviario, "smtp_settings", return_value=("smtp.test", 587, "x", "y", "x")), \
                patch.object(aviario, "send_verification_email") as send_email:
            response = self.client.post(
                "/registro",
                data={
                    "csrf_token": "test-csrf",
                    "email": "buyer@gmail.com",
                    "password": "Password1234",
                },
            )
        self.assertEqual(response.status_code, 302)
        code = send_email.call_args.args[1]
        conn = self.connect()
        user = conn.execute(
            "SELECT id,role,active FROM users WHERE email='buyer@gmail.com'"
        ).fetchone()
        permissions = conn.execute(
            "SELECT COUNT(*) FROM user_permissions WHERE user_id=?", (user[0],)
        ).fetchone()[0]
        verification = conn.execute(
            "SELECT code_hash FROM email_verifications WHERE user_id=?", (user[0],)
        ).fetchone()
        conn.close()
        self.assertEqual((user[1], user[2], permissions), ("usuario", 0, 0))
        self.assertEqual(
            verification[0], aviario.verification_code_hash(user[0], code)
        )

        response = self.client.post(
            "/verificar-correo",
            data={
                "csrf_token": "test-csrf",
                "email": "buyer@gmail.com",
                "code": code,
            },
        )
        self.assertEqual(response.status_code, 302)
        conn = self.connect()
        active = conn.execute(
            "SELECT active FROM users WHERE email='buyer@gmail.com'"
        ).fetchone()[0]
        conn.close()
        self.assertEqual(active, 1)

    def test_registration_rejects_non_gmail_hotmail_or_outlook_domains(self):
        response = self.client.post(
            "/registro",
            data={
                "csrf_token": "test-csrf",
                "email": "buyer@example.com",
                "password": "Password1234",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Gmail, Hotmail u Outlook", response.get_data(as_text=True))
        conn = self.connect()
        count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        conn.close()
        self.assertEqual(count, 0)

    def test_expired_code_can_be_resent_without_losing_pending_account(self):
        with patch.object(aviario, "smtp_settings", return_value=("smtp.test", 587, "x", "y", "x")), \
                patch.object(aviario, "send_verification_email") as send_email:
            self.client.post(
                "/registro",
                data={
                    "csrf_token": "test-csrf",
                    "email": "buyer@hotmail.com",
                    "password": "Password1234",
                },
            )
            conn = self.connect()
            user_id = conn.execute(
                "SELECT id FROM users WHERE email='buyer@hotmail.com'"
            ).fetchone()[0]
            conn.execute(
                "UPDATE email_verifications SET expires_at=?,last_sent_at=? WHERE user_id=?",
                (int(time.time()) - 1, int(time.time()) - 61, user_id),
            )
            conn.commit()
            conn.close()
            expired_code = send_email.call_args.args[1]
            response = self.client.post(
                "/verificar-correo",
                data={
                    "csrf_token": "test-csrf",
                    "email": "buyer@hotmail.com",
                    "code": expired_code,
                },
            )
            self.assertEqual(response.status_code, 200)
            response = self.client.post(
                "/reenviar-codigo",
                data={
                    "csrf_token": "test-csrf",
                    "email": "buyer@hotmail.com",
                },
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(send_email.call_count, 2)
        conn = self.connect()
        verification = conn.execute(
            "SELECT expires_at FROM email_verifications WHERE user_id=?", (user_id,)
        ).fetchone()
        conn.close()
        self.assertGreater(verification[0], int(time.time()))

    def test_resend_reports_missing_smtp_configuration_without_server_error(self):
        with patch.object(aviario, "smtp_settings", return_value=("smtp.test", 587, "x", "y", "x")), \
                patch.object(aviario, "send_verification_email"):
            self.client.post(
                "/registro",
                data={
                    "csrf_token": "test-csrf",
                    "email": "buyer@hotmail.com",
                    "password": "Password1234",
                },
            )
        conn = self.connect()
        conn.execute(
            "UPDATE email_verifications SET last_sent_at=?",
            (int(time.time()) - aviario.EMAIL_CODE_RESEND_DELAY - 1,),
        )
        conn.commit()
        conn.close()
        with patch.object(
            aviario, "smtp_settings", side_effect=RuntimeError("SMTP no configurado.")
        ):
            response = self.client.post(
                "/reenviar-codigo",
                data={"csrf_token": "test-csrf", "email": "buyer@hotmail.com"},
            )
        self.assertEqual(response.status_code, 302)

    def test_buyer_can_submit_multi_bird_order_and_cannot_manage_orders(self):
        user_id = self.create_user("buyer@outlook.com")
        bird_ids = [self.create_bird("Ninfa", 150000), self.create_bird("Periquito", 80000)]
        self.sign_in_as(user_id)
        with self.client.session_transaction() as session:
            session["cart_bird_ids"] = bird_ids
        response = self.client.post(
            "/checkout",
            data={
                "csrf_token": "test-csrf",
                "full_name": "Comprador de Prueba",
                "phone": "3001234567",
                "delivery_method": "recogida",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/mis-compras")
        conn = self.connect()
        order = conn.execute(
            "SELECT user_id,total,status FROM purchase_orders"
        ).fetchone()
        item_count = conn.execute(
            "SELECT COUNT(*) FROM purchase_order_items"
        ).fetchone()[0]
        bird_states = conn.execute(
            "SELECT availability FROM birds ORDER BY id"
        ).fetchall()
        conn.close()
        self.assertEqual(order, (user_id, 230000, "Pendiente de confirmación"))
        self.assertEqual(item_count, 2)
        self.assertEqual(bird_states, [("Disponible",), ("Disponible",)])
        self.assertEqual(self.client.get("/admin/compras").status_code, 403)

    def test_store_pages_render_for_guest_buyer_and_superadmin(self):
        buyer_id = self.create_user("buyer@gmail.com")
        admin_id = self.create_user("admin@example.com", role="superadmin")
        bird_id = self.create_bird("Ninfa", 150000)

        self.assertEqual(self.client.get("/catalogo").status_code, 200)
        self.client.post(
            f"/carrito/agregar/{bird_id}", data={"csrf_token": "test-csrf"}
        )
        self.assertEqual(self.client.get("/carrito").status_code, 200)
        self.sign_in_as(buyer_id)
        self.assertEqual(self.client.get("/checkout").status_code, 200)
        self.assertEqual(self.client.get("/mis-compras").status_code, 200)
        self.sign_in_as(admin_id)
        self.assertEqual(self.client.get("/admin/compras").status_code, 200)

    def test_confirming_and_marking_order_paid_reserves_birds_and_records_sales(self):
        admin_id = self.create_user("admin@example.com", role="superadmin")
        buyer_id = self.create_user("buyer@gmail.com")
        bird_ids = [self.create_bird("Ninfa", 150000), self.create_bird("Periquito", 80000)]
        self.sign_in_as(buyer_id)
        with self.client.session_transaction() as session:
            session["cart_bird_ids"] = bird_ids
        self.client.post(
            "/checkout",
            data={
                "csrf_token": "test-csrf",
                "full_name": "Comprador de Prueba",
                "phone": "3001234567",
                "delivery_method": "recogida",
            },
        )
        conn = self.connect()
        order_id = conn.execute("SELECT id FROM purchase_orders").fetchone()[0]
        conn.close()
        self.sign_in_as(admin_id)
        with patch.object(aviario, "send_order_payment_email"):
            response = self.client.post(
                "/admin/compras",
                data={
                    "csrf_token": "test-csrf",
                    "order_id": str(order_id),
                    "action": "confirm",
                    "payment_instructions": "Transfiere a Nequi y referencia el pedido.",
                },
            )
        self.assertEqual(response.status_code, 302)
        conn = self.connect()
        states = conn.execute(
            "SELECT availability FROM birds ORDER BY id"
        ).fetchall()
        status = conn.execute(
            "SELECT status FROM purchase_orders WHERE id=?", (order_id,)
        ).fetchone()[0]
        conn.close()
        self.assertEqual(states, [("Reservada",), ("Reservada",)])
        self.assertEqual(status, "Pendiente de pago")

        response = self.client.post(
            "/admin/compras",
            data={
                "csrf_token": "test-csrf",
                "order_id": str(order_id),
                "action": "paid",
            },
        )
        self.assertEqual(response.status_code, 302)
        conn = self.connect()
        states = conn.execute(
            "SELECT availability FROM birds ORDER BY id"
        ).fetchall()
        status = conn.execute(
            "SELECT status FROM purchase_orders WHERE id=?", (order_id,)
        ).fetchone()[0]
        sales_count = conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0]
        conn.close()
        self.assertEqual(states, [("Vendida",), ("Vendida",)])
        self.assertEqual((status, sales_count), ("Pagada", 2))

    def test_cancelling_confirmed_order_releases_reserved_bird(self):
        admin_id = self.create_user("admin@example.com", role="superadmin")
        buyer_id = self.create_user("buyer@gmail.com")
        bird_id = self.create_bird("Ninfa", 150000)
        conn = self.connect()
        cursor = conn.execute(
            "INSERT INTO purchase_orders(user_id,full_name,email,phone,delivery_method,total,status) "
            "VALUES(?,?,?,?,?,?,'Pendiente de pago')",
            (buyer_id, "Comprador", "buyer@gmail.com", "3001234567", "recogida", 150000),
        )
        order_id = cursor.lastrowid
        conn.execute(
            "INSERT INTO purchase_order_items(order_id,bird_id,bird_code,species,unit_price) "
            "VALUES(?,?,?,?,?)",
            (order_id, bird_id, "Ave-0001", "Ninfa", 150000),
        )
        conn.execute("UPDATE birds SET availability='Reservada' WHERE id=?", (bird_id,))
        conn.commit()
        conn.close()
        self.sign_in_as(admin_id)

        response = self.client.post(
            "/admin/compras",
            data={
                "csrf_token": "test-csrf",
                "order_id": str(order_id),
                "action": "cancel",
            },
        )
        self.assertEqual(response.status_code, 302)
        conn = self.connect()
        state = conn.execute(
            "SELECT availability FROM birds WHERE id=?", (bird_id,)
        ).fetchone()[0]
        status = conn.execute(
            "SELECT status FROM purchase_orders WHERE id=?", (order_id,)
        ).fetchone()[0]
        conn.close()
        self.assertEqual((state, status), ("Disponible", "Cancelada"))


if __name__ == "__main__":
    unittest.main()
