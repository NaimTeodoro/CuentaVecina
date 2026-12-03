# CuentaVecina para PythonAnywhere

Aplicación académica web con una sola base SQLite, perfiles de acceso y operaciones persistentes. La carpeta está preparada para el alojamiento gratuito PythonAnywhere mediante WSGI; no utiliza archivos BAT ni requiere instalar paquetes externos.

## Instalación

1. Extraer este proyecto en `/home/Hiteshs/cuentavecina`.
2. Ejecutar `python3.12 configurar.py` dentro de esa carpeta. Elegir una contraseña propia para los usuarios de la aplicación; no es necesario usar la contraseña de PythonAnywhere.
3. Crear una web con **Manual configuration** y Python 3.10 o posterior.
4. Configurar el archivo WSGI del proveedor para importar `application` de este proyecto. Activar HTTPS obligatorio y recargar la web.

La guía detallada es `GUIA_PYTHONANYWHERE.md`.

## Accesos para la presentación

Todos utilizan la contraseña elegida al ejecutar `configurar.py`. Esa contraseña no se publica en la pantalla de acceso.

| Usuario | Perfil y recorrido |
|---|---|
| admin.sistema | Administrar tiendas y crear accesos de comerciantes. |
| encuentro.admin | Administrar Bodega El Encuentro, productos, clientes, compras y pagos. |
| ana.torres | Consultar la cuenta del caso A: compra de S/100 pendiente. |
| ana.cuotas | Consultar la cuenta reservada para el caso B de tres cuotas. |
| ana.pagada | Consultar una cuenta con el pago ya registrado. |

El comerciante puede elegir **Ayuda → Casos de prueba**. Cambiar de caso selecciona otra cuenta de la misma tienda y base de datos; no reinicia, borra ni vuelve a registrar operaciones. Los nombres repetidos son datos de demostración; cada cuenta tiene su propio usuario.

Caso A: S/100 de capital, S/0.73 de interés, vencimiento 26/09/2026. Pago al 01/10/2026: S/101.23 con S/0.50 de mora. La referencia REC-0001 está disponible para ese pago.

Caso B: la cuenta empieza sin compras. Seleccionar el caso de cuotas carga el ejemplo de tres canastas de S/100, compra 15/09/2026, tres cuotas. Capital con gracia S/302.19; cuotas 104.78, 104.78 y 104.79. Confirmar una sola vez.

Caso pagado: otra cuenta tiene una compra de S/100 y pago de S/101.23, referencia REC-0001-PAGADO para evitar duplicar recibos dentro del negocio.

## Persistencia y respaldo

La base se crea en `data/cuentavecina.sqlite3`. Volver a ejecutar la configuración no borra datos ni cambia contraseñas. Los nuevos registros creados por el profesor se guardan en esa misma base. `config.json` contiene la ruta de la base y el dominio permitido; no contiene contraseñas.

La copia local de Windows que utilizaste antes no se modifica. Este paquete crea datos de presentación nuevos en el alojamiento; los pagos que hiciste en tu computadora no se transfieren automáticamente.

## Código

- `app.py`: reglas de acceso, validación y operaciones de la API.
- `finance.py`: motor financiero con Decimal, tasas, gracia, cuotas y mora.
- `hosting.py`: adaptación WSGI, cabeceras y sesiones para HTTPS.
- `wsgi.py`: entrada del alojamiento.
- `seed_presentation.py`: creación de ejemplos independientes en una base.
- `configurar.py`: configuración inicial sin sobrescritura.
- `static/`: HTML, CSS, JavaScript y fuentes locales.

La aplicación registra pagos; no transfiere dinero. La recuperación de contraseña por correo no está conectada a un servicio de correo. Las altas de nuevos usuarios requieren cambiar su clave inicial. Los cortes se generan cuando se consulta el sistema, sin necesitar tareas programadas de pago.

El proyecto se desarrolló con asistencia de IA. El enunciado del curso requiere explicar las herramientas, las solicitudes, las correcciones y la contribución de cada integrante.
