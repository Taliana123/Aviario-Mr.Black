# Aviario Mr. Black

Aplicación independiente para gestionar inventario de aves, clientes, solicitudes, ventas, usuarios y actividad. Está separada del código de EDUTURNOS y usa una base SQLite propia en `data/aviario.sqlite3`.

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

Solo hay dos roles: `superadmin` y `usuario`. El Superadministrador administra las cuentas y permisos; cada usuario solo entra a módulos autorizados. Las rutas vuelven a validar los permisos en el servidor. Contraseñas con hash Werkzeug, formularios POST con token CSRF, cookies de sesión HTTPOnly y bitácora de acciones.

La ficha de aves usa código, nombre, especie, foto principal, sexo, edad, fecha de nacimiento, descripción, características, cuidados, precio, disponibilidad y fecha de registro. Los campos de procedencia y nombre científico no están implementados.

## Base de datos

La aplicación crea el esquema si falta. No apunta ni migra la base de EDUTURNOS. Para respaldar, detén el servicio y copia `data/aviario.sqlite3`.

## Publicar en Alwaysdata

Sube únicamente esta carpeta a `~/aviario-mr-black`. En Alwaysdata crea un sitio nuevo de tipo **Python WSGI**, con `wsgi.py` como aplicación y `~/aviario-mr-black` como directorio de trabajo; selecciona Python 3.11 o superior y el entorno virtual `~/aviario-mr-black/.venv`. Instala dependencias con `python -m pip install -r ~/aviario-mr-black/requirements.txt` dentro de ese entorno. Asigna una dirección propia al nuevo sitio en el panel y activa HTTPS. No reutilices la dirección ni la configuración del sitio de EDUTURNOS.

El primer arranque crea el esquema SQLite y una clave de sesión aleatoria con permisos privados dentro de `data/`. Crea la cuenta inicial por SSH con `cd ~/aviario-mr-black && .venv/bin/python -m flask --app app create-superadmin`; este comando solo inserta esa primera cuenta y no requiere abrir un registro público.
