# Publicar CuentaVecina en PythonAnywhere

Esta guía prepara una demostración con datos ficticios en tu cuenta gratuita Beginner. Al completar los pasos, podrás abrir CuentaVecina en `https://hiteshs.pythonanywhere.com`. Las rutas y los comandos ya están preparados para tu usuario **Hiteshs**.

## 1. Subir y abrir el proyecto

Entra en [www.pythonanywhere.com](https://www.pythonanywhere.com/). Abre **Files**, sitúate en `/home/Hiteshs` y sube **CuentaVecina_PythonAnywhere.zip** con **Upload a file**. **Sube el ZIP tal cual: no lo extraigas en tu computadora.** Lo descomprimirás en PythonAnywhere con el siguiente comando.

Abre **Consoles → Bash**. Copia estas líneas y pulsa Enter:

```bash
cd /home/Hiteshs
unzip CuentaVecina_PythonAnywhere.zip
cd /home/Hiteshs/cuentavecina
python3.12 configurar.py
```

El ZIP crea la carpeta `cuentavecina`. Si Python 3.12 no está disponible, utiliza `python3.10 configurar.py` y selecciona también **Python 3.10** en el paso 2. El proyecto requiere Python 3.10 o posterior.

Cuando el programa pregunte:

- **Usuario de PythonAnywhere:** pulsa Enter si aparece `[Hiteshs]`; de lo contrario, escribe `Hiteshs`. Es el nombre de cuenta, sin correo ni dirección web.
- **Contraseña de CuentaVecina:** crea una de al menos 10 caracteres y repítela. Al escribirla no aparecen letras ni asteriscos; es normal. Es la contraseña de la aplicación, independiente de tu acceso a PythonAnywhere.

Continúa cuando veas **CONFIGURACIÓN COMPLETADA**. Se habrán creado `config.json` y una sola base de datos, `data/cuentavecina.sqlite3`, con los tres casos de demostración. Ejecutar otra vez el configurador conserva los datos y contraseñas existentes.

## 2. Crear la aplicación web

Abre **Web → Add a new web app → Next**. Elige **Manual configuration** y **Python 3.12**, o **Python 3.10** si utilizaste esa versión arriba. Completa el asistente.

En **Code**, coloca estos valores:

| Campo | Valor |
|---|---|
| Source code | `/home/Hiteshs/cuentavecina` |
| Working directory | `/home/Hiteshs/cuentavecina` |
| Virtualenv | Dejar vacío |

CuentaVecina incluye su aplicación WSGI y utiliza la biblioteca estándar de Python; esta instalación no necesita instalar paquetes adicionales.

## 3. Conectar el archivo WSGI

En esa misma página, pulsa el enlace **WSGI configuration file**. Abre un archivo parecido a `/var/www/hiteshs_pythonanywhere_com_wsgi.py`.

Borra el contenido de la plantilla y pega estas tres líneas tal como están:

```python
import sys
sys.path.insert(0, "/home/Hiteshs/cuentavecina")
from wsgi import application
```

Pulsa **Save**. Estas líneas importan el `wsgi.py` incluido dentro de `cuentavecina`; son dos archivos distintos. La web se ejecutará mediante **Web**, sin dejar un servidor abierto en la consola.

Deja **Static files** sin nuevas entradas: la aplicación ya sirve sus recursos. Así `config.json` y `data/` permanecen fuera de las rutas públicas.

## 4. Activar HTTPS y abrir CuentaVecina

Vuelve a **Web**, baja a **Security** y activa **Force HTTPS**. Después pulsa el botón verde **Reload hiteshs.pythonanywhere.com**, situado arriba.

Abre `https://hiteshs.pythonanywhere.com`. Ese dominio incluye certificado HTTPS. La aplicación utiliza cookies de sesión seguras, por lo que debes entrar con `https://`.

## 5. Iniciar sesión y probar los tres perfiles

Usa la contraseña que creaste en el paso 1:

| Usuario de CuentaVecina | Perfil |
|---|---|
| `admin.sistema` | Administrador del sistema |
| `encuentro.admin` | Administrador de tienda |
| `ana.torres` | Cliente del primer caso |
| `ana.cuotas` | Cliente del caso de cuotas |
| `ana.pagada` | Cliente del caso pagado |

Entra primero con `encuentro.admin`, revisa los clientes y sus operaciones. Cierra sesión para probar los otros perfiles. Los cambios se guardan en la misma base de datos; no necesitas reinstalar para cambiar de caso. Utiliza únicamente datos ficticios para esta presentación.

## 6. Mantener la dirección activa

El plan gratuito actual permite una aplicación web con un worker y tiene caducidad mensual. Antes de la fecha indicada, entra en **Web → Best before date** y pulsa **Run until 1 month from today**. Revisa esa fecha antes de la exposición.

## Si aparece un error

| Problema | Qué revisar |
|---|---|
| `python3.12: command not found` | Utiliza Python 3.10 tanto en la consola como al crear la web. |
| No encuentra el ZIP o la carpeta | Comprueba en **Files** el nombre exacto del archivo y que se subió a `/home/Hiteshs`. |
| `No module named ...` o página de error | Abre **Web → Log files → Error log**. Comprueba la ruta del paso 3 y que `wsgi.py`, `hosting.py` y `seed_presentation.py` estén en `cuentavecina`. |
| El error pide ejecutar `configurar.py` | Regresa a Bash, ejecuta el comando del paso 1 dentro de `/home/Hiteshs/cuentavecina` y luego pulsa **Reload**. |
| El inicio de sesión no se mantiene | Abre la dirección con `https://`, comprueba **Force HTTPS** y vuelve a pulsar **Reload**. |

## Nota para el equipo

El despliegue configura la base SQLite con `journal_mode=DELETE`. PythonAnywhere utiliza almacenamiento en red y SQLite documenta que WAL no funciona sobre ese tipo de sistema de archivos. Esta configuración es para la demostración académica; PythonAnywhere no recomienda SQLite para una aplicación de producción. No hay que crear una base MySQL: las nuevas cuentas gratuitas ya no incluyen ese servicio.

## Fuentes oficiales

Consultadas el 3 de diciembre de 2026:

- [Subir archivos y descomprimir ZIP](https://help.pythonanywhere.com/pages/UploadingAndDownloadingFiles/).
- [Crear una aplicación web con configuración manual](https://help.pythonanywhere.com/pages/WebAppBasics/).
- [Versiones de Python disponibles según la imagen del sistema](https://help.pythonanywhere.com/pages/PythonVersions/).
- [Certificado HTTPS incluido para el dominio de PythonAnywhere](https://help.pythonanywhere.com/pages/HTTPSSetup/) y [activar Force HTTPS](https://help.pythonanywhere.com/pages/ForcingHTTPS/).
- [Límites actuales de las cuentas gratuitas](https://help.pythonanywhere.com/pages/FreeAccountsFeatures/) y [caducidad de las aplicaciones](https://blog.pythonanywhere.com/129/).
- [Bases de datos disponibles](https://help.pythonanywhere.com/pages/KindsOfDatabases/) y [limitaciones de SQLite en PythonAnywhere](https://help.pythonanywhere.com/pages/MySiteIsSlow/).
- [SQLite: WAL, sistemas de archivos en red y modo DELETE](https://www.sqlite.org/wal.html).
