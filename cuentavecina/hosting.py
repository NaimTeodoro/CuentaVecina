"""Adaptador WSGI para CuentaVecina, sin sockets ni dependencias externas.

La base debe prepararse explícitamente mediante setup, antes de importar el
archivo WSGI del alojamiento. Crear la aplicación no siembra ni migra datos.
"""
from __future__ import annotations

from email.message import Message
from http import HTTPStatus
import io
from pathlib import Path
import re
import threading
import time
from typing import Iterable

import app

CSP = "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"


def _hosts(values):
    if isinstance(values,str):
        values=[values]
    result=set()
    for value in values or []:
        if not isinstance(value,str):
            raise ValueError('Los hosts permitidos deben ser nombres de dominio exactos.')
        host=value.strip().lower()
        if not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]{1,5})?',host) or '..' in host:
            raise ValueError('Configura dominios exactos sin https://, rutas ni comodines.')
        if ':' in host and not 1<=int(host.rsplit(':',1)[1])<=65535:
            raise ValueError('El puerto configurado no es válido.')
        result.add(host)
    if not result:
        raise ValueError('Se requiere al menos un dominio permitido.')
    return frozenset(result)


class WSGIState:
    """Estado por proceso; sesiones y operaciones financieras permanecen en SQLite."""
    def __init__(self,db_path,allowed_hosts,secure_cookies,scenario):
        self.db_path=str(db_path)
        self.allowed_hosts=allowed_hosts
        self.secure_cookies=bool(secure_cookies)
        self.scenario=scenario
        self.login_attempts={}
        self.login_lock=threading.Lock()
        self.cutoff_lock=threading.Lock()
        self.cutoff_next={}


class WSGIHandler(app.Handler):
    """Reutiliza las rutas y validaciones sin inicializar BaseHTTPRequestHandler."""
    def __init__(self,state,environ):
        self.server=state
        self.environ=environ
        self.headers=Message()
        for key,value in environ.items():
            if key.startswith('HTTP_') and isinstance(value,str):
                self.headers[key[5:].replace('_','-')]=value
        for key,name in [('CONTENT_TYPE','Content-Type'),('CONTENT_LENGTH','Content-Length')]:
            value=environ.get(key)
            if value is not None and value!='':
                self.headers[name]=str(value)
        self.rfile=environ.get('wsgi.input',io.BytesIO())
        self.client_address=(str(environ.get('REMOTE_ADDR','')),0)
        self.command=str(environ.get('REQUEST_METHOD','GET')).upper()
        self.path=environ.get('PATH_INFO','/') or '/'
        query=environ.get('QUERY_STRING','')
        if query:
            self.path+='?'+query
        self.status=None
        self.response_headers=[]
        self.response_body=b''

    def valid_host(self):
        # Host y esquema provienen del entorno WSGI del alojamiento. No se aceptan
        # encabezados X-Forwarded-* aportados por el visitante para eludir HTTPS.
        host=self.headers.get('Host','').lower()
        if host not in self.server.allowed_hosts:
            raise app.APIError('El dominio de esta solicitud no está autorizado.',403)
        scheme=self.environ.get('wsgi.url_scheme','http')
        if scheme not in ('http','https'):
            raise app.APIError('El esquema de conexión no está permitido.',403)
        if self.server.secure_cookies and scheme!='https':
            raise app.APIError('Abre esta aplicación mediante su dirección HTTPS.',403)
        origin=self.headers.get('Origin')
        if origin is not None and origin.lower()!=f'{scheme}://{host}':
            raise app.APIError('La solicitud procede de un origen no permitido.',403)
        if self.headers.get('Sec-Fetch-Site','').lower()=='cross-site':
            public_navigation=self.command in ('GET','HEAD') and not self.path.startswith('/api/') and origin is None
            if not public_navigation:
                raise app.APIError('La solicitud procede de otro sitio.',403)

    def cookie_name(self):
        return '__Host-cv_session' if self.server.secure_cookies else 'cv_session_hosted'

    def reply(self,status,payload,cookie=None,content_type='application/json; charset=utf-8',extra=None):
        if content_type.startswith('application/json'):
            body=app.js(payload).encode('utf-8')
        elif isinstance(payload,str):
            body=payload.encode('utf-8')
        else:
            body=payload
        self.status=f'{status} {HTTPStatus(status).phrase}'
        self.response_body=body
        self.response_headers=[
            ('Content-Type',content_type),('Content-Length',str(len(body))),
            ('Cache-Control','no-store'),('X-Content-Type-Options','nosniff'),
            ('Referrer-Policy','no-referrer'),('Content-Security-Policy',CSP)]
        if cookie:
            attrs={part.strip().split('=',1)[0].lower() for part in cookie.split(';')[1:]}
            if self.server.secure_cookies and 'secure' not in attrs:
                cookie+='; Secure'
            self.response_headers.append(('Set-Cookie',cookie))
        self.response_headers.extend((extra or {}).items())

    def api_get(self,conn,path,query):
        result=super().api_get(conn,path,query)
        # Sin servidor propio no existe service_actions. Los cortes se recuperan
        # con tráfico autenticado, además de las consultas explícitas de estado.
        # No se inicia un thread que simule una tarea programada del alojamiento.
        if path=='/api/data' and result.get('accounts'):
            moment=time.monotonic()
            with self.server.cutoff_lock:
                for account in result['accounts']:
                    ident=account['id']
                    if moment>=self.server.cutoff_next.get(ident,0):
                        app.materialize_cutoffs(conn,app.now_lima(),ident)
                        self.server.cutoff_next[ident]=moment+60
        return result


class WSGIApplication:
    def __init__(self,state):
        self.state=state

    def __call__(self,environ,start_response):
        handler=WSGIHandler(self.state,environ)
        if handler.command in ('GET','POST'):
            handler.dispatch(handler.command)
        elif handler.command=='HEAD' and not handler.path.startswith('/api/'):
            handler.dispatch('GET')
        else:
            try:
                handler.valid_host()
                handler.reply(405,{'error':'Usa GET o POST.'},extra={'Allow':'GET, POST'})
            except app.APIError as error:
                handler.reply(error.status,{'error':error.message})
        if handler.status is None:
            handler.reply(500,{'error':'No se pudo completar la solicitud.'})
        start_response(handler.status,handler.response_headers)
        return [] if handler.command=='HEAD' else [handler.response_body]


def create_application(db_path,allowed_hosts,secure_cookies=True,scenario='presentacion'):
    """Crea un callable WSGI sobre una BD existente en modo DELETE.

    No inicializa usuarios, no reemplaza claves, no crea sockets y no ejecuta
    serve_forever. Para una demo local sin TLS puede usarse secure_cookies=False;
    el despliegue público debe conservar el valor predeterminado True.
    """
    path=Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError('La base no existe. Ejecuta la preparación inicial antes de cargar WSGI.')
    domains=_hosts(allowed_hosts)
    conn=app.connect(path)
    try:
        required={'users','stores','accounts','purchases','obligations','payments','sessions','app_meta','cutoff_snapshots'}
        existing={row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not required.issubset(existing):
            raise ValueError('La base no está preparada para CuentaVecina. Ejecuta la preparación inicial.')
        if conn.execute('PRAGMA journal_mode').fetchone()[0].lower()!='delete':
            raise ValueError('El alojamiento requiere SQLite en modo DELETE; configúralo durante la preparación inicial.')
    finally:
        conn.close()
    return WSGIApplication(WSGIState(path,domains,secure_cookies,scenario))
