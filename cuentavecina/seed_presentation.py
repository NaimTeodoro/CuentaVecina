"""Prepara los tres casos de presentación en una sola base SQLite privada.

``seed_presentation(ruta, password)`` devuelve los casos para el selector de la
interfaz. Solo crea datos cuando la ruta no existe. Una base de presentación ya
existente se conserva, incluidas sus contraseñas y operaciones posteriores.
"""

import json
import os
from pathlib import Path
import sqlite3
import tempfile

import app


SCENARIO = 'presentacion'
_CASE_NAMES = {
    'single': 'Pago único',
    'installments': 'Compra en cuotas',
    'paid': 'Cuenta pagada',
}
_EXISTING_ERROR = (
    'La ruta ya contiene otra base o una presentación incompleta. '
    'Elige una ruta nueva; no se modificó ningún dato.'
)


def _existing_cases(db_path):
    """Consulta sin migrar ni escribir una base que ya está en la ruta."""
    if not db_path.exists():
        if db_path.is_symlink():
            raise ValueError(_EXISTING_ERROR)
        return None
    if not db_path.is_file():
        raise ValueError(_EXISTING_ERROR)
    conn = None
    try:
        conn = sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)
        scenario = conn.execute(
            "SELECT value FROM app_meta WHERE key='scenario'"
        ).fetchone()
        if not scenario or scenario[0] != SCENARIO:
            raise ValueError(_EXISTING_ERROR)
        row = conn.execute(
            "SELECT value FROM app_meta WHERE key='demo_cases'"
        ).fetchone()
        cases = json.loads(row[0]) if row else None
        if not isinstance(cases, list) or len(cases) != 3:
            raise ValueError(_EXISTING_ERROR)
        ids = set()
        kinds = set()
        for case in cases:
            if not isinstance(case, dict):
                raise ValueError(_EXISTING_ERROR)
            account_id, kind = case.get('account_id'), case.get('kind')
            if (type(account_id) is not int or account_id <= 0
                    or not isinstance(kind, str) or kind not in _CASE_NAMES
                    or case.get('label') != _CASE_NAMES[kind]
                    or not conn.execute(
                        'SELECT 1 FROM accounts WHERE id=?', (account_id,)
                    ).fetchone()):
                raise ValueError(_EXISTING_ERROR)
            ids.add(account_id)
            kinds.add(kind)
        if len(ids) != 3 or kinds != set(_CASE_NAMES):
            raise ValueError(_EXISTING_ERROR)
        return cases
    except (sqlite3.DatabaseError, json.JSONDecodeError, TypeError) as exc:
        raise ValueError(_EXISTING_ERROR) from exc
    finally:
        if conn is not None:
            conn.close()


def _build_database(db_path, password):
    app.initialize_db(
        db_path, 'pago-unico', password=password, journal_mode='DELETE'
    )
    conn = app.connect(db_path)
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            manager = conn.execute(
                "SELECT * FROM users WHERE username='encuentro.admin'"
            ).fetchone()
            original = conn.execute(
                '''SELECT a.* FROM accounts a JOIN users u
                   ON u.id=a.client_user_id WHERE u.username='ana.torres' '''
            ).fetchone()
            product = conn.execute(
                "SELECT id FROM products WHERE store_id=? AND code='PROD-001'",
                (original['store_id'],),
            ).fetchone()
            account_ids = {'single': original['id']}
            for kind, alias, document in (
                ('installments', 'ana.cuotas', '00000001'),
                ('paid', 'ana.pagada', '00000002'),
            ):
                values = dict(original)
                values.update(
                    username=alias, email=alias + '@example.test',
                    client_name='Ana Torres', document=document,
                    password=password,
                )
                created = app.Handler.create_account(None, conn, manager, values)
                account_ids[kind] = created['id']
                # Son accesos de demostración ya activados, igual que Ana original.
                conn.execute(
                    '''UPDATE users SET must_change_password=0 WHERE id=
                       (SELECT client_user_id FROM accounts WHERE id=?)''',
                    (created['id'],),
                )

            paid_id = account_ids['paid']
            app.record_purchase(conn, manager, {
                'account_id': paid_id, 'bought_at': '2026-09-15T10:00:00',
                'mode': 'AL_CORTE',
                'items': [{'product_id': product['id'], 'quantity': '1'}],
            })
            app.materialize_cutoffs(conn, '2026-09-20T23:59:59', paid_id)
            app.Handler.pay(None, conn, manager, {
                'account_id': paid_id, 'paid_at': '2026-10-01',
                'amount': '101.23', 'method': 'EFECTIVO',
                'reference': 'REC-0001-PAGADO',
            })
            cases = [
                {'account_id': account_ids[kind], 'label': label, 'kind': kind}
                for kind, label in _CASE_NAMES.items()
            ]
            conn.execute(
                "UPDATE app_meta SET value=? WHERE key='scenario'", (SCENARIO,)
            )
            conn.execute(
                'INSERT INTO app_meta(key,value) VALUES(?,?)',
                ('demo_cases', app.js(cases)),
            )
            app.audit(conn, manager['id'], 'CREAR_PRESENTACION', 'sistema', {
                'cases': cases,
                'nota': 'Tres cuentas ficticias independientes en una sola tienda.',
            })
        return cases
    finally:
        conn.close()


def seed_presentation(db_path, password):
    """Crea la presentación una sola vez, sin imprimir ni restablecer claves.

    Una ruta ocupada por otra base se rechaza antes de ejecutar migraciones.
    La construcción ocurre en un archivo temporal de la misma carpeta; solo se
    publica cuando los tres casos están completos. Una creación concurrente
    tampoco puede reemplazar una base que haya aparecido en la ruta.
    """
    destination = Path(db_path).expanduser().absolute()
    cases = _existing_cases(destination)
    if cases is not None:
        return cases
    app.password_field({'password': password})
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix='.cuentavecina-seed-', dir=destination.parent
    ) as directory:
        temporary = Path(directory) / 'presentacion.sqlite3'
        cases = _build_database(temporary, password)
        os.chmod(temporary, 0o600)
        try:
            # El enlace es atómico y falla si ya existe el destino; no sobrescribe.
            os.link(temporary, destination)
        except FileExistsError:
            existing = _existing_cases(destination)
            if existing is None:
                raise ValueError(_EXISTING_ERROR)
            return existing
    return cases
