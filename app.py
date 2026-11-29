import json
import os
import re
import secrets
import sqlite3
import stat
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import wraps
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, abort, flash, g, redirect, render_template, request, send_from_directory, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.exceptions import RequestEntityTooLarge

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")
DB_PATH = Path(os.environ.get("AVIARIO_DB", BASE / "data" / "aviario.sqlite3"))
DB_ENGINE = os.environ.get("AVIARIO_DB_ENGINE", "sqlite").strip().lower()
MYSQL_SCHEMA_PATH = BASE / "database" / "mysql_schema.sql"
UPLOAD_FOLDER = DB_PATH.parent / "uploads"
MAX_IMAGE_SIZE = 8 * 1024 * 1024
MAX_GALLERY_UPLOADS = 6
MAX_REQUEST_SIZE = 16 * 1024 * 1024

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
    UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)
    filename = f"{secrets.token_hex(16)}{extension}"
    target = UPLOAD_FOLDER / filename
    temporary = UPLOAD_FOLDER / f".{filename}.tmp"
    with temporary.open("xb") as image_file:
        image_file.write(data)
    os.replace(temporary, target)
    return url_for("uploaded_image", filename=filename)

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

@app.context_processor
def bird_template_helpers():
    return {"bird_age": displayed_bird_age, "today_iso": date.today().isoformat()}

@app.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return "La carga supera 16 MB. Selecciona menos fotos o imágenes más pequeñas.", 413

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, first_name TEXT NOT NULL, last_name TEXT NOT NULL,
 username TEXT NOT NULL UNIQUE, email TEXT NOT NULL UNIQUE, phone TEXT, password_hash TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('superadmin','usuario')), active INTEGER NOT NULL DEFAULT 1,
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
"""
PERMISSIONS = {"birds_view", "birds_edit", "clients_manage", "requests_manage", "sales_manage", "reports_view"}
EMAIL_PATTERN = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}\Z")
PASSWORD_PATTERN = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]{10,20}\Z")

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

    def close(self):
        self._connection.close()

def connect_database():
    if DB_ENGINE == "sqlite":
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(DB_PATH)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection
    if DB_ENGINE != "mysql":
        raise RuntimeError("AVIARIO_DB_ENGINE debe ser 'sqlite' o 'mysql'.")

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
    )
    return MySQLConnection(connection)

def mysql_schema_statements():
    statements = []
    for statement in MYSQL_SCHEMA_PATH.read_text(encoding="utf-8").split(";"):
        statement = statement.strip()
        if statement and not statement.upper().startswith(("CREATE DATABASE", "USE ")):
            statements.append(statement)
    return statements

def valid_email(value):
    email = (value or "").strip()
    if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
        return False
    local = email.rsplit("@", 1)[0]
    return len(local) <= 64 and not local.startswith(".") and not local.endswith(".") and ".." not in local

def valid_password(value):
    return bool(PASSWORD_PATTERN.fullmatch(value or ""))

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
        if DB_ENGINE == "mysql":
            for statement in mysql_schema_statements():
                conn.execute(statement)
        else:
            conn.executescript(SCHEMA)
            # Migración aditiva: conserva filas y datos si ya existía un esquema previo.
            bird_columns={row[1] for row in conn.execute("PRAGMA table_info(birds)")}
            if "gallery" not in bird_columns:
                conn.execute("ALTER TABLE birds ADD COLUMN gallery TEXT")
        conn.commit()
    finally:
        conn.close()

@app.cli.command("init-db")
def init_db_command():
    init_db()
    print("Esquema MySQL listo." if DB_ENGINE == "mysql" else f"Base lista: {DB_PATH}")

@app.cli.command("create-superadmin")
def create_superadmin():
    """Crea el primer superadministrador solo desde la consola del servidor."""
    import getpass
    init_db()
    conn = connect_database()
    if conn.execute("SELECT 1 FROM users WHERE role='superadmin' LIMIT 1").fetchone():
        print("Ya existe un superadministrador."); conn.close(); return
    first = input("Nombres: ").strip(); last = input("Apellidos: ").strip()
    username = input("Usuario: ").strip(); email = input("Correo: ").strip().lower()
    if not valid_email(email):
        conn.close()
        raise SystemExit("Ingresa un correo electrónico válido.")
    password = getpass.getpass("Contraseña (10 a 20 caracteres: letras y números, sin símbolos): ")
    if not valid_password(password):
        conn.close()
        raise SystemExit("La contraseña debe tener entre 10 y 20 caracteres: letras y números, sin guiones ni símbolos.")
    conn.execute("INSERT INTO users(first_name,last_name,username,email,password_hash,role) VALUES(?,?,?,?,?,'superadmin')",
                 (first,last,username,email,generate_password_hash(password)))
    conn.commit(); conn.close(); print("Superadministrador creado.")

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
    db().execute("INSERT INTO activity_log(user_id,action) VALUES(?,?)", (g.user["id"] if g.user else None, action)); db().commit()

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not valid_email(email):
            flash("Ingresa un correo electrónico válido.", "error")
        elif not valid_password(password):
            flash("La contraseña debe tener entre 10 y 20 caracteres: letras y números, sin guiones ni símbolos.", "error")
        else:
            u = db().execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if u and u["active"] and check_password_hash(u["password_hash"], password):
                session.clear(); session["user_id"] = u["id"]; session["csrf_token"] = secrets.token_urlsafe(32)
                db().execute("UPDATE users SET last_login=CURRENT_TIMESTAMP WHERE id=?", (u["id"],)); db().commit()
                g.user=u; log("Inicio de sesión")
                target=request.args.get("next", "")
                return redirect(target if target.startswith("/") and not target.startswith("//") else url_for("dashboard"))
            flash("Correo o contraseña incorrectos.", "error")
    return render_template("login.html")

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
@permission_required("birds_view")
def uploaded_image(filename):
    if Path(filename).name != filename:
        abort(404)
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
        cur=conn.execute("INSERT INTO users(first_name,last_name,username,email,phone,password_hash,role) VALUES(?,?,?,?,?,?,?)",(f["first_name"].strip(),f["last_name"].strip(),f["username"].strip(),email,f.get("phone"),generate_password_hash(password),role))
        for p in request.form.getlist("permissions"):
            if p in PERMISSIONS: conn.execute("INSERT OR IGNORE INTO user_permissions(user_id,permission) VALUES(?,?)",(cur.lastrowid,p))
        conn.commit(); log("Creación de usuario"); return redirect(url_for("users"))
    return render_template("users.html",users=conn.execute("SELECT * FROM users ORDER BY id").fetchall(),permissions=sorted(PERMISSIONS))

@app.post("/usuarios/<int:user_id>/estado")
@permission_required("users_manage")
def user_state(user_id):
    if user_id==g.user["id"]: abort(400,"No puedes desactivar tu propia cuenta.")
    conn=db(); u=conn.execute("SELECT * FROM users WHERE id=?",(user_id,)).fetchone()
    if not u: abort(404)
    conn.execute("UPDATE users SET active=? WHERE id=?",(0 if u["active"] else 1,user_id)); conn.commit(); log("Cambio de estado de usuario"); return redirect(url_for("users"))

@app.route("/usuarios/<int:user_id>/editar", methods=["GET","POST"])
@permission_required("users_manage")
def edit_user(user_id):
    conn=db(); target=conn.execute("SELECT * FROM users WHERE id=?",(user_id,)).fetchone()
    if not target: abort(404)
    if request.method=="POST":
        role=request.form.get("role")
        if role not in {"usuario","superadmin"}: abort(400)
        if target["id"]==g.user["id"] and role!=g.user["role"]: abort(403,"No puedes cambiar tu propio rol.")
        email=request.form.get("email","").strip().lower()
        if not valid_email(email): flash("Ingresa un correo electrónico válido.","error"); return redirect(url_for("edit_user",user_id=user_id))
        conn.execute("UPDATE users SET first_name=?,last_name=?,username=?,email=?,phone=?,role=? WHERE id=?",(request.form["first_name"].strip(),request.form["last_name"].strip(),request.form["username"].strip(),email,request.form.get("phone"),role,user_id))
        conn.execute("DELETE FROM user_permissions WHERE user_id=?",(user_id,))
        for p in request.form.getlist("permissions"):
            if p in PERMISSIONS: conn.execute("INSERT OR IGNORE INTO user_permissions(user_id,permission) VALUES(?,?)",(user_id,p))
        conn.commit(); log("Edición de usuario y permisos"); return redirect(url_for("users"))
    selected={r[0] for r in conn.execute("SELECT permission FROM user_permissions WHERE user_id=?",(user_id,)).fetchall()}
    return render_template("edit_user.html", target=target, permissions=sorted(PERMISSIONS), selected=selected)

@app.post("/usuarios/<int:user_id>/restablecer")
@permission_required("users_manage")
def reset_user_password(user_id):
    password=request.form.get("password","")
    if not valid_password(password): abort(400,"La contraseña debe tener entre 10 y 20 caracteres: letras y números, sin guiones ni símbolos.")
    cur=db().execute("UPDATE users SET password_hash=? WHERE id=?",(generate_password_hash(password),user_id))
    if cur.rowcount==0: abort(404)
    db().commit(); log("Restablecimiento de contraseña de usuario"); flash("Contraseña restablecida.","success"); return redirect(url_for("users"))

@app.route("/reportes")
@permission_required("reports_view")
def reports():
    return render_template("reports.html",sales=db().execute("SELECT * FROM sales ORDER BY id DESC").fetchall(),activity=db().execute("SELECT a.*,u.username FROM activity_log a LEFT JOIN users u ON u.id=a.user_id ORDER BY a.id DESC LIMIT 100").fetchall())

if __name__ == "__main__":
    init_db(); app.run(debug=False)
