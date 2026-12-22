# Aviario Mr. Black

Aplicación independiente para gestionar inventario de aves, clientes, solicitudes, ventas, usuarios y actividad. Está separada del código de EDUTURNOS y usa una base SQLite propia en `data/aviario.sqlite3` de forma local; puede conectarse a MySQL en producción.

## Inicio local (Windows)

Ejecuta `INICIAR.bat`. En el primer inicio prepara un entorno Python local y crea la base vacía. Para crear la primera cuenta, desde esta carpeta ejecuta:

```powershell
$env:AVIARIO_SECRET = 'una-clave-local-larga-y-aleatoria'
python -m flask --app app create-superadmin
```

El alta inicial solo se hace desde consola. Luego abre `http://127.0.0.1:5000/login`. Antes de publicar el servicio, configura `AVIARIO_SECRET` con una clave aleatoria privada y activa HTTPS.

## App móvil

La interfaz web es adaptable a teléfono. `mobile-app` incluye la configuración de Capacitor para preparar una app Android conectada al servidor central. Define `AVIARIO_MOBILE_URL` como la dirección HTTPS del despliegue antes de sincronizar Android (`npm install`, `npm run cap:add`, `npm run cap:sync`). No uses la URL local como destino de una app instalada fuera de tu computador.

## Acceso y permisos

Solo hay dos roles: `superadmin` y `usuario`. Puede haber hasta tres Superadministradores activos; el límite se valida en el servidor al crear, promover o activar cuentas. Cada persona usa su propia contraseña y el sistema no define claves compartidas. El Superadministrador administra las cuentas y permisos; cada usuario solo entra a módulos autorizados. Las rutas vuelven a validar los permisos en el servidor. El inicio de sesión usa el correo de la cuenta y valida contraseñas de 10 a 20 caracteres, con letras y números permitidos (sin guiones ni otros símbolos); se acepta cualquier dirección con formato de correo válido, pero debe pertenecer a una cuenta activa. Las cuentas pueden verificar su correo desde **Mi cuenta** y recuperar la contraseña con un código de un solo uso, limitado por tiempo e intentos. Contraseñas con hash Werkzeug, formularios POST con token CSRF, cookies de sesión HTTPOnly y bitácora de acciones.

La ficha de aves identifica cada ejemplar por su especie y genera automáticamente códigos consecutivos como `Ave-0001`. El precio se registra como una cantidad entera en pesos colombianos (COP). La edad se calcula a partir de la fecha de nacimiento; si no se conoce, se puede escribir una edad aproximada. La descripción, las características y las fotografías son opcionales.

En el inventario se pueden seleccionar fotos del dispositivo para la imagen principal y la galería. Se admiten JPG, PNG y WebP; cada imagen puede pesar hasta 8 MB y se almacenan en `data/uploads/`, separado de los archivos de la aplicación para conservarlas en el servidor. Los campos antiguos que no se muestran en la ficha se mantienen en la base de datos para no eliminar información existente; la disponibilidad interna sigue utilizándose para evitar vender un ejemplar más de una vez.

## Base de datos

La aplicación crea el esquema en la base seleccionada si falta. Por defecto utiliza SQLite localmente. El SQL completo para crear la base y sus tablas está en `database/mysql_schema.sql`. Para MySQL, configura `AVIARIO_DB_ENGINE=mysql` y `AVIARIO_MYSQL_HOST`, `AVIARIO_MYSQL_PORT`, `AVIARIO_MYSQL_DATABASE`, `AVIARIO_MYSQL_USER` y `AVIARIO_MYSQL_PASSWORD` en `.env` local o en el entorno privado del servidor. La contraseña debe mantenerse fuera del repositorio. El cambio de backend no importa registros de SQLite: esa base queda intacta como respaldo y la base MySQL inicia vacía. No se conecta a la base de EDUTURNOS.

### Registro público y compras

Las personas pueden crear cuentas de comprador con direcciones Gmail, Googlemail, Hotmail, Outlook, Live o MSN. La cuenta solo se activa después de verificar un código de seis dígitos enviado por correo. Estas cuentas tienen el rol `usuario` y no reciben permisos operativos ni administrativos. El comando privado `create-superadmin` crea cuentas administrativas hasta completar el máximo de tres Superadministradores activos.

Configura el envío de códigos con una cuenta Gmail y una contraseña de aplicación (no la contraseña normal de Gmail). En `.env` local o como variables privadas del sitio, define `AVIARIO_SMTP_USER`, `AVIARIO_SMTP_PASSWORD` y, opcionalmente, `AVIARIO_SMTP_HOST` (predeterminado `smtp.gmail.com`), `AVIARIO_SMTP_PORT` (predeterminado `587`) y `AVIARIO_SMTP_FROM`. No escribas la contraseña en el código ni la compartas por chat. Sin estas variables el sitio permite explorar el catálogo, pero no completar el registro con verificación.

Los compradores pueden agregar varias aves al carrito y solicitar recogida o entrega. Los pedidos quedan pendientes y no reservan aves hasta que el Superadministrador confirme su disponibilidad. La aplicación envía entonces las instrucciones manuales de pago por Nequi; al marcar el pago recibido, reserva las aves como vendidas y registra cada operación en el módulo de ventas.

### Usar con XAMPP en local

Enciende **MySQL** desde el panel de XAMPP. La base `aviario_mr_black` puede crearse importando `database/mysql_schema.sql` en phpMyAdmin (`http://localhost/phpmyadmin`). Usa un usuario MySQL dedicado con permisos solo sobre esa base. Copia `.env.example` como `.env` y configura ahí:

```dotenv
AVIARIO_DB_ENGINE=mysql
AVIARIO_MYSQL_HOST=127.0.0.1
AVIARIO_MYSQL_PORT=3306
AVIARIO_MYSQL_DATABASE=aviario_mr_black
AVIARIO_MYSQL_USER=aviario_user
AVIARIO_MYSQL_PASSWORD=tu-clave-local
```

Guarda `.env` sin compartirlo ni subirlo al repositorio; está excluido por `.gitignore`. Ejecuta `INICIAR.bat` para iniciar la aplicación con esa configuración. XAMPP solo es accesible en tu computador: un sitio alojado en Alwaysdata no puede conectarse al `127.0.0.1` de tu computador.

## Publicar gratis en PythonAnywhere

Para empezar sin crear servicios de base de datos o almacenamiento aparte, usa una cuenta gratuita [Beginner de PythonAnywhere](https://www.pythonanywhere.com/registration/register/beginner/). El código, la base SQLite vacía y las fotos se guardan en el espacio persistente de la cuenta. La dirección gratuita tiene el formato `https://TU-USUARIO.pythonanywhere.com/`.

1. Crea la cuenta gratuita y confirma el correo. El nombre de usuario elegido forma parte del enlace.
2. En **Consoles**, abre una consola **Bash** y ejecuta:

   ```bash
   git clone https://github.com/Taliana123/Aviario-Mr.Black.git ~/aviario-mr-black
   cd ~/aviario-mr-black
   mkvirtualenv aviario --python=python3.13
   pip install -r requirements-pythonanywhere.txt
   ```

3. En **Web**, pulsa **Add a new web app**, elige el subdominio gratuito, selecciona **Manual configuration** y usa la misma versión de Python del entorno virtual. En **Virtualenv**, escribe `/home/TU-USUARIO/.virtualenvs/aviario`.
4. Abre el archivo WSGI desde esa página y reemplaza su contenido por:

   ```python
   import os
   import sys

   project = "/home/TU-USUARIO/aviario-mr-black"
   if project not in sys.path:
       sys.path.insert(0, project)
   os.environ.setdefault("AVIARIO_HTTPS", "1")

   from wsgi import application
   ```

   Reemplaza `TU-USUARIO` por tu usuario real de PythonAnywhere. Guarda el archivo.
5. En **Web**, pulsa **Reload**. Al iniciar, `wsgi.py` crea el esquema SQLite vacío y la clave privada. Para crear la cuenta administrativa, vuelve a **Consoles → Bash** y ejecuta:

   ```bash
   cd ~/aviario-mr-black
   workon aviario
   python -m flask --app app create-superadmin
   ```

   El comando solicita los datos y la contraseña de forma interactiva. No uses una clave compartida.

**Límites del plan gratuito:** es para proyectos pequeños y tiene recursos y conexiones salientes restringidos. El SMTP de Gmail y el servicio de correo de Brevo no están garantizados en el plan gratuito; sin correo saliente no funcionarán la verificación de cuentas públicas ni la recuperación por correo. La cuenta administrativa creada en consola sí puede iniciar sesión. Para habilitar correo se necesita un proveedor HTTPS permitido por PythonAnywhere o un plan/proveedor con salida de red.

PythonAnywhere documenta el despliegue Flask en [su guía oficial](https://help.pythonanywhere.com/pages/Flask/) y publica los límites del plan en [precios y cuentas](https://www.pythonanywhere.com/pricing/).

### Alternativa: Render

`render.yaml` mantiene una configuración alternativa de Render con PostgreSQL y almacenamiento de imágenes externos. No es la opción más sencilla: requiere configurar Supabase y un proveedor de correo por separado. El plan gratuito de Render también pierde los archivos locales al reiniciar y puede pausar el servicio; no uses SQLite local en Render para guardar datos.

## Publicar en Alwaysdata

Sube únicamente esta carpeta a `~/aviario-mr-black`. En Alwaysdata crea un sitio nuevo de tipo **Python WSGI**, con `wsgi.py` como aplicación y `~/aviario-mr-black` como directorio de trabajo; selecciona Python 3.11 o superior y el entorno virtual `~/aviario-mr-black/.venv`. Instala dependencias con `python -m pip install -r ~/aviario-mr-black/requirements.txt` dentro de ese entorno.

Si el panel de Alwaysdata permite bases de datos para la cuenta, crea una base **MySQL/MariaDB** y un usuario con permisos sobre ella. En la configuración del sitio establece `AVIARIO_DB_ENGINE=mysql`, `AVIARIO_MYSQL_HOST`, `AVIARIO_MYSQL_PORT` (normalmente `3306`), `AVIARIO_MYSQL_DATABASE`, `AVIARIO_MYSQL_USER` y `AVIARIO_MYSQL_PASSWORD` con los valores que muestra el panel. Mantén la contraseña solo como variable privada del sitio. Antes de reiniciar, ejecuta `cd ~/aviario-mr-black && .venv/bin/python -m pip install -r requirements.txt && .venv/bin/python -m flask --app app init-db`; esto crea el esquema vacío en MySQL. SQLite no se importa ni se modifica. Asigna una dirección propia al sitio y activa HTTPS; no reutilices la dirección ni la configuración de EDUTURNOS.

El primer arranque crea el esquema de la base seleccionada y una clave de sesión aleatoria con permisos privados dentro de `data/`. Crea cada cuenta administrativa por SSH con `cd ~/aviario-mr-black && .venv/bin/python -m flask --app app create-superadmin`; el comando valida el máximo de tres Superadministradores activos y solicita una contraseña individual de forma interactiva. No es necesario abrir un registro público para crear una cuenta administrativa.
