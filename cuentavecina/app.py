"""CuentaVecina: servidor académico local con biblioteca estándar y SQLite.

Ejecutar: python app.py
No está diseñado para ser expuesto directamente a Internet.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import hmac
import io
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time as monotonic_time
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
try:
    from zoneinfo import ZoneInfo
    LIMA = ZoneInfo('America/Lima')
except Exception:
    LIMA = timezone(timedelta(hours=-5))

from finance import effective_rate, days360, purchase_plan, money, PERIODS

ROOT = Path(__file__).resolve().parent
COOKIE = 'cv_session'
PASSWORD_ITERATIONS = 210_000
SESSION_HOURS = 8
MAX_BODY = 7 * 1024 * 1024
DEMO_PASSWORD = 'CuentaVecina2026!'
# PNG transparente de 1 píxel; el frontend ofrece un contenedor visual accesible.
DEMO_IMAGE = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a5qUAAAAASUVORK5CYII='
SCENARIOS = ('pago-unico', 'cuotas', 'pagado')
FINANCIAL_FIELDS = ('currency','credit_limit','max_months','rate_type','rate_value','rate_period','rate_cap','mora_type','mora_value','mora_period','mora_cap','cutoff_day','cutoff_time','payment_day')


class APIError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


def now_lima():
    return datetime.now(LIMA).replace(tzinfo=None)


def today_lima():
    return now_lima().date()


def js(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=str)


def dec(value, field='El importe', minimum=None, maximum=None):
    if isinstance(value, bool) or value is None:
        raise APIError(f'{field}: ingresa un número válido.')
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise APIError(f'{field}: ingresa un número válido.')
    if not result.is_finite() or result.adjusted() > 12:
        raise APIError(f'{field}: el valor está fuera del rango admitido.')
    if minimum is not None and result < Decimal(str(minimum)):
        raise APIError(f'{field}: el valor mínimo es {minimum}.')
    if maximum is not None and result > Decimal(str(maximum)):
        raise APIError(f'{field}: el valor máximo es {maximum}.')
    return result


def amount(value):
    return format(Decimal(str(money(Decimal(str(value))))), '.2f')


def integer(value, field, minimum, maximum):
    n = dec(value, field, minimum, maximum)
    if n != n.to_integral_value():
        raise APIError(f'{field}: ingresa un número entero.')
    return int(n)


def flag(value, field='El estado'):
    if value not in (0, 1, False, True) or isinstance(value, str):
        raise APIError(f'{field}: selecciona activo o inactivo.')
    return int(value)


def text_field(data, key, label, required=True, maxlen=200):
    val = data.get(key, '')
    if not isinstance(val, str):
        raise APIError(f'{label}: ingresa texto válido.')
    val = val.strip()
    if (required and not val) or len(val) > maxlen or any(ord(c) < 32 for c in val):
        raise APIError(f'{label}: es obligatorio y debe tener hasta {maxlen} caracteres.' if required else f'{label}: usa hasta {maxlen} caracteres sin saltos de línea.')
    return val


def email_field(data, key='email', label='Correo'):
    val = text_field(data, key, label, maxlen=254).lower()
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', val):
        raise APIError(f'{label}: ingresa un correo válido.')
    return val


def password_field(data, key='password'):
    val = data.get(key)
    if not isinstance(val, str) or not 10 <= len(val) <= 256:
        raise APIError('La contraseña debe tener entre 10 y 256 caracteres.')
    return val


def password_hash(password):
    salt = secrets.token_hex(16)
    hashed = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), PASSWORD_ITERATIONS).hex()
    return f'pbkdf2_sha256${PASSWORD_ITERATIONS}${salt}${hashed}'


def password_ok(password, encoded):
    try:
        name, rounds, salt, expected = encoded.split('$')
        if name != 'pbkdf2_sha256':
            return False
        actual = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), int(rounds)).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, AttributeError):
        return False


def iso_date(value, label='Fecha'):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise APIError(f'{label}: usa el formato AAAA-MM-DD.')
    try:
        result = date.fromisoformat(value)
    except ValueError:
        raise APIError(f'{label}: la fecha no existe.')
    if not 2000 <= result.year <= 2100:
        raise APIError(f'{label}: usa un año entre 2000 y 2100.')
    return result


def purchase_datetime(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?', value):
        raise APIError('Fecha de compra: usa fecha y hora local de Lima, sin zona horaria.')
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        raise APIError('Fecha de compra: la fecha u hora no existe.')
    iso_date(result.date().isoformat(), 'Fecha de compra')
    if result > now_lima():
        raise APIError('No se pueden registrar compras con fecha futura.')
    return result.isoformat(timespec='seconds')


def financial_values(data, previous=None):
    merged = dict(previous or {})
    merged.update({key: data[key] for key in FINANCIAL_FIELDS if key in data})
    out = {}
    if merged.get('currency') not in ('PEN', 'USD'):
        raise APIError('Moneda: selecciona soles (PEN) o dólares (USD).')
    out['currency'] = merged['currency']
    out['credit_limit'] = amount(dec(merged.get('credit_limit'), 'Límite de crédito', '0.01', '999999999.99'))
    out['max_months'] = integer(merged.get('max_months'), 'Máximo de meses', 1, 36)
    for prefix, label in [('rate','Tasa compensatoria'),('mora','Tasa moratoria')]:
        typ = merged.get(prefix+'_type')
        if typ not in ('EFECTIVA','NOMINAL'):
            raise APIError(f'{label}: selecciona efectiva o nominal.')
        value = dec(merged.get(prefix+'_value'), label, 0, 10)
        period = integer(merged.get(prefix+'_period'), f'{label}: período en días', 1, 360)
        if period not in PERIODS:
            raise APIError(f'{label}: selecciona un período de 1, 30, 60, 90, 180 o 360 días.')
        cap = integer(merged.get(prefix+'_cap'), f'{label}: capitalización en días', 1, 360) if typ == 'NOMINAL' else None
        out.update({prefix+'_type':typ, prefix+'_value':str(value), prefix+'_period':period, prefix+'_cap':cap})
        try:
            effective_rate(typ, value, period, cap, 30)
        except (ValueError, ArithmeticError) as exc:
            raise APIError(f'{label}: revisa el período y la capitalización. {exc}')
    out['cutoff_day'] = integer(merged.get('cutoff_day'), 'Día de corte', 1, 28)
    out['payment_day'] = integer(merged.get('payment_day'), 'Día de pago', 1, 28)
    if out['payment_day'] <= out['cutoff_day']:
        raise APIError('En esta versión el día de pago debe ser posterior al día de corte, ambos entre 1 y 28.')
    cutoff_time = merged.get('cutoff_time', '23:59:59')
    if not isinstance(cutoff_time, str) or not re.fullmatch(r'\d{2}:\d{2}(?::\d{2})?',cutoff_time):
        raise APIError('Hora de corte: usa HH:MM o HH:MM:SS.')
    try:
        out['cutoff_time'] = time.fromisoformat(cutoff_time).isoformat()
    except ValueError:
        raise APIError('Hora de corte: la hora no existe.')
    return out


def connect(db_path):
    conn = sqlite3.connect(str(db_path), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA busy_timeout=20000')
    return conn


SCHEMA = '''
CREATE TABLE IF NOT EXISTS stores (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, activity TEXT NOT NULL, address TEXT NOT NULL,
 ruc TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), admin_user_id INTEGER REFERENCES users(id));
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, email TEXT NOT NULL COLLATE NOCASE UNIQUE, username TEXT COLLATE NOCASE, name TEXT NOT NULL,
 password_hash TEXT NOT NULL, must_change_password INTEGER NOT NULL DEFAULT 0 CHECK(must_change_password IN (0,1)), role TEXT NOT NULL CHECK(role IN ('ADMIN_SISTEMA','ADMIN_TIENDA','CLIENTE')),
 store_id INTEGER REFERENCES stores(id), active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)));
CREATE TABLE IF NOT EXISTS sessions (
 token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), csrf TEXT NOT NULL,
 expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS products (
 id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL REFERENCES stores(id), name TEXT NOT NULL,
 kind TEXT NOT NULL, code TEXT NOT NULL DEFAULT '', description TEXT NOT NULL, brand TEXT NOT NULL, supplier TEXT NOT NULL,
 unit TEXT NOT NULL, currency TEXT NOT NULL, cash_price TEXT NOT NULL, credit_price TEXT NOT NULL,
 image TEXT NOT NULL, allow_single INTEGER NOT NULL, allow_installments INTEGER NOT NULL,
 active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS accounts (
 id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL REFERENCES stores(id), client_user_id INTEGER NOT NULL REFERENCES users(id),
 client_name TEXT NOT NULL, email TEXT NOT NULL, document TEXT NOT NULL, document_type TEXT NOT NULL DEFAULT 'DNI', address TEXT NOT NULL, district TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL,
 currency TEXT NOT NULL, credit_limit TEXT NOT NULL, max_months INTEGER NOT NULL,
 rate_type TEXT NOT NULL, rate_value TEXT NOT NULL, rate_period INTEGER NOT NULL, rate_cap INTEGER,
 mora_type TEXT NOT NULL, mora_value TEXT NOT NULL, mora_period INTEGER NOT NULL, mora_cap INTEGER,
 cutoff_day INTEGER NOT NULL, cutoff_time TEXT NOT NULL, payment_day INTEGER NOT NULL,
 active INTEGER NOT NULL DEFAULT 1, conditions_version INTEGER NOT NULL DEFAULT 1,
 UNIQUE(store_id, client_user_id, currency));
CREATE TABLE IF NOT EXISTS purchases (
 id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id), store_id INTEGER NOT NULL REFERENCES stores(id),
 bought_at TEXT NOT NULL, mode TEXT NOT NULL, capital TEXT NOT NULL, financed_capital TEXT NOT NULL,
 base_payment_date TEXT NOT NULL, cutoff_at TEXT NOT NULL, conditions_snapshot TEXT NOT NULL, items TEXT NOT NULL,
 grace_days INTEGER NOT NULL DEFAULT 0, grace_interest TEXT NOT NULL DEFAULT '0.00', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS obligations (
 id INTEGER PRIMARY KEY, purchase_id INTEGER NOT NULL REFERENCES purchases(id), account_id INTEGER NOT NULL REFERENCES accounts(id),
 store_id INTEGER NOT NULL REFERENCES stores(id), number INTEGER NOT NULL, due_date TEXT NOT NULL,
 opening TEXT NOT NULL, interest TEXT NOT NULL, amortization TEXT NOT NULL, payment TEXT NOT NULL, closing TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'PENDIENTE' CHECK(status IN ('PENDIENTE','PAGADA')), UNIQUE(purchase_id, number));
CREATE TABLE IF NOT EXISTS payments (
 id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id), store_id INTEGER NOT NULL REFERENCES stores(id),
 paid_at TEXT NOT NULL, amount TEXT NOT NULL, method TEXT NOT NULL, reference TEXT NOT NULL DEFAULT '',
 allocation TEXT NOT NULL, created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS payments_reference ON payments(store_id,reference) WHERE reference<>'';
CREATE TABLE IF NOT EXISTS payment_allocations (
 id INTEGER PRIMARY KEY, payment_id INTEGER NOT NULL REFERENCES payments(id), obligation_id INTEGER NOT NULL REFERENCES obligations(id),
 mora TEXT NOT NULL, interest TEXT NOT NULL, capital TEXT NOT NULL, total TEXT NOT NULL, UNIQUE(obligation_id));
CREATE TABLE IF NOT EXISTS cutoff_snapshots (
 id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id), cutoff_at TEXT NOT NULL,
 payload TEXT NOT NULL, generated_at TEXT NOT NULL, UNIQUE(account_id,cutoff_at));
CREATE TABLE IF NOT EXISTS audit_log (
 id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id), action TEXT NOT NULL, target TEXT NOT NULL,
 detail TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS accounts_scope ON accounts(store_id,client_user_id);
CREATE INDEX IF NOT EXISTS obligations_account_status ON obligations(account_id,status,due_date);
CREATE INDEX IF NOT EXISTS purchases_account ON purchases(account_id,bought_at);
'''


def insert_record(conn, table, values):
    keys = list(values)
    sql = f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})"
    return conn.execute(sql, [values[k] for k in keys]).lastrowid


def audit(conn, user_id, action, target, detail=None):
    insert_record(conn, 'audit_log', {'user_id':user_id,'action':action,'target':str(target),'detail':js(detail or {}),'created_at':now_lima().isoformat(timespec='seconds')})


def username_value(conn, value, email, exclude_id=None):
    if value is not None and str(value).strip():
        name = str(value).strip().lower()
        if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{2,79}',name):
            raise APIError('Usuario: usa entre 3 y 80 letras, números, puntos, guiones o guiones bajos.')
        row = conn.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
        if row and row['id'] != exclude_id:
            raise APIError('Ese nombre de usuario ya existe. Elige otro.')
        return name
    base = re.sub(r'[^a-z0-9._-]','',email.split('@')[0].lower())[:65] or 'usuario'
    if len(base)<3:
        base = 'usuario.'+base
    name, counter = base, 1
    while True:
        row = conn.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
        if not row or row['id']==exclude_id:
            return name
        counter += 1
        name = f'{base}.{counter}'


def migrate_schema(conn):
    additions = {
        'users': [('username','TEXT COLLATE NOCASE'),('must_change_password','INTEGER NOT NULL DEFAULT 0')],
        'stores': [('phone',"TEXT NOT NULL DEFAULT ''")],
        'products': [('code',"TEXT NOT NULL DEFAULT ''")],
        'accounts': [('document_type',"TEXT NOT NULL DEFAULT 'DNI'"),('district',"TEXT NOT NULL DEFAULT ''")],
        'purchases': [('cutoff_at',"TEXT NOT NULL DEFAULT ''")]
    }
    for table, columns in additions.items():
        current = {row['name'] for row in conn.execute(f'PRAGMA table_info({table})')}
        for name,kind in columns:
            if name not in current:
                conn.execute(f'ALTER TABLE {table} ADD COLUMN {name} {kind}')
    for user in conn.execute("SELECT * FROM users WHERE username IS NULL OR username='' ORDER BY id").fetchall():
        alias = username_value(conn,None,user['email'],user['id'])
        conn.execute('UPDATE users SET username=? WHERE id=?',(alias,user['id']))
    for product in conn.execute("SELECT * FROM products WHERE code='' ORDER BY id").fetchall():
        code = f"PROD-{product['id']:03d}"
        while conn.execute('SELECT 1 FROM products WHERE store_id=? AND code=?',(product['store_id'],code)).fetchone():
            code += '-M'
        conn.execute('UPDATE products SET code=? WHERE id=?',(code,product['id']))
    conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS users_username ON users(username COLLATE NOCASE) WHERE username IS NOT NULL')
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS products_code ON products(store_id,code COLLATE NOCASE) WHERE code<>''")
    for purchase in conn.execute("SELECT * FROM purchases WHERE cutoff_at=''").fetchall():
        conditions=json.loads(purchase['conditions_snapshot'])
        count=conn.execute('SELECT COUNT(*) FROM obligations WHERE purchase_id=?',(purchase['id'],)).fetchone()[0]
        plan=purchase_plan(Decimal(purchase['capital']),purchase['bought_at'],conditions,purchase['mode'],count)
        conn.execute('UPDATE purchases SET cutoff_at=? WHERE id=?',(plan['cutoff_at'],purchase['id']))


def initialize_db(db_path, scenario=None, password=None, journal_mode='WAL'):
    if scenario is not None and scenario not in SCENARIOS:
        raise ValueError('Escenario no válido.')
    journal_mode=str(journal_mode).upper()
    if journal_mode not in ('WAL','DELETE'):
        raise ValueError('El modo de diario debe ser WAL o DELETE.')
    if password is not None:
        password_field({'password':password})
    db_path=Path(db_path)
    db_path.parent.mkdir(parents=True,exist_ok=True)
    conn=connect(db_path)
    try:
        conn.execute('PRAGMA journal_mode='+journal_mode)
        conn.executescript(SCHEMA)
        migrate_schema(conn)
        conn.commit()
        existing=conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]
        saved=conn.execute("SELECT value FROM app_meta WHERE key='scenario'").fetchone()
        if existing:
            if scenario is not None and (not saved or saved['value']!=scenario):
                raise ValueError('Esta base ya contiene otro escenario o datos anteriores. Usa otra ruta con --db; no se borró ningún dato.')
            return
        conn.execute('BEGIN IMMEDIATE')
        pwd=password_hash(DEMO_PASSWORD if password is None else password)
        system=insert_record(conn,'users',{'email':'admin@cuentavecina.test','username':'admin.sistema','name':'Administrador del sistema','password_hash':pwd,'role':'ADMIN_SISTEMA'})
        if scenario is None:
            samples=[('Bodega La Esquina · Demo','Bodega','Av. Ejemplo 123 · Datos ficticios','tienda@cuentavecina.test','tienda.demo','cliente@cuentavecina.test','cliente.demo','Ana Demo','00000001'),
                ('Servicios Buen Día · Demo','Servicios','Calle Prueba 456 · Datos ficticios','tienda2@cuentavecina.test','tienda2.demo','cliente2@cuentavecina.test','cliente2.demo','Luis Demo','00000002')]
        else:
            samples=[('Bodega El Encuentro','Bodega','Los Olivos, Lima','tienda@example.test','encuentro.admin','ana@example.test','ana.torres','Ana Torres','00000000')]
        for name,activity,address,admin_email,admin_alias,client_email,client_alias,client_name,document in samples:
            sid=insert_record(conn,'stores',{'name':name,'activity':activity,'address':address,'ruc':'','phone':'999 999 999' if scenario else ''})
            uid=insert_record(conn,'users',{'email':admin_email,'username':admin_alias,'name':'Luis Ramírez' if scenario else f'Administrador de {name}','password_hash':pwd,'role':'ADMIN_TIENDA','store_id':sid})
            conn.execute('UPDATE stores SET admin_user_id=? WHERE id=?',(uid,sid))
            cid=insert_record(conn,'users',{'email':client_email,'username':client_alias,'name':client_name,'password_hash':pwd,'role':'CLIENTE'})
            fields={'store_id':sid,'client_user_id':cid,'client_name':client_name,'email':client_email,'document':document,'document_type':'DNI','address':'Av. Vecinal 100' if scenario else 'Dirección ficticia','district':'Los Olivos, Lima' if scenario else '', 'phone':'999 999 999' if scenario else '000000000','currency':'PEN','credit_limit':'500.00' if scenario else '2000.00','max_months':3 if scenario else 12,'rate_type':'EFECTIVA','rate_value':'0.02','rate_period':30,'rate_cap':None,'mora_type':'EFECTIVA','mora_value':'0.03' if scenario else '0.01','mora_period':30,'mora_cap':None,'cutoff_day':20,'cutoff_time':'23:59:59','payment_day':26}
            aid=insert_record(conn,'accounts',fields)
            products=[('Canasta de abarrotes','PRODUCTO','Unidad','95.00','100.00')] if scenario else ([('Arroz familiar','PRODUCTO','kg','6.00','6.50'),('Canasta de víveres','PRODUCTO','unidad','95.00','100.00')] if sid==1 else [('Corte de cabello','SERVICIO','servicio','25.00','27.00'),('Servicio de mantenimiento','SERVICIO','servicio','140.00','150.00')])
            for number,(pname,kind,unit,cash,credit) in enumerate(products,1):
                pid=insert_record(conn,'products',{'store_id':sid,'code':f'PROD-{number:03d}','name':pname,'kind':kind,'description':'Canasta de productos básicos para el hogar.' if scenario else 'Producto o servicio ficticio para demostración académica.','brand':'Varias' if scenario else 'Demo','supplier':'No aplica' if scenario else 'Proveedor ficticio','unit':unit,'currency':'PEN','cash_price':cash,'credit_price':credit,'image':DEMO_IMAGE,'allow_single':1,'allow_installments':1})
            if scenario in ('pago-unico','pagado'):
                user=conn.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
                record_purchase(conn,user,{'account_id':aid,'bought_at':'2026-09-15T10:00:00','mode':'AL_CORTE','items':[{'product_id':pid,'quantity':'1'}]})
                materialize_cutoffs(conn,'2026-09-20T23:59:59',aid)
                if scenario=='pagado':
                    Handler.pay(None,conn,user,{'account_id':aid,'paid_at':'2026-10-01','amount':'101.23','method':'EFECTIVO','reference':'REC-0001'})
        conn.execute('INSERT INTO app_meta(key,value) VALUES(?,?)',('scenario',scenario or 'baseline'))
        audit(conn,system,'INICIALIZAR_DEMO','sistema',{'scenario':scenario,'nota':'Identidades ficticias; casos financieros independientes.'})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def public_user(row):
    if row is None:
        return None
    return {key:row[key] for key in ('id','email','username','name','role','store_id','must_change_password')}


def principal_pending(conn, account_id):
    vals = conn.execute("SELECT amortization FROM obligations WHERE account_id=? AND status='PENDIENTE'",(account_id,)).fetchall()
    return sum((Decimal(row['amortization']) for row in vals), Decimal('0'))


def account_output(conn, account):
    row = dict(account)
    owner = conn.execute('SELECT username FROM users WHERE id=?',(row['client_user_id'],)).fetchone()
    row['username'] = owner['username'] if owner else None
    pending = principal_pending(conn,row['id'])
    row['principal_pending'], row['available'] = amount(pending), amount(Decimal(row['credit_limit'])-pending)
    return row


def visible_demo_cases(conn,account_ids):
    """Metadatos didácticos: solo casos de cuentas autorizadas en la respuesta."""
    permitted=set(account_ids)
    if not permitted:
        return []
    row=conn.execute("SELECT value FROM app_meta WHERE key='demo_cases'").fetchone()
    if not row:
        return []
    try:
        records=json.loads(row['value'])
    except (ValueError,TypeError):
        return []
    if not isinstance(records,list):
        return []
    out=[]
    for item in records:
        if not isinstance(item,dict) or item.get('account_id') not in permitted or item.get('kind') not in ('single','installments','paid'):
            continue
        out.append({'account_id':item['account_id'],'label':str(item.get('label','Caso de demostración')),'kind':item['kind']})
    return out


def scoped_condition(user, alias='', kind='accounts'):
    a = alias+'.' if alias else ''
    if user['role'] == 'ADMIN_SISTEMA':
        return '1=1', []
    if user['role'] == 'ADMIN_TIENDA':
        return a+'store_id=?', [user['store_id']]
    if kind == 'accounts':
        return a+'client_user_id=?', [user['id']]
    return a+'account_id IN (SELECT id FROM accounts WHERE client_user_id=?)',[user['id']]


def get_account(conn, user, account_id, mutation=False):
    if user['role'] == 'ADMIN_SISTEMA':
        raise APIError('El administrador del sistema gestiona tiendas; no consulta sus datos financieros.',403)
    row = conn.execute('SELECT * FROM accounts WHERE id=?',(account_id,)).fetchone()
    if row is None:
        raise APIError('La cuenta no existe o no tienes acceso a ella.',404)
    if user['role'] == 'ADMIN_TIENDA' and row['store_id'] != user['store_id'] or user['role'] == 'CLIENTE' and row['client_user_id'] != user['id']:
        raise APIError('No tienes permiso para acceder a esta cuenta.',403)
    if mutation:
        require_role(user,'ADMIN_TIENDA')
        if not row['active']:
            raise APIError('La cuenta está inactiva. Actívala antes de registrar movimientos.')
        store = conn.execute('SELECT active FROM stores WHERE id=?',(row['store_id'],)).fetchone()
        if not store or not store['active']:
            raise APIError('La tienda está inactiva.',403)
    return row


def require_role(user, *roles):
    if user['role'] not in roles:
        raise APIError('Tu perfil no tiene permiso para realizar esta operación.',403)


def active_store(conn, user, requested=None):
    require_role(user,'ADMIN_TIENDA')
    sid = user['store_id']
    if requested is not None and integer(requested,'Tienda',1,2**31-1) != sid:
        raise APIError('Solo puedes administrar tu propia tienda.',403)
    store = conn.execute('SELECT * FROM stores WHERE id=?',(sid,)).fetchone()
    if store is None or not store['active']:
        raise APIError('La tienda está inactiva.',403)
    return sid


def purchase_preview(conn, user, data):
    require_role(user,'ADMIN_TIENDA')
    aid = integer(data.get('account_id'),'Cuenta',1,2**31-1)
    acct = get_account(conn,user,aid,True)
    bought_at = purchase_datetime(data.get('bought_at'))
    mode = data.get('mode')
    if mode not in ('AL_CORTE','CUOTAS'):
        raise APIError('Modalidad: selecciona pago al corte o cuotas.')
    months = integer(data.get('months'),'Número de cuotas',1,acct['max_months']) if mode == 'CUOTAS' else None
    items = data.get('items')
    if not isinstance(items,list) or not 1 <= len(items) <= 100:
        raise APIError('La compra debe incluir entre 1 y 100 productos o servicios.')
    snapshots, seen, total = [], set(), Decimal('0')
    for item in items:
        if not isinstance(item,dict):
            raise APIError('El detalle de productos no es válido.')
        pid = integer(item.get('product_id'),'Producto',1,2**31-1)
        if pid in seen:
            raise APIError('Un producto aparece más de una vez. Agrupa su cantidad en una línea.')
        seen.add(pid)
        product = conn.execute('SELECT * FROM products WHERE id=?',(pid,)).fetchone()
        if product is None or product['store_id'] != acct['store_id']:
            raise APIError('Uno de los productos no pertenece a esta tienda.',403)
        if not product['active']:
            raise APIError(f"{product['name']}: el producto está inactivo.")
        if product['currency'] != acct['currency']:
            raise APIError('La moneda del producto debe coincidir con la de la cuenta. No hay conversión automática.')
        if not product['allow_single' if mode == 'AL_CORTE' else 'allow_installments']:
            raise APIError(f"{product['name']}: no admite la modalidad seleccionada.")
        qty = dec(item.get('quantity'),'Cantidad','0.001','1000000')
        if qty.as_tuple().exponent < -3:
            raise APIError('Cantidad: usa como máximo tres decimales.')
        subtotal = Decimal(amount(qty*Decimal(product['credit_price'])))
        if subtotal <= 0:
            raise APIError('El subtotal de cada producto debe ser mayor que cero.')
        total += subtotal
        snapshots.append({'product_id':pid,'name':product['name'],'unit':product['unit'],'quantity':str(qty),'unit_price':product['credit_price'],'cash_price':product['cash_price'],'subtotal':amount(subtotal)})
    conditions = {k:acct[k] for k in FINANCIAL_FIELDS}
    conditions['conditions_version'] = acct['conditions_version']
    try:
        raw = purchase_plan(total,bought_at,conditions,mode,months)
    except (ValueError,ArithmeticError,TypeError) as exc:
        raise APIError(f'No se pudo calcular el plan: {exc}')
    preview = json.loads(js(raw))
    # Saldo de capital pendiente incluye los intereses de gracia capitalizados.
    pending = principal_pending(conn,aid)
    financed = Decimal(str(preview['financed_capital']))
    after = pending + financed
    if after > Decimal(acct['credit_limit']):
        raise APIError('La compra supera el límite disponible, incluyendo la capitalización de la gracia inicial.')
    preview.update({'capital':amount(total),'principal_after':amount(after),'available_after':amount(Decimal(acct['credit_limit'])-after)})
    return acct, preview, conditions, snapshots, bought_at, mode


def record_purchase(conn,user,data):
    acct, preview, cond, items, bought_at, mode = purchase_preview(conn,user,data)
    pid = insert_record(conn,'purchases',{'account_id':acct['id'],'store_id':acct['store_id'],'bought_at':bought_at,'mode':mode,'capital':preview['capital'],'financed_capital':str(preview['financed_capital']),'base_payment_date':preview['base_payment_date'],'cutoff_at':preview['cutoff_at'],'conditions_snapshot':js(cond),'items':js(items),'grace_days':preview.get('grace_days',0),'grace_interest':str(preview.get('grace_interest','0.00')),'created_at':now_lima().isoformat(timespec='seconds')})
    for row in preview['schedule']:
        values = {key:row[key] for key in ('number','due_date')}
        values.update({key:amount(row[key]) for key in ('opening','interest','amortization','payment','closing')})
        values.update({'purchase_id':pid,'account_id':acct['id'],'store_id':acct['store_id']})
        insert_record(conn,'obligations',values)
    audit(conn,user['id'],'REGISTRAR_COMPRA',pid,{'account_id':acct['id'],'capital':preview['capital']})
    return {'id':pid,'preview':preview}


def cutoff_for(acct, as_of):
    day = int(acct['cutoff_day'])
    result = as_of.replace(day=day)
    if result > as_of:
        result = (as_of.replace(day=1)-timedelta(days=1)).replace(day=day)
    return result.isoformat()+'T'+acct['cutoff_time']


def statement(conn, acct, as_of, cutoff_limit=None):
    constraint = ' AND p.bought_at<=?' if cutoff_limit else ''
    params = (acct['id'],cutoff_limit) if cutoff_limit else (acct['id'],)
    records = conn.execute('''SELECT o.*, p.bought_at, p.conditions_snapshot, p.capital AS purchase_capital
        FROM obligations o JOIN purchases p ON p.id=o.purchase_id
        WHERE o.account_id=?'''+constraint+' ORDER BY p.bought_at,p.id,o.due_date,o.number',params).fetchall()
    rows = []
    total_due = total_mora = total_interest = total_capital = Decimal('0')
    for raw in records:
        row = dict(raw)
        due = date.fromisoformat(row['due_date'])
        cond = json.loads(row['conditions_snapshot'])
        row['conditions_snapshot'] = cond
        late = max(0,days360(row['due_date'],as_of.isoformat())) if as_of > due else 0
        morafactor = Decimal('0')
        mora = Decimal('0')
        if row['status'] == 'PENDIENTE' and late:
            morafactor = Decimal(str(effective_rate(cond['mora_type'],Decimal(cond['mora_value']),cond['mora_period'],cond.get('mora_cap'),late)))
            mora = Decimal(amount(Decimal(row['payment'])*morafactor))
        row.update({'capital':row['amortization'],'mora_days':late if row['status']=='PENDIENTE' else 0,'mora':amount(mora),'mora_rate':str(morafactor)})
        rows.append(row)
        if row['status']=='PENDIENTE' and due <= as_of:
            total_due += Decimal(row['payment'])+mora
            total_mora += mora
            total_interest += Decimal(row['interest'])
            total_capital += Decimal(row['amortization'])
    out_acct = account_output(conn,acct)
    if cutoff_limit:
        included_pending = sum((Decimal(row['amortization']) for row in rows if row['status']=='PENDIENTE'),Decimal('0'))
        out_acct['principal_pending'] = amount(included_pending)
        out_acct['available'] = amount(Decimal(acct['credit_limit'])-included_pending)
    return {'account':out_acct,'as_of':as_of.isoformat(),'cutoff_at':cutoff_for(acct,as_of),'rows':rows,'principal_pending':out_acct['principal_pending'],'available':out_acct['available'],'total_due':amount(total_due),'total_mora':amount(total_mora),'total_interest':amount(total_interest),'total_capital':amount(total_capital),'projection':as_of>today_lima(),'note':'Consulta de las obligaciones actualmente registradas y su saldo actual, valoradas a la fecha indicada. No reconstruye pagos históricos. Las fechas futuras son proyecciones; no permiten registrar pagos anticipados.'}


def materialize_cutoffs(conn, current_datetime=None, account_id=None):
    """Emite cortes alcanzados y recupera cortes omitidos al reiniciar.

    Solo crea reportes cuando hay compras incluidas. Las fechas/condiciones de
    cada compra permanecen en el reporte; una recuperación tardía no pretende
    reconstruir estados históricos de pagos que no fueron capturados.
    """
    current = current_datetime or now_lima()
    if isinstance(current, str):
        current = datetime.fromisoformat(current)
    if current.tzinfo is not None:
        current = current.astimezone(LIMA).replace(tzinfo=None)
    sql = 'SELECT * FROM accounts WHERE id IN (SELECT account_id FROM purchases)'
    args = []
    if account_id is not None:
        sql += ' AND id=?'
        args.append(account_id)
    created = 0
    for acct in conn.execute(sql,args).fetchall():
        purchases = conn.execute('SELECT * FROM purchases WHERE account_id=? ORDER BY bought_at,id',(acct['id'],)).fetchall()
        events = {}
        for purchase in purchases:
            cond = json.loads(purchase['conditions_snapshot'])
            initial = datetime.fromisoformat(purchase['cutoff_at'])
            events[initial] = int(cond['payment_day'])
            # Cada cuota conserva el corte y pago que tenía su compra.
            for obligation in conn.execute('SELECT due_date FROM obligations WHERE purchase_id=?',(purchase['id'],)):
                due = date.fromisoformat(obligation['due_date'])
                cut = datetime.combine(due.replace(day=int(cond['cutoff_day'])),time.fromisoformat(cond['cutoff_time']))
                events[cut] = int(cond['payment_day'])
        # Si quedan deudas, también existen cortes mensuales de seguimiento.
        first = date.fromisoformat(purchases[0]['bought_at'][:10]).replace(day=1)
        cursor = first
        while cursor <= current.date():
            cut = datetime.combine(cursor.replace(day=acct['cutoff_day']),time.fromisoformat(acct['cutoff_time']))
            events.setdefault(cut,int(acct['payment_day']))
            year,month = divmod(cursor.year*12+cursor.month,12)
            cursor = date(year,month+1,1)
        for cut, payment_day in sorted(events.items()):
            if cut > current:
                continue
            cut_iso = cut.isoformat(timespec='seconds')
            if conn.execute('SELECT 1 FROM cutoff_snapshots WHERE account_id=? AND cutoff_at=?',(acct['id'],cut_iso)).fetchone():
                continue
            if not conn.execute('SELECT 1 FROM purchases WHERE account_id=? AND bought_at<=? LIMIT 1',(acct['id'],cut_iso)).fetchone():
                continue
            payment_date = cut.date().replace(day=payment_day)
            payload = statement(conn,acct,payment_date,cutoff_limit=cut_iso)
            payload.update({'cutoff_at':cut_iso,'payment_date':payment_date.isoformat(),
                'projection':True,'historical_reconstruction':False,
                'generated_at':now_lima().isoformat(timespec='seconds'),
                'snapshot_note':'Estado emitido al corte con importes proyectados a la fecha de pago. Excluye compras posteriores al corte y conserva las condiciones de cada compra. Si se recupera al reiniciar, usa los estados de pago disponibles al generarlo; no reconstruye pagos históricos.'})
            cur = conn.execute('INSERT OR IGNORE INTO cutoff_snapshots(account_id,cutoff_at,payload,generated_at) VALUES(?,?,?,?)',
                (acct['id'],cut_iso,js(payload),payload['generated_at']))
            created += cur.rowcount
    return created


def persist_cutoff(conn, acct, requested_date):
    # La consulta también recupera los cortes vencidos, sin crear obligaciones.
    materialize_cutoffs(conn,now_lima(),acct['id'])


def product_values(conn,user,data,exclude_id=None):
    sid=active_store(conn,user,data.get('store_id'))
    vals={'store_id':sid}
    code=text_field(data,'code','Código interno',required=False,maxlen=40)
    if not code:
        code=f"PROD-{conn.execute('SELECT COALESCE(MAX(id),0)+1 FROM products').fetchone()[0]:03d}"
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,40}',code):
        raise APIError('Código: usa letras, números, puntos o guiones sin espacios.')
    if conn.execute('SELECT 1 FROM products WHERE store_id=? AND code=? COLLATE NOCASE AND id<>?',(sid,code,exclude_id or 0)).fetchone():
        raise APIError('Este código ya está registrado en la tienda.')
    vals['code']=code
    for key,label,required,maxlen in [('name','Nombre',True,120),('description','Descripción',True,1000),('brand','Marca',False,120),('supplier','Proveedor',False,150),('unit','Unidad de medida',True,60)]:
        vals[key]=text_field(data,key,label,required,maxlen)
    if data.get('kind') not in ('PRODUCTO','SERVICIO'):
        raise APIError('Tipo: selecciona producto o servicio.')
    if data.get('currency') not in ('PEN','USD'):
        raise APIError('Moneda: selecciona PEN o USD.')
    vals['kind'],vals['currency']=data['kind'],data['currency']
    for key,label in [('cash_price','Precio al contado'),('credit_price','Precio de lista a crédito')]:
        value=dec(data.get(key),label,'0.01','999999999.99')
        if value != Decimal(amount(value)):
            raise APIError(f'{label}: usa como máximo dos decimales.')
        vals[key]=amount(value)
    for key in ('allow_single','allow_installments'):
        vals[key]=flag(data.get(key,1),'Modalidad permitida')
    if not(vals['allow_single'] or vals['allow_installments']):
        raise APIError('El producto debe permitir al menos una modalidad de pago.')
    img=data.get('image','')
    if not isinstance(img,str) or not img.startswith(('data:image/png;base64,','data:image/jpeg;base64,')):
        raise APIError('Imagen: carga un archivo PNG o JPEG; no se admiten enlaces externos.')
    try:
        raw=base64.b64decode(img.split(',',1)[1],validate=True)
    except Exception:
        raise APIError('La imagen no es válida.')
    if len(raw)>5*1024*1024 or not raw:
        raise APIError('La imagen debe pesar como máximo 5 MB.')
    if not (img.startswith('data:image/png;') and raw.startswith(b'\x89PNG\r\n\x1a\n') or img.startswith('data:image/jpeg;') and raw.startswith(b'\xff\xd8\xff')):
        raise APIError('La imagen no corresponde a un archivo PNG o JPEG.')
    vals['image']=img
    return vals


class CuentaVecinaServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    def __init__(self,address,db_path,scenario=None):
        self.db_path = str(db_path)
        self.scenario = scenario
        self.login_attempts = {}
        self.login_lock = threading.Lock()
        self._last_materialization = monotonic_time.monotonic()
        super().__init__(address,Handler)

    def service_actions(self):
        if monotonic_time.monotonic() - self._last_materialization < 60:
            return
        self._last_materialization = monotonic_time.monotonic()
        try:
            with connect(self.db_path) as conn:
                conn.execute('BEGIN IMMEDIATE')
                materialize_cutoffs(conn)
        except Exception as exc:
            print(f'No se pudieron materializar los cortes: {type(exc).__name__}: {exc}',flush=True)


class Handler(BaseHTTPRequestHandler):
    server_version = 'CuentaVecinaLocal/1.0'
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        # No registrar cuerpos, contraseñas ni cookies.
        super().log_message(fmt,*args)

    def reply(self, status, payload, cookie=None, content_type='application/json; charset=utf-8', extra=None):
        body = js(payload).encode('utf-8') if content_type.startswith('application/json') else payload
        if isinstance(body,str):
            body = body.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        if cookie:
            self.send_header('Set-Cookie',cookie)
        for key,val in (extra or {}).items():
            self.send_header(key,val)
        self.end_headers()
        self.wfile.write(body)

    def valid_host(self):
        host = self.headers.get('Host','')
        expected_port = self.server.server_address[1]
        expected = {f'127.0.0.1:{expected_port}',f'localhost:{expected_port}',f'[::1]:{expected_port}'}
        if expected_port == 80:
            expected.update({'127.0.0.1','localhost','[::1]'})
        if host not in expected:
            raise APIError('Accede desde localhost o 127.0.0.1 al puerto del servidor.',403)
        origin = self.headers.get('Origin')
        if origin and origin not in {'http://'+entry for entry in expected}:
            raise APIError('La solicitud procede de un origen no permitido.',403)
        if self.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise APIError('La solicitud procede de otro sitio.',403)

    def cookie_name(self):
        # Los puertos de los escenarios comparten host, pero no sus sesiones.
        return f'{COOKIE}_{self.server.server_port}'

    def session(self,conn,required=True):
        cookie_name=self.cookie_name()
        try:
            cookie = SimpleCookie(self.headers.get('Cookie',''))
            token = cookie[cookie_name].value if cookie_name in cookie else ''
        except Exception:
            token = ''
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        row = conn.execute('''SELECT u.*,s.csrf,s.token_hash FROM sessions s JOIN users u ON u.id=s.user_id
            WHERE s.token_hash=? AND s.expires_at>? AND u.active=1''',(token_hash,now_lima().isoformat(timespec='seconds'))).fetchone()
        if row is None and required:
            raise APIError('Inicia sesión para continuar.',401)
        return row

    def read_json(self):
        if self.headers.get_content_type() != 'application/json':
            raise APIError('Envía los datos en formato JSON.',415)
        try:
            length = int(self.headers.get('Content-Length','0'))
        except ValueError:
            raise APIError('El tamaño de la solicitud no es válido.')
        if length <= 0 or length > MAX_BODY:
            raise APIError('La solicitud está vacía o supera el tamaño permitido.',413)
        try:
            data = json.loads(self.rfile.read(length),parse_float=Decimal)
        except (json.JSONDecodeError,UnicodeDecodeError):
            raise APIError('Los datos JSON no son válidos.')
        if not isinstance(data,dict):
            raise APIError('Se esperaba un objeto de datos.')
        return data

    def do_GET(self):
        self.dispatch('GET')

    def do_POST(self):
        self.dispatch('POST')

    def do_HEAD(self):
        self.reply(405,{'error':'Usa GET o POST.'})

    def dispatch(self,method):
        conn = None
        try:
            self.valid_host()
            parsed = urlparse(self.path)
            path = parsed.path.rstrip('/') or '/'
            if not path.startswith('/api/'):
                if method != 'GET':
                    raise APIError('Método no permitido.',405)
                return self.static(path)
            conn = connect(self.server.db_path)
            if method == 'GET':
                result = self.api_get(conn,path,parse_qs(parsed.query))
            else:
                data = self.read_json()
                # BEGIN IMMEDIATE serializa verificación de cupo, inserción y pagos.
                conn.execute('BEGIN IMMEDIATE')
                result = self.api_post(conn,path,data)
            conn.commit()
            if isinstance(result,tuple):
                payload, options = result
                return self.reply(200,payload,**options)
            self.reply(200,result)
        except APIError as exc:
            if conn:
                conn.rollback()
            self.reply(exc.status,{'error':exc.message})
        except sqlite3.IntegrityError:
            if conn:
                conn.rollback()
            self.reply(400,{'error':'El registro ya existe o se encuentra relacionado con otra operación. Revisa los datos.'})
        except (ValueError,ArithmeticError) as exc:
            if conn:
                conn.rollback()
            self.reply(400,{'error':'No se pudo calcular la operación. Revisa importes, tasas y fechas.'})
        except Exception as exc:
            if conn:
                conn.rollback()
            print(f'Error interno {type(exc).__name__}: {exc}',flush=True)
            self.reply(500,{'error':'No se pudo completar la operación. No se guardaron cambios incompletos.'})
        finally:
            if conn:
                conn.close()

    def static(self,path):
        mapping = {'/':'index.html','/index.html':'index.html','/style.css':'style.css','/app.js':'app.js','/fonts/DejaVuSans.ttf':'fonts/DejaVuSans.ttf','/fonts/DejaVuSans-Bold.ttf':'fonts/DejaVuSans-Bold.ttf'}
        if path not in mapping:
            raise APIError('Página no encontrada.',404)
        file = ROOT/'static'/mapping[path]
        if not file.is_file():
            raise APIError('La interfaz todavía no está disponible en esta carpeta.',404)
        mime = mimetypes.guess_type(str(file))[0] or 'application/octet-stream'
        self.reply(200,file.read_bytes(),content_type=mime+'; charset=utf-8')

    def api_get(self,conn,path,query):
        user = self.session(conn,required=path!='/api/session')
        if path == '/api/session':
            return {'user':public_user(user),'csrf_token':user['csrf'] if user else None,'scenario':self.server.scenario}
        if user and user['must_change_password']:
            raise APIError('Debes cambiar tu contraseña inicial antes de acceder a la cuenta.',403)
        if path == '/api/data':
            return self.all_data(conn,user)
        match = re.fullmatch(r'/api/accounts/(\d+)/cutoffs',path)
        if match:
            acct=get_account(conn,user,int(match[1]))
            materialize_cutoffs(conn,now_lima(),acct['id'])
            period=query.get('period',[None])[0]
            params=[acct['id']]
            clause=''
            if period:
                if not re.fullmatch(r'\d{4}-\d{2}',period):
                    raise APIError('Período: usa AAAA-MM.')
                iso_date(period+'-01','Período')
                clause=' AND cutoff_at LIKE ?'
                params.append(period+'%')
            rows=[]
            for raw in conn.execute('SELECT * FROM cutoff_snapshots WHERE account_id=?'+clause+' ORDER BY cutoff_at DESC',params):
                item=dict(raw);item['payload']=json.loads(item['payload']);rows.append(item)
            return {'cutoffs':rows}
        match = re.fullmatch(r'/api/accounts/(\d+)/statement(\.csv)?',path)
        if match:
            acct = get_account(conn,user,int(match[1]))
            as_of = iso_date(query.get('as_of',[today_lima().isoformat()])[0])
            result = statement(conn,acct,as_of)
            persist_cutoff(conn,acct,as_of)
            if match[2]:
                return self.statement_csv(result)
            return result
        raise APIError('Ruta no encontrada.',404)

    def api_post(self,conn,path,data):
        if path == '/api/login':
            return self.login(conn,data)
        user = self.session(conn)
        received = self.headers.get('X-CSRF-Token','')
        if not hmac.compare_digest(received,user['csrf']):
            raise APIError('La sesión de seguridad cambió. Actualiza la página e inténtalo nuevamente.',403)
        if path == '/api/logout':
            conn.execute('DELETE FROM sessions WHERE token_hash=?',(user['token_hash'],))
            audit(conn,user['id'],'CERRAR_SESION','usuario')
            return {'ok':True},{'cookie':f'{self.cookie_name()}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'}
        if path == '/api/change-password':
            return self.change_password(conn,user,data)
        if user['must_change_password']:
            raise APIError('Debes cambiar tu contraseña inicial antes de realizar operaciones.',403)
        if path == '/api/stores':
            return self.create_store(conn,user,data)
        if path == '/api/products':
            return self.create_product(conn,user,data)
        if path == '/api/accounts':
            return self.create_account(conn,user,data)
        match = re.fullmatch(r'/api/stores/(\d+)',path)
        if match:
            return self.update_store(conn,user,int(match[1]),data)
        match = re.fullmatch(r'/api/products/(\d+)',path)
        if match:
            return self.update_product(conn,user,int(match[1]),data)
        match = re.fullmatch(r'/api/accounts/(\d+)/profile',path)
        if match:
            return self.update_profile(conn,user,int(match[1]),data)
        match = re.fullmatch(r'/api/(stores|products|accounts)/(\d+)/toggle',path)
        if match:
            return self.toggle(conn,user,match[1],int(match[2]),data)
        match = re.fullmatch(r'/api/accounts/(\d+)/conditions',path)
        if match:
            return self.change_conditions(conn,user,int(match[1]),data)
        if path == '/api/purchases/preview':
            return purchase_preview(conn,user,data)[1]
        if path == '/api/purchases':
            return record_purchase(conn,user,data)
        if path == '/api/payments':
            return self.pay(conn,user,data)
        raise APIError('Ruta no encontrada.',404)

    def login(self,conn,data):
        identifier = data.get('username',data.get('email',''))
        if not isinstance(identifier,str) or not identifier.strip() or len(identifier)>254:
            raise APIError('Ingresa tu usuario o correo electrónico.')
        email = identifier.strip().lower()
        password = data.get('password','')
        if not isinstance(password,str) or len(password)>256:
            raise APIError('Usuario, correo o contraseña incorrectos.',401)
        key = (self.client_address[0],email)
        cutoff = now_lima()-timedelta(minutes=5)
        with self.server.login_lock:
            history = [stamp for stamp in self.server.login_attempts.get(key,[]) if stamp>cutoff]
            self.server.login_attempts[key] = history
            if len(history)>=12:
                raise APIError('Demasiados intentos. Espera cinco minutos antes de volver a intentar.',429)
        user = conn.execute('SELECT * FROM users WHERE (email=? OR username=?) AND active=1',(email,email)).fetchone()
        valid = password_ok(password,user['password_hash']) if user else password_ok(password,'pbkdf2_sha256$210000$00000000000000000000000000000000$'+'0'*64)
        if not user or not valid:
            with self.server.login_lock:
                self.server.login_attempts[key].append(now_lima())
            raise APIError('Usuario, correo o contraseña incorrectos.',401)
        with self.server.login_lock:
            self.server.login_attempts.pop(key,None)
        old = self.session(conn,required=False)
        if old:
            conn.execute('DELETE FROM sessions WHERE token_hash=?',(old['token_hash'],))
        token, csrf = secrets.token_urlsafe(32),secrets.token_urlsafe(32)
        conn.execute('DELETE FROM sessions WHERE expires_at<=?',(now_lima().isoformat(timespec='seconds'),))
        insert_record(conn,'sessions',{'token_hash':hashlib.sha256(token.encode()).hexdigest(),'user_id':user['id'],'csrf':csrf,'expires_at':(now_lima()+timedelta(hours=SESSION_HOURS)).isoformat(timespec='seconds')})
        audit(conn,user['id'],'INICIAR_SESION','usuario')
        return {'user':public_user(user),'csrf_token':csrf},{'cookie':f'{self.cookie_name()}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_HOURS*3600}'}

    def all_data(self,conn,user):
        role = user['role']
        if role=='ADMIN_SISTEMA':
            stores = conn.execute('SELECT s.*,u.email admin_email,u.name admin_name,u.username admin_username FROM stores s LEFT JOIN users u ON u.id=s.admin_user_id ORDER BY s.id').fetchall()
            return {'user':public_user(user),'csrf_token':user['csrf'],'stores':[dict(r) for r in stores],'products':[],'accounts':[],'purchases':[],'obligations':[],'payments':[],'demo_cases':[],'today':today_lima().isoformat(),'scenario':self.server.scenario}
        elif role=='ADMIN_TIENDA':
            stores = conn.execute('SELECT s.*,u.email admin_email,u.name admin_name,u.username admin_username FROM stores s LEFT JOIN users u ON u.id=s.admin_user_id WHERE s.id=?',(user['store_id'],)).fetchall()
            products = conn.execute('SELECT * FROM products WHERE store_id=? ORDER BY id',(user['store_id'],)).fetchall()
        else:
            stores = conn.execute('SELECT s.*,u.email admin_email,u.name admin_name,u.username admin_username FROM stores s LEFT JOIN users u ON u.id=s.admin_user_id WHERE s.id IN (SELECT store_id FROM accounts WHERE client_user_id=?)',(user['id'],)).fetchall()
            products = conn.execute('SELECT * FROM products WHERE store_id IN (SELECT store_id FROM accounts WHERE client_user_id=?) AND active=1 ORDER BY id',(user['id'],)).fetchall()
        cond,args = scoped_condition(user)
        accounts = [account_output(conn,r) for r in conn.execute(f'SELECT * FROM accounts WHERE {cond} ORDER BY id',args)]
        cond,args = scoped_condition(user,'p','movements')
        purchases=[]
        for raw in conn.execute(f'SELECT p.*,a.client_name FROM purchases p JOIN accounts a ON a.id=p.account_id WHERE {cond} ORDER BY p.bought_at,p.id',args):
            row=dict(raw)
            for key in ('conditions_snapshot','items'):
                row[key]=json.loads(row[key])
            purchases.append(row)
        cond,args = scoped_condition(user,'o','movements')
        obligations=[dict(r) for r in conn.execute(f'SELECT o.*,a.client_name FROM obligations o JOIN accounts a ON a.id=o.account_id WHERE {cond} ORDER BY o.due_date,o.id',args)]
        cond,args = scoped_condition(user,'p','movements')
        payments=[]
        for r in conn.execute(f'SELECT p.*,a.client_name FROM payments p JOIN accounts a ON a.id=p.account_id WHERE {cond} ORDER BY p.paid_at,p.id',args):
            row=dict(r);row['allocation']=json.loads(row['allocation']);payments.append(row)
        return {'user':public_user(user),'csrf_token':user['csrf'],'stores':[dict(r) for r in stores],'products':[dict(r) for r in products],'accounts':accounts,'purchases':purchases,'obligations':obligations,'payments':payments,'demo_cases':visible_demo_cases(conn,[a['id'] for a in accounts]),'today':today_lima().isoformat(),'scenario':self.server.scenario}

    def create_store(self,conn,user,data):
        require_role(user,'ADMIN_SISTEMA')
        vals={key:text_field(data,key,label,maxlen=300 if key=='address' else 120) for key,label in [('name','Nombre de tienda'),('activity','Giro del negocio'),('address','Dirección')]}
        vals['ruc']=text_field(data,'ruc','RUC',required=False,maxlen=11)
        vals['phone']=text_field(data,'phone','Teléfono del responsable',required=False,maxlen=30)
        if vals['ruc'] and not re.fullmatch(r'\d{11}',vals['ruc']):
            raise APIError('RUC: ingresa once dígitos o déjalo vacío para la demostración.')
        admin_name=text_field(data,'admin_name','Nombre del administrador',maxlen=150)
        email=email_field(data,'admin_email','Correo del administrador')
        password=password_field(data,'admin_password')
        alias=username_value(conn,data.get('admin_username'),email)
        if conn.execute('SELECT 1 FROM users WHERE email=?',(email,)).fetchone():
            raise APIError('Este correo ya tiene un usuario registrado.')
        sid=insert_record(conn,'stores',vals)
        uid=insert_record(conn,'users',{'email':email,'username':alias,'name':admin_name,'password_hash':password_hash(password),'must_change_password':1,'role':'ADMIN_TIENDA','store_id':sid})
        conn.execute('UPDATE stores SET admin_user_id=? WHERE id=?',(uid,sid))
        audit(conn,user['id'],'CREAR_TIENDA',sid)
        return {'id':sid}

    def create_product(self,conn,user,data):
        vals=product_values(conn,user,data)
        pid=insert_record(conn,'products',vals)
        audit(conn,user['id'],'CREAR_PRODUCTO',pid)
        return {'id':pid}

    def create_account(self,conn,user,data):
        sid=active_store(conn,user,data.get('store_id'))
        vals=financial_values(data)
        email=email_field(data)
        client_name=text_field(data,'client_name','Nombre del cliente',maxlen=150)
        vals.update({key:text_field(data,key,label,required=False,maxlen=maxlen) for key,label,maxlen in [('document','Documento',30),('address','Dirección',300),('phone','Teléfono',30)]})
        vals['document_type']=text_field(data,'document_type','Tipo de documento',required=False,maxlen=20) or 'DNI'
        vals['district']=text_field(data,'district','Distrito / zona',required=False,maxlen=150)
        existing=conn.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
        if existing:
            if existing['role']!='CLIENTE' or not existing['active']:
                raise APIError('Este correo pertenece a un usuario que no puede asociarse como cliente.')
            if data.get('username') and data['username'].strip().lower()!=existing['username']:
                raise APIError('El correo ya tiene otro usuario de acceso. No se modifican sus credenciales al asociarlo.')
            cid=existing['id']
            # No modificar credenciales ni nombre global de un usuario existente.
            client_name=existing['name']
        else:
            alias=username_value(conn,data.get('username'),email)
            cid=insert_record(conn,'users',{'email':email,'username':alias,'name':client_name,'password_hash':password_hash(password_field(data)),'must_change_password':1,'role':'CLIENTE'})
        if conn.execute('SELECT 1 FROM accounts WHERE store_id=? AND client_user_id=? AND currency=?',(sid,cid,vals['currency'])).fetchone():
            raise APIError('Este cliente ya tiene una cuenta en esta tienda y moneda.')
        vals.update({'store_id':sid,'client_user_id':cid,'client_name':client_name,'email':email})
        aid=insert_record(conn,'accounts',vals)
        audit(conn,user['id'],'CREAR_CUENTA',aid)
        return {'id':aid}

    def change_password(self,conn,user,data):
        current=data.get('current_password','')
        if not isinstance(current,str) or len(current)>256 or not password_ok(current,user['password_hash']):
            raise APIError('La contraseña actual no es correcta.',403)
        new=password_field(data,'new_password')
        if new==current:
            raise APIError('La nueva contraseña debe ser distinta de la contraseña inicial o actual.')
        conn.execute('UPDATE users SET password_hash=?,must_change_password=0 WHERE id=?',(password_hash(new),user['id']))
        conn.execute('DELETE FROM sessions WHERE user_id=? AND token_hash<>?',(user['id'],user['token_hash']))
        audit(conn,user['id'],'CAMBIAR_CONTRASENA','usuario')
        updated=conn.execute('SELECT * FROM users WHERE id=?',(user['id'],)).fetchone()
        return {'user':public_user(updated),'csrf_token':user['csrf']}

    def update_store(self,conn,user,ident,data):
        require_role(user,'ADMIN_SISTEMA')
        row=conn.execute('SELECT s.*,u.name admin_name,u.email admin_email,u.username admin_username FROM stores s JOIN users u ON u.id=s.admin_user_id WHERE s.id=?',(ident,)).fetchone()
        if not row:
            raise APIError('La tienda no existe.',404)
        merged=dict(row);merged.update(data)
        vals={key:text_field(merged,key,label,maxlen=300 if key=='address' else 120) for key,label in [('name','Nombre comercial'),('activity','Giro del negocio'),('address','Dirección y distrito')]}
        vals['ruc']=text_field(merged,'ruc','RUC',required=False,maxlen=11)
        vals['phone']=text_field(merged,'phone','Teléfono del responsable',required=False,maxlen=30)
        if vals['ruc'] and not re.fullmatch(r'\d{11}',vals['ruc']):
            raise APIError('RUC: ingresa once dígitos o déjalo vacío para la demostración.')
        name=text_field(merged,'admin_name','Nombre del responsable',maxlen=150)
        email=email_field(merged,'admin_email','Correo del negocio')
        other=conn.execute('SELECT id FROM users WHERE email=? AND id<>?',(email,row['admin_user_id'])).fetchone()
        if other:
            raise APIError('Este correo ya pertenece a otro usuario.')
        alias=username_value(conn,merged.get('admin_username'),email,row['admin_user_id'])
        conn.execute('UPDATE stores SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',list(vals.values())+[ident])
        conn.execute('UPDATE users SET name=?,email=?,username=? WHERE id=?',(name,email,alias,row['admin_user_id']))
        if data.get('admin_password'):
            encoded=password_hash(password_field(data,'admin_password'))
            conn.execute('UPDATE users SET password_hash=?,must_change_password=1 WHERE id=?',(encoded,row['admin_user_id']))
            conn.execute('DELETE FROM sessions WHERE user_id=?',(row['admin_user_id'],))
        audit(conn,user['id'],'EDITAR_TIENDA',ident)
        return {'id':ident}

    def update_product(self,conn,user,ident,data):
        sid=active_store(conn,user,data.get('store_id'))
        row=conn.execute('SELECT * FROM products WHERE id=? AND store_id=?',(ident,sid)).fetchone()
        if not row:
            raise APIError('El producto no pertenece a tu tienda.',403)
        merged=dict(row);merged.update(data)
        vals=product_values(conn,user,merged,exclude_id=ident)
        conn.execute('UPDATE products SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',list(vals.values())+[ident])
        audit(conn,user['id'],'EDITAR_PRODUCTO',ident)
        return {'id':ident,'note':'Las compras previas conservan su producto y precio registrados.'}

    def update_profile(self,conn,user,ident,data):
        active_store(conn,user)
        row=get_account(conn,user,ident)
        owner=conn.execute('SELECT * FROM users WHERE id=?',(row['client_user_id'],)).fetchone()
        merged=dict(row);merged['username']=owner['username'];merged.update(data)
        vals={key:text_field(merged,key,label,required=key=='client_name',maxlen=maximum) for key,label,maximum in [('client_name','Nombres y apellidos',150),('document_type','Tipo de documento',20),('document','Número de documento',30),('address','Dirección',300),('district','Distrito / zona',150),('phone','Teléfono',30)]}
        vals['email']=email_field(merged)
        alias=username_value(conn,merged.get('username'),vals['email'],owner['id'])
        if conn.execute('SELECT 1 FROM users WHERE email=? AND id<>?',(vals['email'],owner['id'])).fetchone():
            raise APIError('Este correo ya pertenece a otro usuario.')
        other_stores=conn.execute('SELECT COUNT(DISTINCT store_id) FROM accounts WHERE client_user_id=?',(owner['id'],)).fetchone()[0]
        if other_stores>1 and (vals['email']!=owner['email'] or alias!=owner['username']):
            raise APIError('El cliente está asociado a varias tiendas. Su usuario y correo de acceso no se modifican desde esta ficha.')
        if data.get('password'):
            raise APIError('La ficha conserva la contraseña del cliente. No ingreses una nueva clave al editar sus datos.')
        conn.execute('UPDATE accounts SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',list(vals.values())+[ident])
        if other_stores<=1:
            conn.execute('UPDATE users SET name=?,email=?,username=? WHERE id=?',(vals['client_name'],vals['email'],alias,owner['id']))
            conn.execute('UPDATE accounts SET email=? WHERE client_user_id=?',(vals['email'],owner['id']))
        if 'active' in data:
            conn.execute('UPDATE accounts SET active=? WHERE id=?',(flag(data['active']),ident))
        audit(conn,user['id'],'EDITAR_CLIENTE',ident)
        return {'id':ident}

    def toggle(self,conn,user,kind,ident,data):
        active=flag(data.get('active'))
        if kind=='stores':
            require_role(user,'ADMIN_SISTEMA')
            row=conn.execute('SELECT * FROM stores WHERE id=?',(ident,)).fetchone()
            if row is None:
                raise APIError('La tienda no existe.',404)
        elif kind=='accounts':
            require_role(user,'ADMIN_TIENDA')
            active_store(conn,user)
            row=get_account(conn,user,ident)
        else:
            sid=active_store(conn,user)
            row=conn.execute('SELECT * FROM products WHERE id=?',(ident,)).fetchone()
            if row is None or row['store_id']!=sid:
                raise APIError('El producto no pertenece a tu tienda.',403)
        conn.execute(f'UPDATE {kind} SET active=? WHERE id=?',(active,ident))
        audit(conn,user['id'],'CAMBIAR_ESTADO_'+kind.upper(),ident,{'active':active})
        return {'id':ident,'active':active}

    def change_conditions(self,conn,user,ident,data):
        acct=get_account(conn,user,ident,True)
        vals=financial_values(data,acct)
        if vals['currency']!=acct['currency']:
            raise APIError('La moneda de una cuenta no se puede cambiar. Crea otra cuenta para la otra moneda.')
        if Decimal(vals['credit_limit']) < principal_pending(conn,ident):
            raise APIError('El nuevo límite no puede ser menor que el capital pendiente actual.')
        vals['conditions_version']=acct['conditions_version']+1
        conn.execute('UPDATE accounts SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',list(vals.values())+[ident])
        audit(conn,user['id'],'ACTUALIZAR_CONDICIONES',ident,{'version':vals['conditions_version']})
        return {'id':ident,'conditions_version':vals['conditions_version'],'note':'Las compras ya registradas conservan las condiciones que tenían al crearse.'}

    def pay(self,conn,user,data):
        require_role(user,'ADMIN_TIENDA')
        aid=integer(data.get('account_id'),'Cuenta',1,2**31-1)
        # La baja impide nuevas ventas, pero conserva consulta y cancelación de deudas.
        acct=get_account(conn,user,aid,False)
        paid=iso_date(data.get('paid_at'),'Fecha de pago')
        if paid>today_lima():
            raise APIError('No se pueden registrar pagos con fecha futura.')
        previous=conn.execute('SELECT MAX(paid_at) d FROM payments WHERE account_id=?',(aid,)).fetchone()['d']
        if previous and paid.isoformat()<previous:
            raise APIError('La fecha no puede ser anterior al último pago de esta cuenta.')
        val=dec(data.get('amount'),'Monto de pago','0.01','999999999.99')
        if val!=Decimal(amount(val)):
            raise APIError('Monto de pago: usa como máximo dos decimales.')
        if data.get('method') not in ('EFECTIVO','TRANSFERENCIA','OTRO'):
            raise APIError('Medio de pago: selecciona efectivo, transferencia u otro.')
        reference=text_field(data,'reference','Referencia',required=False,maxlen=150)
        if reference and conn.execute('SELECT 1 FROM payments WHERE store_id=? AND reference=?',(acct['store_id'],reference)).fetchone():
            raise APIError('La referencia ya fue registrada en esta tienda. Revisa si este pago ya existe.')
        state=statement(conn,acct,paid)
        required=Decimal(state['total_due'])
        if required<=0:
            raise APIError('No hay obligaciones vencidas o exigibles en esa fecha. Esta versión no registra anticipos.')
        if val!=required:
            raise APIError(f'Debes cancelar el total exigible de {acct["currency"]} {amount(required)}. No se admiten pagos parciales ni importes mayores.')
        due=[r for r in state['rows'] if r['status']=='PENDIENTE' and r['due_date']<=paid.isoformat()]
        allocation={'mora':state['total_mora'],'interest':state['total_interest'],'capital':state['total_capital'],'order':['mora','interest','capital']}
        pid=insert_record(conn,'payments',{'account_id':aid,'store_id':acct['store_id'],'paid_at':paid.isoformat(),'amount':amount(val),'method':data['method'],'reference':reference,'allocation':js(allocation),'created_by':user['id'],'created_at':now_lima().isoformat(timespec='seconds')})
        for row in due:
            insert_record(conn,'payment_allocations',{'payment_id':pid,'obligation_id':row['id'],'mora':row['mora'],'interest':row['interest'],'capital':row['capital'],'total':amount(Decimal(row['payment'])+Decimal(row['mora']))})
            cur=conn.execute("UPDATE obligations SET status='PAGADA' WHERE id=? AND status='PENDIENTE'",(row['id'],))
            if cur.rowcount!=1:
                raise APIError('Una obligación ya fue pagada. Actualiza el estado de cuenta.')
        audit(conn,user['id'],'REGISTRAR_PAGO',pid,{'account_id':aid,'amount':amount(val),'obligations':[r['id'] for r in due]})
        return {'id':pid,'amount':amount(val),'allocation':allocation,'obligations_paid':len(due)}

    def statement_csv(self,state):
        stream=io.StringIO(newline='')
        writer=csv.writer(stream)
        writer.writerow(['Cuenta','Cliente','Fecha de consulta','Compra','Fecha de compra','Cuota','Vencimiento','Capital','Interés','Pago base','Mora','Estado'])
        def safe(value):
            s=str(value)
            return "'"+s if s.lstrip().startswith(('=','+','-','@')) else s
        for r in state['rows']:
            writer.writerow([safe(v) for v in [state['account']['id'],state['account']['client_name'],state['as_of'],r['purchase_id'],r['bought_at'],r['number'],r['due_date'],r['capital'],r['interest'],r['payment'],r['mora'],r['status']]])
        payload='\ufeff'+stream.getvalue()
        return payload,{'content_type':'text/csv; charset=utf-8','extra':{'Content-Disposition':f'attachment; filename="CuentaVecina_estado_{state["account"]["id"]}_{state["as_of"]}.csv"'}}


def create_server(db_path=None,host='127.0.0.1',port=8000,scenario=None):
    if host not in ('127.0.0.1','localhost'):
        raise ValueError('Esta aplicación académica solo escucha en 127.0.0.1 o localhost.')
    filename=f'cuentavecina_{scenario}.sqlite3' if scenario else 'cuentavecina.sqlite3'
    db_path=Path(db_path) if db_path else ROOT/'data'/filename
    initialize_db(db_path,scenario)
    # Recuperación de cortes omitidos mientras la aplicación estuvo apagada.
    with connect(db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        materialize_cutoffs(conn)
    with connect(db_path) as conn:
        meta=conn.execute("SELECT value FROM app_meta WHERE key='scenario'").fetchone()
    saved=meta['value'] if meta and meta['value']!='baseline' else None
    return CuentaVecinaServer((host,port),db_path,saved)


def main():
    parser=argparse.ArgumentParser(description='CuentaVecina · demostración académica local')
    parser.add_argument('--port',type=int,default=8000)
    parser.add_argument('--db',default=None,help='Ruta opcional; los escenarios usan bases diferentes por defecto.')
    parser.add_argument('--scenario',choices=SCENARIOS,default='pago-unico')
    args=parser.parse_args()
    server=create_server(args.db,port=args.port,scenario=args.scenario)
    print(f'CuentaVecina disponible en http://127.0.0.1:{server.server_port}',flush=True)
    print(f'Escenario: {args.scenario}. Los cambios se conservan en su propia base.',flush=True)
    print('Datos ficticios. Consulta README.md para las cuentas de demostración. Ctrl+C para cerrar.',flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nServidor detenido.')
    finally:
        server.server_close()


if __name__=='__main__':
    main()
