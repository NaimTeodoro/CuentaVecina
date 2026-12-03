"""Configura una instalación de CuentaVecina sin sobrescribir datos existentes."""
from pathlib import Path
import getpass
import json
import os
import re
import sys

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / 'config.json'


def main():
    if sys.version_info < (3, 10):
        raise SystemExit('Utiliza Python 3.10 o una versión posterior.')
    if CONFIG.exists():
        config = json.loads(CONFIG.read_text(encoding='utf-8'))
        if not Path(config['db_path']).is_file():
            raise SystemExit('Existe config.json, pero falta su base de datos. Revisa la ruta; no se crearon datos nuevos.')
        print('CuentaVecina ya está configurada. Se conservaron los datos y las contraseñas.')
        print('Dirección: https://' + config['allowed_hosts'][0])
        return
    candidate = Path.home().name if str(Path.home()).startswith('/home/') else ''
    username = input('Tu usuario de PythonAnywhere' + (f' [{candidate}]' if candidate else '') + ': ').strip() or candidate
    if not re.fullmatch(r'[A-Za-z0-9_]{3,40}', username):
        raise SystemExit('Escribe solamente el nombre de usuario de PythonAnywhere, sin correo ni dirección web.')
    print('\nCrea una contraseña para los usuarios de CuentaVecina.')
    print('Esta contraseña es para tu aplicación, no tiene que ser la de PythonAnywhere.')
    password = getpass.getpass('Contraseña de CuentaVecina (mínimo 10 caracteres): ')
    if not 10 <= len(password) <= 256:
        raise SystemExit('La contraseña debe tener entre 10 y 256 caracteres. Ejecuta de nuevo configurar.py.')
    if getpass.getpass('Repite la contraseña de CuentaVecina: ') != password:
        raise SystemExit('Las contraseñas no coinciden. No se modificó la instalación.')
    from seed_presentation import seed_presentation
    database = ROOT / 'data' / 'cuentavecina.sqlite3'
    cases = seed_presentation(database, password)
    config = {'db_path': str(database), 'allowed_hosts': [username.lower() + '.pythonanywhere.com'], 'secure_cookies': True}
    temporary = ROOT / 'config.json.tmp'
    with temporary.open('x', encoding='utf-8') as stream:
        json.dump(config, stream, ensure_ascii=False, indent=2)
    os.chmod(temporary, 0o600)
    os.replace(temporary, CONFIG)
    try:
        os.chmod(database.parent, 0o700)
        os.chmod(database, 0o600)
    except OSError:
        pass
    print('\nCONFIGURACIÓN COMPLETADA')
    print('Dirección: https://' + config['allowed_hosts'][0])
    print('Una sola base de datos: data/cuentavecina.sqlite3')
    print('Usuarios: admin.sistema, encuentro.admin, ana.torres, ana.cuotas, ana.pagada')
    print('Usa la contraseña de CuentaVecina que acabas de crear.')
    print('Ahora configura la aplicación web usando el archivo wsgi.py del proyecto.')


if __name__ == '__main__':
    main()
