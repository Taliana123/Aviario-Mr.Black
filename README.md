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

## Publicar gratis con Render y Supabase

El proyecto incluye `render.yaml` para desplegar el sitio Flask en Render. PostgreSQL y las fotos se guardan en Supabase para no depender del disco temporal de Render. El correo usa la API HTTPS de Brevo; no requiere abrir puertos SMTP.

1. Crea un proyecto gratuito de Supabase y guarda la URI de PostgreSQL del **Session pooler**. Crea un bucket privado llamado `aviario-images` en Storage y conserva su clave de servidor (`service_role`) solo en Render.
2. Crea una cuenta gratuita de Brevo, verifica un remitente y genera una clave API.
3. En Render, crea un **Blueprint** desde `Taliana123/Aviario-Mr.Black`, rama `main`, usando `render.yaml`. Configura allí `AVIARIO_DATABASE_URL`, `AVIARIO_SUPABASE_URL`, `AVIARIO_SUPABASE_STORAGE_KEY`, `AVIARIO_BREVO_API_KEY` y `AVIARIO_EMAIL_FROM`. No subas esos valores a GitHub.
4. El primer arranque crea las tablas vacías. Para crear el primer Superadministrador en Windows, ejecuta `scripts\create-superadmin-render.ps1`; escribe la URI del pooler cuando se solicite (no se mostrará) y luego completa los datos solicitados.

El enlace esperado es `https://aviario-mr-black.onrender.com/` si ese nombre está disponible. En el plan gratuito, Render puede pausar el sitio tras 15 minutos sin visitas y el siguiente acceso puede tardar cerca de un minuto. Supabase Free incluye hasta 500 MB de base de datos y 1 GB de archivos, y puede pausar proyectos inactivos durante una semana. Consulta los límites vigentes de [Render Free](https://render.com/docs/free) y [Supabase Free](https://supabase.com/pricing).

## Publicar en Alwaysdata

Sube únicamente esta carpeta a `~/aviario-mr-black`. En Alwaysdata crea un sitio nuevo de tipo **Python WSGI**, con `wsgi.py` como aplicación y `~/aviario-mr-black` como directorio de trabajo; selecciona Python 3.11 o superior y el entorno virtual `~/aviario-mr-black/.venv`. Instala dependencias con `python -m pip install -r ~/aviario-mr-black/requirements.txt` dentro de ese entorno.

Si el panel de Alwaysdata permite bases de datos para la cuenta, crea una base **MySQL/MariaDB** y un usuario con permisos sobre ella. En la configuración del sitio establece `AVIARIO_DB_ENGINE=mysql`, `AVIARIO_MYSQL_HOST`, `AVIARIO_MYSQL_PORT` (normalmente `3306`), `AVIARIO_MYSQL_DATABASE`, `AVIARIO_MYSQL_USER` y `AVIARIO_MYSQL_PASSWORD` con los valores que muestra el panel. Mantén la contraseña solo como variable privada del sitio. Antes de reiniciar, ejecuta `cd ~/aviario-mr-black && .venv/bin/python -m pip install -r requirements.txt && .venv/bin/python -m flask --app app init-db`; esto crea el esquema vacío en MySQL. SQLite no se importa ni se modifica. Asigna una dirección propia al sitio y activa HTTPS; no reutilices la dirección ni la configuración de EDUTURNOS.

El primer arranque crea el esquema de la base seleccionada y una clave de sesión aleatoria con permisos privados dentro de `data/`. Crea cada cuenta administrativa por SSH con `cd ~/aviario-mr-black && .venv/bin/python -m flask --app app create-superadmin`; el comando valida el máximo de tres Superadministradores activos y solicita una contraseña individual de forma interactiva. No es necesario abrir un registro público para crear una cuenta administrativa.
