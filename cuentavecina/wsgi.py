"""Punto de entrada WSGI para PythonAnywhere. No inicia un servidor local."""
import json
from pathlib import Path
from hosting import create_application

ROOT = Path(__file__).resolve().parent
path = ROOT / 'config.json'
if not path.is_file():
    raise RuntimeError('Primero ejecuta python3 configurar.py en la carpeta de CuentaVecina.')
config = json.loads(path.read_text(encoding='utf-8'))
application = create_application(
    db_path=config['db_path'],
    allowed_hosts=config['allowed_hosts'],
    secure_cookies=config.get('secure_cookies', True),
    scenario='presentacion',
)
