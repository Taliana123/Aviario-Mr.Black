import hashlib
import html
import hmac
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import stat
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.message import EmailMessage
from functools import wraps
from pathlib import Path
from urllib import error as urlerror, parse as urlparse, request as urlrequest
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv
from flask import Flask, Response, abort, flash, g, redirect, render_template, request, send_from_directory, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.exceptions import RequestEntityTooLarge

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")
DB_PATH = Path(os.environ.get("AVIARIO_DB", BASE / "data" / "aviario.sqlite3"))
DB_ENGINE = os.environ.get("AVIARIO_DB_ENGINE", "sqlite").strip().lower()
MYSQL_SCHEMA_PATH = BASE / "database" / "mysql_schema.sql"
POSTGRES_SCHEMA_PATH = BASE / "database" / "postgres_schema.sql"
UPLOAD_FOLDER = DB_PATH.parent / "uploads"
MAX_IMAGE_SIZE = 8 * 1024 * 1024
MAX_GALLERY_UPLOADS = 6
MAX_REQUEST_SIZE = 16 * 1024 * 1024
EMAIL_CODE_TTL = 15 * 60
EMAIL_CODE_RESEND_DELAY = 60
EMAIL_CODE_MAX_ATTEMPTS = 5
PASSWORD_RESET_TTL = 15 * 60
PASSWORD_RESET_MAX_ATTEMPTS = 5
MAX_SUPERADMINS = 3
MAX_CART_ITEMS = 12
try:
    COLOMBIA_TIMEZONE = ZoneInfo("America/Bogota")
except ZoneInfoNotFoundError:
    COLOMBIA_TIMEZONE = timezone(timedelta(hours=-5), "COT")


def colombia_period(value):
    hour = value.hour
    if 5 <= hour < 12:
        return "Mañana"
    if 12 <= hour < 19:
        return "Tarde"
    return "Noche"


def format_colombian_datetime(value):
    if not value:
        return "—"
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return str(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    local = parsed.astimezone(COLOMBIA_TIMEZONE)
    hour = local.hour % 12 or 12
    period = "a. m." if local.hour < 12 else "p. m."
    return f"{local:%d/%m/%Y} · {hour}:{local.minute:02d} {period} · {colombia_period(local)}"

def load_secret_key():
    configured=os.environ.get("AVIARIO_SECRET")
    if configured:
        return configured
    key_path=DB_PATH.parent / ".secret_key"
    key_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return key_path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        key=secrets.token_urlsafe(64)
        try:
            with key_path.open("x", encoding="ascii") as secret_file:
                secret_file.write(key)
            key_path.chmod(stat.S_IRUSR | stat.S_IWUSR)
            return key
        except FileExistsError:
            return key_path.read_text(encoding="ascii").strip()

app = Flask(__name__)
app.config.update(SECRET_KEY=load_secret_key(), SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=os.environ.get("AVIARIO_HTTPS", "0") == "1",
                  MAX_CONTENT_LENGTH=MAX_REQUEST_SIZE)

IMAGE_SIGNATURES = {
    ".jpg": lambda data: data.startswith(b"\xff\xd8\xff"),
    ".jpeg": lambda data: data.startswith(b"\xff\xd8\xff"),
    ".png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n"),
    ".webp": lambda data: len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP",
}

def _validate_image_upload(upload):
    extension = Path(upload.filename).suffix.lower()
    signature_check = IMAGE_SIGNATURES.get(extension)
    if not signature_check:
        raise ValueError("Formato no compatible. Usa imágenes JPG, PNG o WebP.")
    data = upload.stream.read(MAX_IMAGE_SIZE + 1)
    if not data:
        raise ValueError("El archivo de imagen está vacío.")
    if len(data) > MAX_IMAGE_SIZE:
        raise ValueError("Cada imagen debe pesar 8 MB o menos.")
    if not signature_check(data):
        raise ValueError("El contenido del archivo no coincide con una imagen JPG, PNG o WebP.")
    return extension, data

def _image_uploads(field_name, max_files):
    uploads = [upload for upload in request.files.getlist(field_name) if upload and upload.filename]
    if len(uploads) > max_files:
        raise ValueError(f"Puedes cargar un máximo de {max_files} imágenes en este campo.")
    return [_validate_image_upload(upload) for upload in uploads]

def _save_validated_image(validated_image):
    extension, data = validated_image
    filename = f"{secrets.token_hex(16)}{extension}"
    storage = supabase_storage_config()
    if storage:
        _supabase_storage_request(storage, "POST", filename, data, extension)
        return url_for("uploaded_image", filename=filename)

    UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)
    target = UPLOAD_FOLDER / filename
    temporary = UPLOAD_FOLDER / f".{filename}.tmp"
    with temporary.open("xb") as image_file:
        image_file.write(data)
    os.replace(temporary, target)
    return url_for("uploaded_image", filename=filename)

class ImageStorageError(RuntimeError):
    def __init__(self, message, status_code=503):
        super().__init__(message)
        self.status_code = status_code

def supabase_storage_config():
    project_url = os.environ.get("AVIARIO_SUPABASE_URL", "").strip().rstrip("/")
    storage_key = os.environ.get("AVIARIO_SUPABASE_STORAGE_KEY", "").strip()
    if not project_url and not storage_key:
        return None
    parsed_url = urlparse.urlsplit(project_url)
    if not storage_key or parsed_url.scheme != "https" or not parsed_url.netloc:
        raise ImageStorageError("El almacenamiento remoto de imágenes no está configurado correctamente.")
    bucket = os.environ.get("AVIARIO_SUPABASE_BUCKET", "aviario-images").strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", bucket):
        raise ImageStorageError("El nombre del contenedor de imágenes no es válido.")
    return project_url, storage_key, bucket

def _supabase_storage_request(storage, method, filename, data=None, extension=None):
    project_url, storage_key, bucket = storage
    object_name = urlparse.quote(filename, safe="")
    bucket_name = urlparse.quote(bucket, safe="")
    url = f"{project_url}/storage/v1/object/{bucket_name}/{object_name}"
    headers = {
        "apikey": storage_key,
        "Authorization": f"Bearer {storage_key}",
    }
    if method == "POST":
        mime_type = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
        }[extension]
        headers["Content-Type"] = mime_type
        headers["x-upsert"] = "false"
    storage_request = urlrequest.Request(url, data=data, headers=headers, method=method)
    try:
        with urlrequest.urlopen(storage_request, timeout=20) as response:
            return response.read()
    except urlerror.HTTPError as error:
        app.logger.warning("Supabase Storage respondió HTTP %s.", error.code)
        status_code = 404 if method == "GET" and error.code == 404 else 503
        raise ImageStorageError("No se pudo acceder a la imagen almacenada.", status_code) from error
    except (urlerror.URLError, TimeoutError) as error:
        app.logger.warning("Falló la conexión con Supabase Storage (%s).", type(error).__name__)
        raise ImageStorageError("No se pudo conectar al almacenamiento de imágenes.") from error

def gallery_urls(value):
    if not value:
        return []
    try:
        parsed = json.loads(value)
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, str) and item]
    except json.JSONDecodeError:
        pass
    return [item.strip() for item in value.split(",") if item.strip()]

def parse_birth_date(value):
    if not value:
        return None
    try:
        birth_date = date.fromisoformat(str(value)[:10])
    except ValueError as error:
        raise ValueError("La fecha de nacimiento no es válida.") from error
    if birth_date > date.today():
        raise ValueError("La fecha de nacimiento no puede estar en el futuro.")
    return birth_date

def calculate_bird_age(birth_date, today=None):
    parsed_birth_date = parse_birth_date(birth_date)
    if parsed_birth_date is None:
        return ""
    today = today or date.today()
    months = (today.year - parsed_birth_date.year) * 12 + today.month - parsed_birth_date.month
    if today.day < parsed_birth_date.day:
        months -= 1
    if months <= 0:
        return "Menos de 1 mes"
    years, remaining_months = divmod(months, 12)
    if years and remaining_months:
        return f"{years} {'año' if years == 1 else 'años'} y {remaining_months} {'mes' if remaining_months == 1 else 'meses'}"
    if years:
        return f"{years} {'año' if years == 1 else 'años'}"
    return f"{remaining_months} {'mes' if remaining_months == 1 else 'meses'}"

def displayed_bird_age(birth_date, estimated_age):
    if birth_date:
        try:
            return calculate_bird_age(birth_date)
        except ValueError:
            return "Fecha de nacimiento no válida"
    return (estimated_age or "").strip() or "No indicada"

def parse_cop_amount(value):
    try:
        amount = Decimal((value or "").strip())
    except (InvalidOperation, AttributeError) as error:
        raise ValueError("Ingresa el precio en pesos colombianos, sin separadores.") from error
    if not amount.is_finite() or amount < 0 or amount != amount.to_integral_value():
        raise ValueError("El precio debe ser un valor entero de pesos colombianos.")
    return int(amount)

def format_cop(value):
    amount = Decimal(str(value or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return f"$ {amount:,.0f} COP".replace(",", ".")

def next_bird_code(bird_id):
    sequence = int(bird_id)
    while db().execute("SELECT 1 FROM birds WHERE code=?", (f"Ave-{sequence:04d}",)).fetchone():
        sequence += 1
    return f"Ave-{sequence:04d}"

def bird_form_values(form):
    species = (form.get("species") or "").strip()
    if not species:
        raise ValueError("Selecciona o escribe la especie del ave.")
    birth_date = parse_birth_date(form.get("birth_date"))
    age = None if birth_date else (form.get("age") or "").strip() or None
    return {
        "species": species,
        "sex": (form.get("sex") or "").strip() or None,
        "age": age,
        "birth_date": birth_date.isoformat() if birth_date else None,
        "description": (form.get("description") or "").strip() or None,
        "characteristics": (form.get("characteristics") or "").strip() or None,
        "price": parse_cop_amount(form.get("price")),
    }

@app.template_filter("cop")
def cop_filter(value):
    return format_cop(value)

@app.template_filter("colombia_datetime")
def colombia_datetime_filter(value):
    return format_colombian_datetime(value)

@app.context_processor
def bird_template_helpers():
    now = datetime.now(timezone.utc).astimezone(COLOMBIA_TIMEZONE)
    return {
        "bird_age": displayed_bird_age,
        "today_iso": date.today().isoformat(),
        "colombia_now": now,
        "colombia_time_period": colombia_period(now),
    }

@app.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return "La carga supera 16 MB. Selecciona menos fotos o imágenes más pequeñas.", 413

@app.errorhandler(ImageStorageError)
def image_storage_error(error):
    return str(error), error.status_code

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, first_name TEXT NOT NULL, last_name TEXT NOT NULL,
 username TEXT NOT NULL UNIQUE, email TEXT NOT NULL UNIQUE, phone TEXT, password_hash TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('superadmin','usuario')), active INTEGER NOT NULL DEFAULT 1,
 email_verified INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, last_login TEXT);
CREATE TABLE IF NOT EXISTS user_permissions(user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 permission TEXT NOT NULL, PRIMARY KEY(user_id,permission));
CREATE TABLE IF NOT EXISTS birds(id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL, species TEXT NOT NULL,
 photo TEXT, gallery TEXT, sex TEXT, age TEXT, birth_date TEXT, description TEXT, characteristics TEXT, care TEXT,
 price REAL NOT NULL DEFAULT 0, availability TEXT NOT NULL DEFAULT 'Disponible', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS clients(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT, phone TEXT, notes TEXT,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY, client_id INTEGER REFERENCES clients(id) ON DELETE SET NULL,
 bird_id INTEGER REFERENCES birds(id) ON DELETE SET NULL, details TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Pendiente',
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS sales(id INTEGER PRIMARY KEY, client_id INTEGER REFERENCES clients(id) ON DELETE SET NULL,
 bird_id INTEGER REFERENCES birds(id) ON DELETE SET NULL, amount REAL NOT NULL, status TEXT NOT NULL DEFAULT 'Confirmada',
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS activity_log(id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
 action TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS email_verifications(
 user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 code_hash TEXT NOT NULL, expires_at INTEGER NOT NULL, last_sent_at INTEGER NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS password_reset_codes(
 user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 code_hash TEXT NOT NULL, expires_at INTEGER NOT NULL, last_sent_at INTEGER NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS admin_role_lock(lock_id INTEGER PRIMARY KEY CHECK(lock_id=1));
CREATE TABLE IF NOT EXISTS purchase_orders(
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
 full_name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL, delivery_method TEXT NOT NULL,
 delivery_address TEXT, status TEXT NOT NULL DEFAULT 'Pendiente de confirmación',
 payment_instructions TEXT, total REAL NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS purchase_order_items(
 order_id INTEGER NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
 bird_id INTEGER REFERENCES birds(id) ON DELETE SET NULL, bird_code TEXT NOT NULL,
 species TEXT NOT NULL, unit_price REAL NOT NULL, PRIMARY KEY(order_id,bird_code));
"""

class PostgreSQLCursor:
    ID_TABLES = {"users", "birds", "clients", "purchase_orders"}

    def __init__(self, cursor):
        self._cursor = cursor
        self._rowcount = -1
        self._lastrowid = None
        self._closed = False

    @property
    def rowcount(self):
        return self._rowcount

    @property
    def lastrowid(self):
        return self._lastrowid

    def execute(self, query, parameters=()):
        ignored_insert = query.lstrip().upper().startswith("INSERT OR IGNORE INTO")
        query = query.replace("?", "%s")
        if ignored_insert:
            query = re.sub(r"^\s*INSERT OR IGNORE INTO", "INSERT INTO", query, count=1, flags=re.IGNORECASE)
            query = query.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        else:
            match = re.match(r"\s*INSERT\s+INTO\s+([a-z_][a-z0-9_]*)", query, re.IGNORECASE)
            if match and match.group(1).lower() in self.ID_TABLES:
                query = query.rstrip().rstrip(";") + " RETURNING id"

        try:
            self._cursor.execute(query, parameters)
            self._rowcount = self._cursor.rowcount
            if query.upper().rstrip().endswith("RETURNING ID"):
                row = self._cursor.fetchone()
                self._lastrowid = row["id"] if row is not None else None
                self.close()
            elif self._cursor.description is None:
                self.close()
        except Exception:
            self.close()
            raise
        return self

    def fetchone(self):
        try:
            row = self._cursor.fetchone()
            return MySQLRow(row) if row is not None else None
        finally:
            self.close()

    def fetchall(self):
        try:
            return [MySQLRow(row) for row in self._cursor.fetchall()]
        finally:
            self.close()

    def close(self):
        if not self._closed:
            self._cursor.close()
            self._closed = True

class PostgreSQLConnection:
    def __init__(self, connection):
        self._connection = connection

    def execute(self, query, parameters=()):
        return PostgreSQLCursor(self._connection.cursor()).execute(query, parameters)

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()

PERMISSIONS = {"birds_view", "birds_edit", "clients_manage", "requests_manage", "sales_manage", "reports_view"}
EMAIL_PATTERN = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}\Z")
PASSWORD_PATTERN = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]{10,20}\Z")
CUSTOMER_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "hotmail.com", "hotmail.es", "hotmail.com.co",
    "outlook.com", "outlook.es", "outlook.com.co", "live.com", "live.com.co", "msn.com",
}

class MySQLRow(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)

class MySQLCursor:
    def __init__(self, cursor):
        self._cursor = cursor
        self._rowcount = -1
        self._lastrowid = None
        self._closed = False

    @property
    def rowcount(self):
        return self._rowcount

    @property
    def lastrowid(self):
        return self._lastrowid

    def execute(self, query, parameters=()):
        query = query.replace("INSERT OR IGNORE INTO", "INSERT IGNORE INTO")
        try:
            self._cursor.execute(query.replace("?", "%s"), parameters)
        except Exception:
            self.close()
            raise
        self._rowcount = self._cursor.rowcount
        self._lastrowid = self._cursor.lastrowid
        if self._cursor.description is None:
            self.close()
        return self

    def fetchone(self):
        try:
            row = self._cursor.fetchone()
            return MySQLRow(row) if row is not None else None
        finally:
            self.close()

    def fetchall(self):
        try:
            return [MySQLRow(row) for row in self._cursor.fetchall()]
        finally:
            self.close()

    def close(self):
        if not self._closed:
            self._cursor.close()
            self._closed = True

class MySQLConnection:
    def __init__(self, connection):
        self._connection = connection

    def execute(self, query, parameters=()):
        cursor = self._connection.cursor()
        return MySQLCursor(cursor).execute(query, parameters)

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()

def connect_database():
    if DB_ENGINE == "sqlite":
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(DB_PATH)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection
    if DB_ENGINE == "postgres":
        database_url = os.environ.get("AVIARIO_DATABASE_URL", "").strip()
        if not database_url:
            raise RuntimeError("Falta la variable AVIARIO_DATABASE_URL para PostgreSQL.")
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError("Falta psycopg. Instala las dependencias de requirements.txt.") from error
        connection = psycopg.connect(
            database_url,
            row_factory=dict_row,
            connect_timeout=10,
            prepare_threshold=None,
        )
        return PostgreSQLConnection(connection)
    if DB_ENGINE not in {"mysql", "postgres"}:
        raise RuntimeError("AVIARIO_DB_ENGINE debe ser 'sqlite', 'mysql' o 'postgres'.")

    required = ("AVIARIO_MYSQL_HOST", "AVIARIO_MYSQL_DATABASE", "AVIARIO_MYSQL_USER", "AVIARIO_MYSQL_PASSWORD")
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        raise RuntimeError("Faltan variables de conexión MySQL: " + ", ".join(missing))
    try:
        import pymysql
        from pymysql.cursors import DictCursor
    except ImportError as error:
        raise RuntimeError("Falta PyMySQL. Instala las dependencias de requirements.txt.") from error

    connection = pymysql.connect(
        host=os.environ["AVIARIO_MYSQL_HOST"],
        port=int(os.environ.get("AVIARIO_MYSQL_PORT", "3306")),
        user=os.environ["AVIARIO_MYSQL_USER"],
        password=os.environ["AVIARIO_MYSQL_PASSWORD"],
        database=os.environ["AVIARIO_MYSQL_DATABASE"],
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=False,
        connect_timeout=10,
        init_command="SET time_zone = '+00:00'",
    )
    return MySQLConnection(connection)

def begin_admin_role_change(conn):
    if DB_ENGINE == "sqlite":
        conn.execute("BEGIN IMMEDIATE")
        lock = conn.execute("SELECT lock_id FROM admin_role_lock WHERE lock_id=1").fetchone()
    elif DB_ENGINE == "mysql":
        conn.execute("START TRANSACTION")
        lock = conn.execute("SELECT lock_id FROM admin_role_lock WHERE lock_id=1 FOR UPDATE").fetchone()
    else:
        lock = conn.execute("SELECT lock_id FROM admin_role_lock WHERE lock_id=1 FOR UPDATE").fetchone()
    if not lock:
        raise RuntimeError("No se pudo bloquear el límite de administradores.")

def active_superadmin_count(conn):
    return conn.execute(
        "SELECT COUNT(*) FROM users WHERE role='superadmin' AND active=1"
    ).fetchone()[0]

def mysql_schema_statements():
    statements = []
    for statement in MYSQL_SCHEMA_PATH.read_text(encoding="utf-8").split(";"):
        statement = statement.strip()
        if statement and not statement.upper().startswith(("CREATE DATABASE", "USE ")):
            statements.append(statement)
    return statements

def postgres_schema_statements():
    return [
        statement.strip()
        for statement in POSTGRES_SCHEMA_PATH.read_text(encoding="utf-8").split(";")
        if statement.strip()
    ]

def valid_email(value):
    email = (value or "").strip()
    if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
        return False
    local = email.rsplit("@", 1)[0]
    return len(local) <= 64 and not local.startswith(".") and not local.endswith(".") and ".." not in local

def valid_customer_email(value):
    email = (value or "").strip().lower()
    return valid_email(email) and email.rsplit("@", 1)[1] in CUSTOMER_EMAIL_DOMAINS

def safe_local_next(value):
    if value and value.startswith("/") and not value.startswith("//") and "\r" not in value and "\n" not in value:
        return value
    return ""

def smtp_settings():
    username = os.environ.get("AVIARIO_SMTP_USER", "").strip()
    password = os.environ.get("AVIARIO_SMTP_PASSWORD", "")
    if not username or not password:
        raise RuntimeError("El envío de correo no está configurado. Contacta al administrador del aviario.")
    try:
        port = int(os.environ.get("AVIARIO_SMTP_PORT", "587"))
    except ValueError as error:
        raise RuntimeError("El puerto SMTP configurado no es válido.") from error
    if not 1 <= port <= 65535:
        raise RuntimeError("El puerto SMTP configurado no es válido.")
    host = os.environ.get("AVIARIO_SMTP_HOST", "smtp.gmail.com").strip()
    return host, port, username, password, os.environ.get("AVIARIO_SMTP_FROM", username).strip()

def send_brevo_email(to_address, subject, body):
    api_key = os.environ.get("AVIARIO_BREVO_API_KEY", "").strip()
    sender = os.environ.get("AVIARIO_EMAIL_FROM", "").strip()
    if not api_key or not sender:
        raise RuntimeError("Configura la clave de Brevo y un remitente verificado para enviar correos.")
    html_body = "<br>\n".join(
        html.escape(line) for line in body.splitlines()
    )
    payload = json.dumps({
        "sender": {"name": "Aviario Mr. Black", "email": sender},
        "to": [{"email": to_address}],
        "subject": subject,
        "textContent": body,
        "htmlContent": f"<p>{html_body}</p>",
    }).encode("utf-8")
    email_request = urlrequest.Request(
        "https://api.brevo.com/v3/smtp/email",
        data=payload,
        headers={
            "api-key": api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlrequest.urlopen(email_request, timeout=20):
            return
    except urlerror.HTTPError as error:
        app.logger.warning("Brevo respondió HTTP %s al enviar correo.", error.code)
        raise RuntimeError("El proveedor de correo no aceptó el mensaje. Revisa el remitente y la configuración.") from error
    except (urlerror.URLError, TimeoutError) as error:
        app.logger.warning("Falló la conexión con Brevo (%s).", type(error).__name__)
        raise RuntimeError("No se pudo conectar al proveedor de correo. Intenta de nuevo más tarde.") from error

def send_email(to_address, subject, body):
    provider = os.environ.get("AVIARIO_EMAIL_PROVIDER", "smtp").strip().lower()
    if provider == "brevo":
        return send_brevo_email(to_address, subject, body)
    if provider != "smtp":
        raise RuntimeError("AVIARIO_EMAIL_PROVIDER debe ser 'smtp' o 'brevo'.")
    host, port, username, password, sender = smtp_settings()
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = to_address
    message.set_content(body)
    with smtplib.SMTP(host, port, timeout=15) as smtp:
        smtp.ehlo()
        smtp.starttls(context=ssl.create_default_context())
        smtp.ehlo()
        smtp.login(username, password)
        smtp.send_message(message)

def verification_code_hash(user_id, code):
    secret = str(app.config["SECRET_KEY"]).encode("utf-8")
    payload = f"{user_id}:{code}".encode("utf-8")
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()

def password_reset_code_hash(user_id, code):
    secret = str(app.config["SECRET_KEY"]).encode("utf-8")
    payload = f"password-reset:{user_id}:{code}".encode("utf-8")
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()

def send_verification_email(email, code):
    send_email(
        email,
        "Verifica tu correo · Aviario Mr. Black",
        f"Tu código de verificación es {code}. Vence en 15 minutos. Si no solicitaste esta cuenta, ignora este mensaje.",
    )

def send_password_reset_email(email, code):
    send_email(
        email,
        "Recupera tu contraseña · Aviario Mr. Black",
        f"Tu código para cambiar la contraseña es {code}. Vence en 15 minutos. Si no solicitaste este cambio, ignora este mensaje.",
    )

def send_order_payment_email(order, items):
    item_lines = "\n".join(
        f"- {item['species']} ({item['bird_code']}): {format_cop(item['unit_price'])}"
        for item in items
    )
    body = (
        f"Hola {order['full_name']},\n\n"
        f"El aviario confirmó tu pedido #{order['id']}.\n\n"
        f"{item_lines}\n\n"
        f"Total: {format_cop(order['total'])}\n"
        f"Entrega: {order['delivery_method']}\n\n"
        f"Instrucciones para pagar por Nequi:\n{order['payment_instructions']}\n\n"
        "Cuando realices el pago, responde a este correo para que el aviario lo confirme."
    )
    send_email(order["email"], f"Instrucciones de pago del pedido #{order['id']}", body)

def valid_password(value):
    return bool(PASSWORD_PATTERN.fullmatch(value or ""))

def valid_login_password(value):
    return isinstance(value, str) and 0 < len(value) <= 1024

def db():
    if "db" not in g:
        g.db = connect_database()
    return g.db

@app.teardown_appcontext
def close_db(_error=None):
    conn = g.pop("db", None)
    if conn is not None: conn.close()

def init_db():
    conn = connect_database()
    try:
        if DB_ENGINE == "postgres":
            for statement in postgres_schema_statements():
                conn.execute(statement)
            conn.execute(
                "INSERT INTO admin_role_lock(lock_id) VALUES(1) ON CONFLICT(lock_id) DO NOTHING"
            )
        elif DB_ENGINE == "mysql":
            for statement in mysql_schema_statements():
                conn.execute(statement)
            user_columns = conn.execute("SHOW COLUMNS FROM users LIKE 'email_verified'").fetchone()
            if not user_columns:
                conn.execute("ALTER TABLE users ADD COLUMN email_verified TINYINT(1) NOT NULL DEFAULT 0 AFTER active")
            conn.execute("INSERT IGNORE INTO admin_role_lock(lock_id) VALUES(1)")
        else:
            conn.executescript(SCHEMA)
            # Migración aditiva: conserva filas y datos si ya existía un esquema previo.
            bird_columns={row[1] for row in conn.execute("PRAGMA table_info(birds)")}
            if "gallery" not in bird_columns:
                conn.execute("ALTER TABLE birds ADD COLUMN gallery TEXT")
            user_columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
            if "email_verified" not in user_columns:
                conn.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0")
            conn.execute("INSERT OR IGNORE INTO admin_role_lock(lock_id) VALUES(1)")
        conn.commit()
    finally:
        conn.close()

@app.cli.command("init-db")
def init_db_command():
    init_db()
    if DB_ENGINE == "mysql":
        print("Esquema MySQL listo.")
    elif DB_ENGINE == "postgres":
        print("Esquema PostgreSQL listo.")
    else:
        print(f"Base lista: {DB_PATH}")

@app.cli.command("create-superadmin")
def create_superadmin():
    """Crea un superadministrador solo desde la consola del servidor, máximo tres activos."""
    import getpass
    init_db()
    conn = connect_database()
    first = input("Nombres: ").strip(); last = input("Apellidos: ").strip()
    username = input("Usuario: ").strip(); email = input("Correo: ").strip().lower()
    if not valid_email(email):
        conn.close()
        raise SystemExit("Ingresa un correo electrónico válido.")
    password = getpass.getpass("Contraseña (10 a 20 caracteres: letras y números, sin símbolos): ")
    if not valid_password(password):
        conn.close()
        raise SystemExit("La contraseña debe tener entre 10 y 20 caracteres: letras y números, sin guiones ni símbolos.")
    try:
        begin_admin_role_change(conn)
        if active_superadmin_count(conn) >= MAX_SUPERADMINS:
            raise SystemExit(f"Ya existen {MAX_SUPERADMINS} superadministradores activos.")
        conn.execute(
            "INSERT INTO users(first_name,last_name,username,email,password_hash,role) "
            "VALUES(?,?,?,?,?,'superadmin')",
            (first, last, username, email, generate_password_hash(password)),
        )
        conn.commit()
    finally:
        conn.close()
    print("Superadministrador creado.")

@app.before_request
def csrf_check():
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        token = session.get("csrf_token")
        if not token or not secrets.compare_digest(token, request.form.get("csrf_token", "")):
            abort(400, "Formulario vencido. Recarga la página.")

@app.context_processor
def common():
    if "csrf_token" not in session: session["csrf_token"] = secrets.token_urlsafe(32)
    def permissions_for(user_id):
        return {row[0] for row in db().execute("SELECT permission FROM user_permissions WHERE user_id=?", (user_id,)).fetchall()}
    return {"csrf_token": session["csrf_token"], "current_user": g.get("user"), "permissions_for": permissions_for}

@app.before_request
def load_user():
    uid = session.get("user_id")
    g.user = db().execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone() if uid else None
    if uid and not g.user: session.clear()

def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not g.user: return redirect(url_for("login", next=request.path))
        return fn(*args, **kwargs)
    return wrapped

def permission_required(permission):
    def decorate(fn):
        @wraps(fn)
        @login_required
        def wrapped(*args, **kwargs):
            if g.user["role"] != "superadmin" and not db().execute("SELECT 1 FROM user_permissions WHERE user_id=? AND permission=?", (g.user["id"], permission)).fetchone():
                abort(403)
            return fn(*args, **kwargs)
        return wrapped
    return decorate

def log(action):
    log_activity(g.user["id"] if g.user else None, action)

def log_activity(user_id, action):
    db().execute("INSERT INTO activity_log(user_id,action) VALUES(?,?)", (user_id, action))
    db().commit()

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not valid_email(email):
            flash("Ingresa un correo electrónico válido.", "error")
        elif not valid_login_password(password):
            flash("Correo o contraseña incorrectos.", "error")
        else:
            conn = db()
            u = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if u and u["active"] and check_password_hash(u["password_hash"], password):
                cart_bird_ids = session.get("cart_bird_ids", [])
                session.clear()
                session["cart_bird_ids"] = cart_bird_ids
                session["user_id"] = u["id"]
                session["csrf_token"] = secrets.token_urlsafe(32)
                conn.execute("UPDATE users SET last_login=CURRENT_TIMESTAMP WHERE id=?", (u["id"],))
                conn.commit()
                g.user = u
                log("Inicio de sesión")
                target = safe_local_next(request.form.get("next") or request.args.get("next"))
                if target:
                    return redirect(target)
                if u["role"] == "usuario" and not conn.execute(
                    "SELECT 1 FROM user_permissions WHERE user_id=? LIMIT 1", (u["id"],)
                ).fetchone():
                    return redirect(url_for("catalog"))
                return redirect(url_for("dashboard"))
            if u and not u["active"] and conn.execute(
                "SELECT 1 FROM email_verifications WHERE user_id=?", (u["id"],)
            ).fetchone():
                flash("Confirma tu correo para activar la cuenta.", "error")
                return redirect(url_for("verify_email", email=email, next=safe_local_next(request.form.get("next"))))
            flash("Correo o contraseña incorrectos.", "error")
    return render_template(
        "login.html",
        next_url=safe_local_next(request.values.get("next") or request.args.get("next")),
    )

@app.route("/registro", methods=["GET", "POST"])
def register():
    next_url = safe_local_next(request.values.get("next") or request.args.get("next"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not valid_customer_email(email):
            flash("Regístrate con un correo Gmail, Hotmail u Outlook válido.", "error")
        elif not valid_password(password):
            flash("La contraseña debe tener entre 10 y 20 caracteres: letras y números, sin símbolos.", "error")
        else:
            try:
                smtp_settings()
            except RuntimeError as error:
                flash(str(error), "error")
            else:
                conn = db()
                existing = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
                if existing and existing["active"]:
                    flash("Ese correo ya tiene una cuenta. Inicia sesión.", "error")
                elif existing and conn.execute(
                    "SELECT 1 FROM email_verifications WHERE user_id=?", (existing["id"],)
                ).fetchone():
                    flash("La cuenta ya está pendiente de verificación. Solicita un nuevo código.", "error")
                    return redirect(url_for("verify_email", email=email, next=next_url))
                elif existing:
                    flash("No se pudo crear la cuenta. Contacta al administrador.", "error")
                else:
                    code = f"{secrets.randbelow(1_000_000):06d}"
                    cursor = conn.execute(
                        "INSERT INTO users(first_name,last_name,username,email,password_hash,role,active) "
                        "VALUES(?,?,?,?,?,'usuario',0)",
                        ("Cliente", "", f"buyer-{secrets.token_hex(8)}", email, generate_password_hash(password)),
                    )
                    user_id = cursor.lastrowid
                    now = int(time.time())
                    conn.execute(
                        "INSERT INTO email_verifications(user_id,code_hash,expires_at,last_sent_at) VALUES(?,?,?,?)",
                        (user_id, verification_code_hash(user_id, code), now + EMAIL_CODE_TTL, now),
                    )
                    conn.commit()
                    try:
                        send_verification_email(email, code)
                    except (OSError, smtplib.SMTPException, RuntimeError) as error:
                        app.logger.warning("No se pudo enviar el correo de verificación: %s", type(error).__name__)
                        conn.execute(
                            "UPDATE email_verifications SET last_sent_at=? WHERE user_id=?",
                            (now - EMAIL_CODE_RESEND_DELAY, user_id),
                        )
                        conn.commit()
                        flash("La cuenta quedó pendiente, pero no se pudo enviar el código. Intenta reenviarlo.", "error")
                    else:
                        flash("Te enviamos un código de verificación. Revisa tu correo.", "success")
                    log("Registro público pendiente de verificación")
                    return redirect(url_for("verify_email", email=email, next=next_url))
    return render_template("register.html", next_url=next_url)

@app.route("/verificar-correo", methods=["GET", "POST"])
def verify_email():
    email = request.values.get("email", "").strip().lower()
    next_url = safe_local_next(request.values.get("next") or request.args.get("next"))
    if request.method == "POST":
        code = request.form.get("code", "").strip()
        if not valid_email(email) or not re.fullmatch(r"\d{6}", code):
            flash("El correo o el código no son válidos.", "error")
        else:
            conn = db()
            user = conn.execute(
                "SELECT * FROM users WHERE email=? AND (active=0 OR email_verified=0)", (email,)
            ).fetchone()
            verification = conn.execute(
                "SELECT * FROM email_verifications WHERE user_id=?", (user["id"],)
            ).fetchone() if user else None
            now = int(time.time())
            if not user or not verification:
                flash("No encontramos una cuenta pendiente para esos datos.", "error")
            elif now > verification["expires_at"]:
                flash("El código venció. Solicita uno nuevo.", "error")
            elif verification["attempts"] >= EMAIL_CODE_MAX_ATTEMPTS:
                flash("Se agotaron los intentos. Solicita un código nuevo.", "error")
            elif not hmac.compare_digest(
                verification["code_hash"], verification_code_hash(user["id"], code)
            ):
                conn.execute(
                    "UPDATE email_verifications SET attempts=attempts+1 WHERE user_id=?",
                    (user["id"],),
                )
                conn.commit()
                flash("El código es incorrecto.", "error")
            else:
                conn.execute(
                    "UPDATE users SET active=1,email_verified=1,last_login=CURRENT_TIMESTAMP WHERE id=?",
                    (user["id"],),
                )
                conn.execute("DELETE FROM email_verifications WHERE user_id=?", (user["id"],))
                conn.commit()
                cart_bird_ids = session.get("cart_bird_ids", [])
                session.clear()
                session["cart_bird_ids"] = cart_bird_ids if isinstance(cart_bird_ids, list) else []
                session["user_id"] = user["id"]
                session["csrf_token"] = secrets.token_urlsafe(32)
                session.setdefault("cart_bird_ids", [])
                g.user = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
                log("Verificación de correo e inicio de sesión")
                flash("Correo verificado.", "success")
                return redirect(next_url or url_for("catalog"))
    return render_template("verify_email.html", email=email, next_url=next_url)

@app.post("/reenviar-codigo")
def resend_verification_code():
    email = request.form.get("email", "").strip().lower()
    next_url = safe_local_next(request.form.get("next"))
    if not valid_email(email):
        flash("Si hay una cuenta pendiente, recibirás un código cuando los datos sean válidos.", "success")
        return redirect(url_for("verify_email", next=next_url))
    conn = db()
    user = conn.execute(
        "SELECT * FROM users WHERE email=? AND (active=0 OR email_verified=0)", (email,)
    ).fetchone()
    verification = conn.execute(
        "SELECT * FROM email_verifications WHERE user_id=?", (user["id"],)
    ).fetchone() if user else None
    if not user:
        flash("Si hay una cuenta pendiente, recibirás un código cuando los datos sean válidos.", "success")
        return redirect(url_for("verify_email", next=next_url))
    now = int(time.time())
    if verification and now - verification["last_sent_at"] < EMAIL_CODE_RESEND_DELAY:
        flash("Espera un minuto antes de solicitar otro código.", "error")
        return redirect(url_for("verify_email", email=email, next=next_url))
    code = f"{secrets.randbelow(1_000_000):06d}"
    try:
        smtp_settings()
        send_verification_email(email, code)
    except RuntimeError as error:
        flash(str(error), "error")
        return redirect(url_for("verify_email", email=email, next=next_url))
    except (OSError, smtplib.SMTPException) as error:
        app.logger.warning("No se pudo reenviar el código: %s", type(error).__name__)
        flash("No se pudo enviar el código. Intenta de nuevo más tarde.", "error")
        return redirect(url_for("verify_email", email=email, next=next_url))
    if verification:
        conn.execute(
            "UPDATE email_verifications SET code_hash=?,expires_at=?,last_sent_at=?,attempts=0 WHERE user_id=?",
            (verification_code_hash(user["id"], code), now + EMAIL_CODE_TTL, now, user["id"]),
        )
    else:
        conn.execute(
            "INSERT INTO email_verifications(user_id,code_hash,expires_at,last_sent_at) VALUES(?,?,?,?)",
            (user["id"], verification_code_hash(user["id"], code), now + EMAIL_CODE_TTL, now),
        )
    conn.commit()
    flash("Te enviamos un nuevo código. Revisa tu correo.", "success")
    return redirect(url_for("verify_email", email=email, next=next_url))

@app.route("/mi-cuenta", methods=["GET", "POST"])
@login_required
def account_settings():
    conn = db()
    user = conn.execute("SELECT * FROM users WHERE id=?", (g.user["id"],)).fetchone()
    if request.method == "POST":
        if user["email_verified"]:
            flash("Tu correo ya está verificado.", "success")
        else:
            now = int(time.time())
            verification = conn.execute(
                "SELECT * FROM email_verifications WHERE user_id=?", (user["id"],)
            ).fetchone()
            if verification and now - verification["last_sent_at"] < EMAIL_CODE_RESEND_DELAY:
                flash("Espera un minuto antes de solicitar otro código.", "error")
            else:
                code = f"{secrets.randbelow(1_000_000):06d}"
                try:
                    smtp_settings()
                    send_verification_email(user["email"], code)
                except RuntimeError as error:
                    flash(str(error), "error")
                except (OSError, smtplib.SMTPException) as error:
                    app.logger.warning("No se pudo enviar la verificación de cuenta: %s", type(error).__name__)
                    flash("No se pudo enviar el código. Intenta de nuevo más tarde.", "error")
                else:
                    values = (
                        verification_code_hash(user["id"], code),
                        now + EMAIL_CODE_TTL,
                        now,
                        user["id"],
                    )
                    if verification:
                        conn.execute(
                            "UPDATE email_verifications SET code_hash=?,expires_at=?,last_sent_at=?,attempts=0 "
                            "WHERE user_id=?",
                            values,
                        )
                    else:
                        conn.execute(
                            "INSERT INTO email_verifications(user_id,code_hash,expires_at,last_sent_at) "
                            "VALUES(?,?,?,?)",
                            (user["id"], *values[:3]),
                        )
                    conn.commit()
                    log("Solicitud de verificación de correo")
                    flash("Te enviamos un código. Revisa tu correo.", "success")
                    return redirect(url_for("verify_email", email=user["email"], next="/mi-cuenta"))
    return render_template("account.html", user=user)

@app.route("/recuperar", methods=["GET", "POST"])
def forgot_password():
    email = request.values.get("email", "").strip().lower()
    if request.method == "POST":
        action = request.form.get("action", "request")
        email = request.form.get("email", "").strip().lower()
        conn = db()
        if action == "request":
            if not valid_email(email):
                flash("Ingresa un correo electrónico válido.", "error")
            else:
                try:
                    smtp_settings()
                except RuntimeError as error:
                    flash(str(error), "error")
                else:
                    user = conn.execute(
                        "SELECT * FROM users WHERE email=? AND active=1", (email,)
                    ).fetchone()
                    if user:
                        now = int(time.time())
                        reset = conn.execute(
                            "SELECT * FROM password_reset_codes WHERE user_id=?", (user["id"],)
                        ).fetchone()
                        if not reset or now - reset["last_sent_at"] >= EMAIL_CODE_RESEND_DELAY:
                            code = f"{secrets.randbelow(1_000_000):06d}"
                            try:
                                send_password_reset_email(email, code)
                            except (OSError, smtplib.SMTPException, RuntimeError) as error:
                                app.logger.warning(
                                    "No se pudo enviar el código de recuperación: %s",
                                    type(error).__name__,
                                )
                                flash("No se pudo enviar el código. Intenta de nuevo más tarde.", "error")
                                return redirect(url_for("forgot_password", email=email))
                            values = (
                                password_reset_code_hash(user["id"], code),
                                now + PASSWORD_RESET_TTL,
                                now,
                                user["id"],
                            )
                            if reset:
                                conn.execute(
                                    "UPDATE password_reset_codes SET code_hash=?,expires_at=?,last_sent_at=?,attempts=0 "
                                    "WHERE user_id=?",
                                    values,
                                )
                            else:
                                conn.execute(
                                    "INSERT INTO password_reset_codes(user_id,code_hash,expires_at,last_sent_at) "
                                    "VALUES(?,?,?,?)",
                                    (user["id"], *values[:3]),
                                )
                            conn.commit()
                    flash(
                        "Si existe una cuenta activa con ese correo, recibirás un código de recuperación.",
                        "success",
                    )
            return redirect(url_for("forgot_password", email=email))
        if action == "reset":
            code = request.form.get("code", "").strip()
            password = request.form.get("password", "")
            if not valid_email(email) or not re.fullmatch(r"\d{6}", code):
                flash("El correo o el código no son válidos.", "error")
            elif not valid_password(password):
                flash("La contraseña debe tener entre 10 y 20 caracteres: letras y números, sin símbolos.", "error")
            else:
                user = conn.execute(
                    "SELECT * FROM users WHERE email=? AND active=1", (email,)
                ).fetchone()
                reset = conn.execute(
                    "SELECT * FROM password_reset_codes WHERE user_id=?", (user["id"],)
                ).fetchone() if user else None
                now = int(time.time())
                if not user or not reset:
                    flash("El correo o el código no son válidos o ya vencieron.", "error")
                elif now > reset["expires_at"]:
                    conn.execute("DELETE FROM password_reset_codes WHERE user_id=?", (user["id"],))
                    conn.commit()
                    flash("El código venció. Solicita uno nuevo.", "error")
                elif reset["attempts"] >= PASSWORD_RESET_MAX_ATTEMPTS:
                    conn.execute("DELETE FROM password_reset_codes WHERE user_id=?", (user["id"],))
                    conn.commit()
                    flash("Se agotaron los intentos. Solicita un código nuevo.", "error")
                elif not hmac.compare_digest(
                    reset["code_hash"], password_reset_code_hash(user["id"], code)
                ):
                    conn.execute(
                        "UPDATE password_reset_codes SET attempts=attempts+1 WHERE user_id=?",
                        (user["id"],),
                    )
                    conn.commit()
                    flash("El correo o el código no son válidos o ya vencieron.", "error")
                else:
                    conn.execute(
                        "UPDATE users SET password_hash=?,email_verified=1 WHERE id=?",
                        (generate_password_hash(password), user["id"]),
                    )
                    conn.execute("DELETE FROM password_reset_codes WHERE user_id=?", (user["id"],))
                    conn.commit()
                    log_activity(user["id"], "Restablecimiento de contraseña")
                    flash("Contraseña actualizada. Ya puedes iniciar sesión.", "success")
                    return redirect(url_for("login"))
            return redirect(url_for("forgot_password", email=email))
        abort(400, "Acción de recuperación no válida.")
    return render_template("forgot_password.html", email=email)

@app.post("/logout")
@login_required
def logout(): session.clear(); return redirect(url_for("login"))

@app.route("/")
@login_required
def dashboard():
    conn=db()
    allowed=PERMISSIONS if g.user["role"]=="superadmin" else {r[0] for r in conn.execute("SELECT permission FROM user_permissions WHERE user_id=?",(g.user['id'],)).fetchall()}
    stats={}
    if "birds_view" in allowed: stats["birds"]=conn.execute("SELECT COUNT(*) FROM birds").fetchone()[0]
    if "clients_manage" in allowed: stats["clients"]=conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
    if "requests_manage" in allowed: stats["requests"]=conn.execute("SELECT COUNT(*) FROM requests WHERE status='Pendiente'").fetchone()[0]
    if "sales_manage" in allowed: stats["sales"]=conn.execute("SELECT COALESCE(SUM(amount),0) FROM sales WHERE status='Confirmada'").fetchone()[0]
    return render_template("dashboard.html", stats=stats, allowed=allowed)

def cart_birds():
    conn = db()
    raw_ids = session.get("cart_bird_ids", [])
    bird_ids = []
    if isinstance(raw_ids, list):
        for value in raw_ids:
            if isinstance(value, int) and value > 0 and value not in bird_ids:
                bird_ids.append(value)
            if len(bird_ids) >= MAX_CART_ITEMS:
                break
    available = []
    for bird_id in bird_ids:
        bird = conn.execute(
            "SELECT id,code,species,photo,price FROM birds WHERE id=? AND availability='Disponible'",
            (bird_id,),
        ).fetchone()
        if bird:
            available.append(bird)
    session["cart_bird_ids"] = [bird["id"] for bird in available]
    return available

@app.get("/catalogo")
def catalog():
    birds_for_sale = db().execute(
        "SELECT id,code,species,photo,description,price FROM birds "
        "WHERE availability='Disponible' ORDER BY id DESC"
    ).fetchall()
    return render_template("catalog.html", birds=birds_for_sale, cart_count=len(cart_birds()))

@app.post("/carrito/agregar/<int:bird_id>")
def add_to_cart(bird_id):
    bird = db().execute(
        "SELECT id FROM birds WHERE id=? AND availability='Disponible'", (bird_id,)
    ).fetchone()
    if not bird:
        flash("Ese ejemplar ya no está disponible.", "error")
        return redirect(url_for("catalog"))
    bird_ids = [item["id"] for item in cart_birds()]
    if bird_id not in bird_ids:
        if len(bird_ids) >= MAX_CART_ITEMS:
            flash(f"El carrito admite hasta {MAX_CART_ITEMS} ejemplares.", "error")
            return redirect(url_for("catalog"))
        bird_ids.append(bird_id)
        session["cart_bird_ids"] = bird_ids
    flash("Ave agregada al carrito.", "success")
    return redirect(url_for("cart"))

@app.get("/carrito")
def cart():
    birds_in_cart = cart_birds()
    total = sum(int(Decimal(str(bird["price"])).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                for bird in birds_in_cart)
    return render_template("cart.html", birds=birds_in_cart, total=total)

@app.post("/carrito/quitar/<int:bird_id>")
def remove_from_cart(bird_id):
    session["cart_bird_ids"] = [
        item["id"] for item in cart_birds() if item["id"] != bird_id
    ]
    flash("Ave retirada del carrito.", "success")
    return redirect(url_for("cart"))

@app.route("/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    birds_in_cart = cart_birds()
    if not birds_in_cart:
        flash("Tu carrito está vacío o alguno de los ejemplares ya no está disponible.", "error")
        return redirect(url_for("catalog"))
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        phone = request.form.get("phone", "").strip()
        delivery_method = request.form.get("delivery_method", "")
        delivery_address = request.form.get("delivery_address", "").strip()
        if not full_name or len(full_name) > 255 or not phone or len(phone) > 40:
            flash("Ingresa tu nombre y un teléfono de contacto válido.", "error")
        elif delivery_method not in {"recogida", "domicilio"}:
            flash("Selecciona cómo deseas recibir el pedido.", "error")
        elif delivery_method == "domicilio" and (not delivery_address or len(delivery_address) > 1000):
            flash("Ingresa la dirección para la entrega a domicilio.", "error")
        else:
            conn = db()
            current_birds = []
            for item in birds_in_cart:
                bird = conn.execute(
                    "SELECT id,code,species,price FROM birds WHERE id=? AND availability='Disponible'",
                    (item["id"],),
                ).fetchone()
                if not bird:
                    flash("Un ejemplar del carrito dejó de estar disponible. Revisa tu carrito.", "error")
                    return redirect(url_for("cart"))
                current_birds.append(bird)
            prices = [
                int(Decimal(str(bird["price"])).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                for bird in current_birds
            ]
            total = sum(prices)
            order_cursor = conn.execute(
                "INSERT INTO purchase_orders(user_id,full_name,email,phone,delivery_method,delivery_address,total) "
                "VALUES(?,?,?,?,?,?,?)",
                (g.user["id"], full_name, g.user["email"], phone, delivery_method,
                 delivery_address or None, total),
            )
            order_id = order_cursor.lastrowid
            for bird, price in zip(current_birds, prices):
                conn.execute(
                    "INSERT INTO purchase_order_items(order_id,bird_id,bird_code,species,unit_price) "
                    "VALUES(?,?,?,?,?)",
                    (order_id, bird["id"], bird["code"], bird["species"], price),
                )
            conn.commit()
            session["cart_bird_ids"] = []
            log("Registro de pedido público")
            flash(f"Pedido #{order_id} recibido. El aviario confirmará disponibilidad y pago por Nequi.", "success")
            return redirect(url_for("my_orders"))
    total = sum(int(Decimal(str(bird["price"])).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                for bird in birds_in_cart)
    return render_template("checkout.html", birds=birds_in_cart, total=total)

@app.get("/mis-compras")
@login_required
def my_orders():
    conn = db()
    orders = conn.execute(
        "SELECT * FROM purchase_orders WHERE user_id=? ORDER BY id DESC", (g.user["id"],)
    ).fetchall()
    items_by_order = {}
    for order in orders:
        items_by_order[order["id"]] = conn.execute(
            "SELECT * FROM purchase_order_items WHERE order_id=? ORDER BY bird_code",
            (order["id"],),
        ).fetchall()
    return render_template("my_orders.html", orders=orders, items_by_order=items_by_order)

@app.route("/admin/compras", methods=["GET", "POST"])
@permission_required("users_manage")
def manage_purchases():
    conn = db()
    if request.method == "POST":
        order_id = int(request.form.get("order_id", "0"))
        action = request.form.get("action", "")
        order = conn.execute("SELECT * FROM purchase_orders WHERE id=?", (order_id,)).fetchone()
        if not order:
            abort(404)
        items = conn.execute(
            "SELECT * FROM purchase_order_items WHERE order_id=? ORDER BY bird_code", (order_id,)
        ).fetchall()
        if action == "confirm":
            instructions = request.form.get("payment_instructions", "").strip()
            if order["status"] != "Pendiente de confirmación" or not instructions:
                abort(400, "El pedido no se puede confirmar o faltan las instrucciones de pago.")
            for item in items:
                if not item["bird_id"]:
                    conn.rollback()
                    flash("Uno de los ejemplares ya no existe; no se confirmó el pedido.", "error")
                    return redirect(url_for("manage_purchases"))
                cursor = conn.execute(
                    "UPDATE birds SET availability='Reservada' WHERE id=? AND availability='Disponible'",
                    (item["bird_id"],),
                )
                if cursor.rowcount != 1:
                    conn.rollback()
                    flash("Uno de los ejemplares ya no está disponible; no se confirmó el pedido.", "error")
                    return redirect(url_for("manage_purchases"))
            conn.execute(
                "UPDATE purchase_orders SET status='Pendiente de pago',payment_instructions=? WHERE id=?",
                (instructions, order_id),
            )
            conn.commit()
            order = conn.execute("SELECT * FROM purchase_orders WHERE id=?", (order_id,)).fetchone()
            try:
                send_order_payment_email(order, items)
            except (RuntimeError, OSError, smtplib.SMTPException) as error:
                app.logger.warning("No se pudieron enviar instrucciones de pago: %s", type(error).__name__)
                flash("Pedido confirmado; no se pudo enviar el correo. Contacta al comprador.", "error")
            else:
                flash("Pedido confirmado y enviado al correo del comprador.", "success")
            log(f"Confirmación de pedido #{order_id}")
        elif action == "paid":
            if order["status"] != "Pendiente de pago":
                abort(400, "El pedido no está pendiente de pago.")
            client = conn.execute(
                "SELECT id FROM clients WHERE email=? ORDER BY id LIMIT 1", (order["email"],)
            ).fetchone()
            if client:
                client_id = client["id"]
            else:
                client_cursor = conn.execute(
                    "INSERT INTO clients(name,email,phone,notes) VALUES(?,?,?,'Comprador del catálogo en línea')",
                    (order["full_name"], order["email"], order["phone"]),
                )
                client_id = client_cursor.lastrowid
            for item in items:
                if not item["bird_id"]:
                    conn.rollback()
                    flash("No se puede confirmar el pago: falta un ejemplar del pedido.", "error")
                    return redirect(url_for("manage_purchases"))
                cursor = conn.execute(
                    "UPDATE birds SET availability='Vendida' WHERE id=? AND availability='Reservada'",
                    (item["bird_id"],),
                )
                if cursor.rowcount != 1:
                    conn.rollback()
                    flash("No se puede confirmar el pago: el estado de un ejemplar cambió.", "error")
                    return redirect(url_for("manage_purchases"))
                conn.execute(
                    "INSERT INTO sales(client_id,bird_id,amount) VALUES(?,?,?)",
                    (client_id, item["bird_id"], item["unit_price"]),
                )
            conn.execute("UPDATE purchase_orders SET status='Pagada' WHERE id=?", (order_id,))
            conn.commit()
            log(f"Pago confirmado para el pedido #{order_id}")
            flash("Pago confirmado; la venta quedó registrada.", "success")
        elif action == "cancel":
            if order["status"] not in {"Pendiente de confirmación", "Pendiente de pago"}:
                abort(400, "El pedido ya no se puede cancelar.")
            for item in items:
                if item["bird_id"]:
                    conn.execute(
                        "UPDATE birds SET availability='Disponible' WHERE id=? AND availability='Reservada'",
                        (item["bird_id"],),
                    )
            conn.execute("UPDATE purchase_orders SET status='Cancelada' WHERE id=?", (order_id,))
            conn.commit()
            log(f"Cancelación de pedido #{order_id}")
            flash("Pedido cancelado.", "success")
        else:
            abort(400, "Acción de pedido no válida.")
        return redirect(url_for("manage_purchases"))
    orders = conn.execute("SELECT * FROM purchase_orders ORDER BY id DESC").fetchall()
    items_by_order = {}
    for order in orders:
        items_by_order[order["id"]] = conn.execute(
            "SELECT * FROM purchase_order_items WHERE order_id=? ORDER BY bird_code",
            (order["id"],),
        ).fetchall()
    return render_template("admin_purchases.html", orders=orders, items_by_order=items_by_order)

@app.route("/aves", methods=["GET","POST"])
@permission_required("birds_view")
def birds():
    if request.method=="POST":
        if g.user["role"]!="superadmin" and not db().execute("SELECT 1 FROM user_permissions WHERE user_id=? AND permission='birds_edit'",(g.user['id'],)).fetchone(): abort(403)
        f=request.form
        try:
            values = bird_form_values(f)
            main_uploads = _image_uploads("photo_file", 1)
            gallery_uploads = _image_uploads("gallery_files", MAX_GALLERY_UPLOADS)
        except ValueError as error:
            flash(str(error), "error")
            return redirect(url_for("birds"))
        photo = _save_validated_image(main_uploads[0]) if main_uploads else None
        gallery = []
        gallery.extend(_save_validated_image(image) for image in gallery_uploads)
        cursor = db().execute(
            "INSERT INTO birds(code,name,species,photo,gallery,sex,age,birth_date,description,characteristics,price) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (f"pending-{secrets.token_hex(16)}", values["species"], values["species"], photo,
             json.dumps(gallery, ensure_ascii=False), values["sex"], values["age"], values["birth_date"],
             values["description"], values["characteristics"], values["price"]),
        )
        db().execute("UPDATE birds SET code=? WHERE id=?", (next_bird_code(cursor.lastrowid), cursor.lastrowid))
        db().commit(); log("Registro de ave"); flash("Ave registrada.","success"); return redirect(url_for("birds"))
    return render_template("birds.html", birds=db().execute("SELECT * FROM birds ORDER BY id DESC").fetchall(), can_edit=g.user["role"]=="superadmin" or bool(db().execute("SELECT 1 FROM user_permissions WHERE user_id=? AND permission='birds_edit'",(g.user['id'],)).fetchone()), gallery_urls=gallery_urls)

@app.get("/uploads/<filename>")
def uploaded_image(filename):
    if Path(filename).name != filename:
        abort(404)
    storage = supabase_storage_config()
    if storage:
        if not re.fullmatch(r"[a-f0-9]{32}\.(?:jpg|jpeg|png|webp)", filename):
            abort(404)
        data = _supabase_storage_request(storage, "GET", filename)
        content_type = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
        }[Path(filename).suffix.lower()]
        return Response(data, mimetype=content_type, headers={"Cache-Control": "public, max-age=3600"})
    return send_from_directory(UPLOAD_FOLDER, filename)

@app.post("/aves/<int:bird_id>/editar")
@permission_required("birds_edit")
def edit_bird(bird_id):
    f=request.form
    bird = db().execute("SELECT photo,gallery FROM birds WHERE id=?", (bird_id,)).fetchone()
    if bird is None: abort(404)
    try:
        values = bird_form_values(f)
        main_uploads = _image_uploads("photo_file", 1)
        gallery_uploads = _image_uploads("gallery_files", MAX_GALLERY_UPLOADS)
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("birds"))
    photo = _save_validated_image(main_uploads[0]) if main_uploads else bird["photo"]
    gallery = gallery_urls(bird["gallery"])
    gallery.extend(_save_validated_image(image) for image in gallery_uploads)
    db().execute(
        "UPDATE birds SET name=?,species=?,photo=?,gallery=?,sex=?,age=?,birth_date=?,description=?,characteristics=?,price=? WHERE id=?",
        (values["species"], values["species"], photo, json.dumps(gallery, ensure_ascii=False), values["sex"],
         values["age"], values["birth_date"], values["description"], values["characteristics"], values["price"], bird_id),
    )
    db().commit(); log("Edición de ficha de ave"); return redirect(url_for("birds"))

@app.route("/clientes", methods=["GET","POST"])
@permission_required("clients_manage")
def clients():
    if request.method=="POST":
        f=request.form; db().execute("INSERT INTO clients(name,email,phone,notes) VALUES(?,?,?,?)",(f["name"].strip(),f.get("email"),f.get("phone"),f.get("notes"))); db().commit(); log("Registro de cliente"); return redirect(url_for("clients"))
    return render_template("simple_list.html", title="Clientes", rows=db().execute("SELECT * FROM clients ORDER BY id DESC").fetchall(), fields=("name","email","phone"), form_fields=(("name","Nombre","text"),("email","Correo","email"),("phone","Teléfono","tel"),("notes","Notas","text")))

@app.route("/solicitudes", methods=["GET","POST"])
@permission_required("requests_manage")
def requests_page():
    conn=db()
    if request.method=="POST":
        conn.execute("INSERT INTO requests(client_id,bird_id,details) VALUES(?,?,?)",(request.form.get("client_id") or None,request.form.get("bird_id") or None,request.form["details"].strip())); conn.commit(); log("Registro de solicitud"); return redirect(url_for("requests_page"))
    rows=conn.execute("SELECT r.*,c.name client,b.species bird FROM requests r LEFT JOIN clients c ON c.id=r.client_id LEFT JOIN birds b ON b.id=r.bird_id ORDER BY r.id DESC").fetchall()
    return render_template("requests.html",rows=rows,clients=conn.execute("SELECT * FROM clients").fetchall(),birds=conn.execute("SELECT * FROM birds").fetchall())

@app.route("/ventas", methods=["GET","POST"])
@permission_required("sales_manage")
def sales():
    conn=db()
    if request.method=="POST":
        bid=int(request.form["bird_id"]); bird=conn.execute("SELECT * FROM birds WHERE id=? AND availability='Disponible'",(bid,)).fetchone()
        if not bird: abort(400,"El ave ya no está disponible.")
        conn.execute("INSERT INTO sales(client_id,bird_id,amount) VALUES(?,?,?)",(request.form.get("client_id") or None,bid,float(bird["price"]))); conn.execute("UPDATE birds SET availability='Vendida' WHERE id=?",(bid,)); conn.commit(); log("Registro de venta"); return redirect(url_for("sales"))
    return render_template("sales.html",rows=conn.execute("SELECT s.*,c.name client,b.species bird FROM sales s LEFT JOIN clients c ON c.id=s.client_id LEFT JOIN birds b ON b.id=s.bird_id ORDER BY s.id DESC").fetchall(), clients=conn.execute("SELECT * FROM clients").fetchall(), birds=conn.execute("SELECT * FROM birds WHERE availability='Disponible'").fetchall())

@app.route("/usuarios", methods=["GET","POST"])
@permission_required("users_manage")
def users():
    conn=db()
    if request.method=="POST":
        f=request.form; role=f.get("role","usuario")
        if role not in {"usuario","superadmin"}: abort(400)
        if role=="superadmin" and g.user["role"]!="superadmin": abort(403)
        email=f.get("email","").strip().lower()
        password=f.get("password","")
        if not valid_email(email): flash("Ingresa un correo electrónico válido.","error"); return redirect(url_for("users"))
        if not valid_password(password): flash("La contraseña debe tener entre 10 y 20 caracteres: letras y números, sin guiones ni símbolos.","error"); return redirect(url_for("users"))
        if role == "superadmin":
            begin_admin_role_change(conn)
            if active_superadmin_count(conn) >= MAX_SUPERADMINS:
                conn.rollback()
                flash(f"Solo puede haber {MAX_SUPERADMINS} superadministradores activos.", "error")
                return redirect(url_for("users"))
        cur=conn.execute("INSERT INTO users(first_name,last_name,username,email,phone,password_hash,role) VALUES(?,?,?,?,?,?,?)",(f["first_name"].strip(),f["last_name"].strip(),f["username"].strip(),email,f.get("phone"),generate_password_hash(password),role))
        for p in request.form.getlist("permissions"):
            if p in PERMISSIONS: conn.execute("INSERT OR IGNORE INTO user_permissions(user_id,permission) VALUES(?,?)",(cur.lastrowid,p))
        conn.commit(); log("Creación de usuario"); return redirect(url_for("users"))
    return render_template(
        "users.html",
        users=conn.execute("SELECT * FROM users ORDER BY id").fetchall(),
        permissions=sorted(PERMISSIONS),
        admin_count=active_superadmin_count(conn),
        max_admins=MAX_SUPERADMINS,
        can_assign_admin=g.user["role"] == "superadmin",
    )

@app.post("/usuarios/<int:user_id>/estado")
@permission_required("users_manage")
def user_state(user_id):
    if user_id==g.user["id"]: abort(400,"No puedes desactivar tu propia cuenta.")
    conn=db(); u=conn.execute("SELECT * FROM users WHERE id=?",(user_id,)).fetchone()
    if not u: abort(404)
    if u["role"] == "superadmin" and g.user["role"] != "superadmin": abort(403)
    if u["role"] == "superadmin":
        begin_admin_role_change(conn)
        if not u["active"] and active_superadmin_count(conn) >= MAX_SUPERADMINS:
            conn.rollback()
            flash(f"Ya hay {MAX_SUPERADMINS} superadministradores activos; no se puede activar otra cuenta.", "error")
            return redirect(url_for("users"))
    conn.execute("UPDATE users SET active=? WHERE id=?",(0 if u["active"] else 1,user_id)); conn.commit(); log("Cambio de estado de usuario"); return redirect(url_for("users"))

@app.route("/usuarios/<int:user_id>/editar", methods=["GET","POST"])
@permission_required("users_manage")
def edit_user(user_id):
    conn=db(); target=conn.execute("SELECT * FROM users WHERE id=?",(user_id,)).fetchone()
    if not target: abort(404)
    if target["role"] == "superadmin" and g.user["role"] != "superadmin": abort(403)
    if request.method=="POST":
        role=request.form.get("role")
        if role not in {"usuario","superadmin"}: abort(400)
        if (role == "superadmin" or target["role"] == "superadmin") and g.user["role"] != "superadmin":
            abort(403)
        if target["id"]==g.user["id"] and role!=g.user["role"]: abort(403,"No puedes cambiar tu propio rol.")
        email=request.form.get("email","").strip().lower()
        if not valid_email(email): flash("Ingresa un correo electrónico válido.","error"); return redirect(url_for("edit_user",user_id=user_id))
        if role == "superadmin":
            begin_admin_role_change(conn)
            target = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not target: abort(404)
            if target["active"] and target["role"] != "superadmin" and active_superadmin_count(conn) >= MAX_SUPERADMINS:
                conn.rollback()
                flash(f"Solo puede haber {MAX_SUPERADMINS} superadministradores activos.", "error")
                return redirect(url_for("edit_user", user_id=user_id))
        email_changed = email != target["email"]
        conn.execute(
            "UPDATE users SET first_name=?,last_name=?,username=?,email=?,phone=?,role=?,email_verified=? WHERE id=?",
            (
                request.form["first_name"].strip(),
                request.form["last_name"].strip(),
                request.form["username"].strip(),
                email,
                request.form.get("phone"),
                role,
                0 if email_changed else target["email_verified"],
                user_id,
            ),
        )
        if email_changed:
            conn.execute("DELETE FROM email_verifications WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM password_reset_codes WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM user_permissions WHERE user_id=?",(user_id,))
        for p in request.form.getlist("permissions"):
            if p in PERMISSIONS: conn.execute("INSERT OR IGNORE INTO user_permissions(user_id,permission) VALUES(?,?)",(user_id,p))
        conn.commit(); log("Edición de usuario y permisos"); return redirect(url_for("users"))
    selected={r[0] for r in conn.execute("SELECT permission FROM user_permissions WHERE user_id=?",(user_id,)).fetchall()}
    return render_template(
        "edit_user.html",
        target=target,
        permissions=sorted(PERMISSIONS),
        selected=selected,
        admin_count=active_superadmin_count(conn),
        max_admins=MAX_SUPERADMINS,
        can_assign_admin=g.user["role"] == "superadmin",
    )

@app.post("/usuarios/<int:user_id>/restablecer")
@permission_required("users_manage")
def reset_user_password(user_id):
    password=request.form.get("password","")
    if not valid_password(password): abort(400,"La contraseña debe tener entre 10 y 20 caracteres: letras y números, sin guiones ni símbolos.")
    conn = db()
    cur=conn.execute("UPDATE users SET password_hash=? WHERE id=?",(generate_password_hash(password),user_id))
    if cur.rowcount==0: abort(404)
    conn.execute("DELETE FROM password_reset_codes WHERE user_id=?", (user_id,))
    conn.commit(); log("Restablecimiento de contraseña de usuario"); flash("Contraseña restablecida.","success"); return redirect(url_for("users"))

@app.route("/reportes")
@permission_required("reports_view")
def reports():
    return render_template("reports.html",sales=db().execute("SELECT * FROM sales ORDER BY id DESC").fetchall(),activity=db().execute("SELECT a.*,u.username FROM activity_log a LEFT JOIN users u ON u.id=a.user_id ORDER BY a.id DESC LIMIT 100").fetchall())

if __name__ == "__main__":
    init_db(); app.run(debug=False)
