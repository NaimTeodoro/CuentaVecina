"""Pruebas WSGI reales sin sockets: python -m unittest -v test_hosting."""
from http.cookies import SimpleCookie
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults
from wsgiref.validate import validator
import app
from hosting import create_application
from seed_presentation import seed_presentation

PASSWORD='PruebaWSGIPrivada2026!'
DOMAIN='cuentavecina-test.pythonanywhere.com'


class WSGIClient:
    def __init__(self,application,domain=DOMAIN):
        self.application=application;self.domain=domain;self.cookies={};self.csrf=None

    def request(self,method,path,payload=None,csrf=True,headers=None,scheme='https',host=None):
        body=b'' if payload is None else json.dumps(payload,ensure_ascii=False).encode('utf-8')
        resource,_,query=path.partition('?')
        environ={};setup_testing_defaults(environ)
        environ.update(REQUEST_METHOD=method,PATH_INFO=resource,QUERY_STRING=query,SCRIPT_NAME='',SERVER_NAME=host or self.domain,SERVER_PORT='443' if scheme=='https' else '80',SERVER_PROTOCOL='HTTP/1.1',REMOTE_ADDR='192.0.2.5',CONTENT_LENGTH=str(len(body)),CONTENT_TYPE='application/json' if payload is not None else '',HTTP_HOST=host or self.domain)
        environ['wsgi.url_scheme']=scheme;environ['wsgi.input']=io.BytesIO(body);environ['wsgi.errors']=io.StringIO()
        if self.cookies:environ['HTTP_COOKIE']='; '.join(f'{k}={v}' for k,v in self.cookies.items())
        if csrf and self.csrf:environ['HTTP_X_CSRF_TOKEN']=self.csrf
        for k,v in (headers or {}).items():environ['HTTP_'+k.upper().replace('-','_')]=v
        captured={}
        def start_response(status,response_headers,exc_info=None):
            captured['status']=int(status.split()[0]);captured['headers']=response_headers
        response=validator(self.application)(environ,start_response)
        try:raw=b''.join(response)
        finally:response.close()
        for name,value in captured['headers']:
            if name.lower()=='set-cookie':
                for key,morsel in SimpleCookie(value).items():
                    if morsel['max-age']=='0':self.cookies.pop(key,None)
                    else:self.cookies[key]=morsel.value
        ctype=next((v for k,v in captured['headers'] if k.lower()=='content-type'),'')
        result=json.loads(raw) if raw and ctype.startswith('application/json') else raw
        return captured['status'],result,captured['headers']

    def login(self,username,password=PASSWORD):
        status,data,headers=self.request('POST','/api/login',{'username':username,'password':password},csrf=False,headers={'Origin':'https://'+self.domain})
        if status!=200:raise AssertionError((status,data))
        self.csrf=data['csrf_token'];return data,headers


class HostingTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory(prefix='cv-wsgi-');self.addCleanup(self.directory.cleanup)
        self.db=Path(self.directory.name)/'presentacion.sqlite3'
        self.cases=seed_presentation(self.db,PASSWORD)
        self.application=create_application(self.db,[DOMAIN]);self.manager=WSGIClient(self.application)
        self.ids={x['kind']:x['account_id'] for x in self.cases}

    def test_factory_does_not_seed_open_socket_start_thread_or_change_database(self):
        before=self.db.read_bytes()
        with patch.object(app,'initialize_db',side_effect=AssertionError('No debe sembrar')),patch('socket.socket',side_effect=AssertionError('No debe abrir sockets')),patch('threading.Thread.start',side_effect=AssertionError('No debe iniciar threads')):
            loaded=create_application(self.db,[DOMAIN])
        self.assertTrue(callable(loaded));self.assertEqual(self.db.read_bytes(),before)
        missing=Path(self.directory.name)/'no_existe.db'
        with self.assertRaises(FileNotFoundError):create_application(missing,[DOMAIN])
        self.assertFalse(missing.exists())
        for hosts in ([],['*.pythonanywhere.com']):
            with self.assertRaises(ValueError):create_application(self.db,hosts)

    def test_login_cookie_csrf_logout_static_csp_and_private_paths(self):
        self.assertEqual(self.manager.request('GET','/api/data')[0],401)
        data,headers=self.manager.login('encuentro.admin')
        cookie=next(v for k,v in headers if k.lower()=='set-cookie')
        for token in ('__Host-cv_session=','Secure','HttpOnly','SameSite=Strict','Path=/'):self.assertIn(token,cookie)
        self.assertEqual(data['user']['role'],'ADMIN_TIENDA')
        self.assertEqual(self.manager.request('POST','/api/products/1/toggle',{'active':0},csrf=False)[0],403)
        status,html,headers=self.manager.request('GET','/')
        self.assertEqual(status,200);self.assertIn(b'CuentaVecina',html)
        self.assertIn("frame-ancestors 'none'",dict(headers)['Content-Security-Policy'])
        for path in ('/hosting.py','/data/presentacion.sqlite3','/config_private.py'):
            self.assertEqual(self.manager.request('GET',path)[0],404)
        status,result,headers=self.manager.request('POST','/api/logout',{})
        self.assertEqual(status,200,result);self.assertIn('Secure',next(v for k,v in headers if k=='Set-Cookie'))
        self.assertEqual(self.manager.cookies,{})
        self.assertIsNone(self.manager.request('GET','/api/session')[1]['user'])

    def test_host_https_origin_and_cross_site_validation(self):
        for kwargs in ({'host':'otro.pythonanywhere.com'},{'scheme':'http'},{'scheme':'http','headers':{'X-Forwarded-Proto':'https'}},{'headers':{'Origin':'https://otro.pythonanywhere.com'}},{'headers':{'Origin':'null'}},{'headers':{'Sec-Fetch-Site':'cross-site'}}):
            self.assertEqual(self.manager.request('GET','/api/session',**kwargs)[0],403,kwargs)
        self.assertEqual(self.manager.request('GET','/api/session',headers={'Origin':'https://'+DOMAIN})[0],200)
        self.assertEqual(self.manager.request('OPTIONS','/api/login')[0],405)
        self.assertEqual(self.manager.request('HEAD','/')[0],200)
        self.assertEqual(self.manager.request('GET','/',headers={'Sec-Fetch-Site':'cross-site'})[0],200)
        self.assertEqual(self.manager.request('HEAD','/',headers={'Sec-Fetch-Site':'cross-site'})[0],200)
        self.assertEqual(self.manager.request('POST','/api/login',{'username':'encuentro.admin','password':PASSWORD},csrf=False,headers={'Sec-Fetch-Site':'cross-site'})[0],403)

    def test_demo_cases_and_financial_permissions_are_scoped(self):
        self.manager.login('encuentro.admin')
        status,data,_=self.manager.request('GET','/api/data')
        self.assertEqual(status,200);self.assertEqual(data['scenario'],'presentacion');self.assertEqual(data['demo_cases'],self.cases)
        client=WSGIClient(self.application);client.login('ana.cuotas')
        status,data,_=client.request('GET','/api/data')
        self.assertEqual([x['account_id'] for x in data['demo_cases']],[self.ids['installments']]);self.assertEqual(len(data['accounts']),1)
        self.assertEqual(client.request('GET',f'/api/accounts/{self.ids["single"]}/statement')[0],403)
        self.assertEqual(client.request('POST','/api/purchases',{})[0],403)
        admin=WSGIClient(self.application);admin.login('admin.sistema')
        status,data,_=admin.request('GET','/api/data')
        self.assertEqual(data['demo_cases'],[]);self.assertEqual(data['accounts'],[])
        self.assertEqual(admin.request('GET',f'/api/accounts/{self.ids["single"]}/statement')[0],403)

    def test_installment_purchase_payment_and_restart_persistence(self):
        self.manager.login('encuentro.admin');aid=self.ids['installments']
        purchase={'account_id':aid,'bought_at':'2026-09-15T10:00:00','mode':'CUOTAS','months':3,'items':[{'product_id':1,'quantity':'3'}]}
        status,preview,_=self.manager.request('POST','/api/purchases/preview',purchase)
        self.assertEqual(status,200,preview)
        self.assertEqual((preview['capital'],preview['financed_capital'],preview['grace_days']),('300.00','302.19',11))
        self.assertEqual([x['payment'] for x in preview['schedule']],['104.78','104.78','104.79'])
        status,result,_=self.manager.request('POST','/api/purchases',purchase);self.assertEqual(status,200,result)
        status,statement,_=self.manager.request('GET',f'/api/accounts/{aid}/statement?as_of=2026-10-26')
        self.assertEqual(statement['total_due'],'104.78')
        payment={'account_id':aid,'paid_at':'2026-10-26','amount':'100.00','method':'EFECTIVO','reference':'WSGI-CUOTA-1'}
        self.assertEqual(self.manager.request('POST','/api/payments',payment)[0],400)
        payment['amount']='104.78'
        status,result,_=self.manager.request('POST','/api/payments',payment)
        self.assertEqual(status,200,result);self.assertEqual(result['obligations_paid'],1)
        self.manager.application=create_application(self.db,[DOMAIN])
        status,data,_=self.manager.request('GET','/api/data');self.assertEqual(status,200,data)
        rows=[x for x in data['obligations'] if x['account_id']==aid]
        self.assertEqual([x['status'] for x in rows],['PAGADA','PENDIENTE','PENDIENTE'])
        self.assertEqual(len([x for x in data['purchases'] if x['account_id']==aid]),1)
        self.assertEqual(self.manager.request('POST','/api/payments',payment)[0],400)
        with app.connect(self.db) as conn:
            self.assertEqual(conn.execute('PRAGMA journal_mode').fetchone()[0],'delete');self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_single_payment_mora_and_preserved_historical_cutoff(self):
        self.manager.login('encuentro.admin');aid=self.ids['single']
        status,state,_=self.manager.request('GET',f'/api/accounts/{aid}/statement?as_of=2026-10-01')
        self.assertEqual((state['total_due'],state['total_mora']),('101.23','0.50'))
        status,result,_=self.manager.request('POST','/api/payments',{'account_id':aid,'paid_at':'2026-10-01','amount':'101.23','method':'EFECTIVO','reference':'REC-0001'})
        self.assertEqual(status,200,result)
        status,result,_=self.manager.request('GET',f'/api/accounts/{aid}/cutoffs?period=2026-09')
        self.assertEqual(result['cutoffs'][0]['payload']['total_due'],'100.73');self.assertEqual(result['cutoffs'][0]['payload']['rows'][0]['status'],'PENDIENTE')
        client=WSGIClient(self.application);client.login('ana.torres')
        status,result,_=client.request('GET','/api/data')
        self.assertEqual(result['accounts'][0]['principal_pending'],'0.00');self.assertEqual(result['payments'][0]['amount'],'101.23')

    def test_first_access_password_change_through_wsgi(self):
        admin=WSGIClient(self.application);admin.login('admin.sistema')
        values={'name':'Otra tienda','activity':'Bodega','address':'Dirección ficticia','ruc':'','admin_name':'Otro administrador','admin_email':'otro@example.test','admin_username':'otro.admin','admin_password':PASSWORD}
        status,created,_=admin.request('POST','/api/stores',values);self.assertEqual(status,200,created)
        new=WSGIClient(self.application);user,_=new.login('otro.admin')
        self.assertEqual(user['user']['must_change_password'],1);self.assertEqual(new.request('GET','/api/data')[0],403)
        status,result,_=new.request('POST','/api/change-password',{'current_password':PASSWORD,'new_password':PASSWORD+'Nueva'});self.assertEqual(status,200,result)
        self.assertEqual(new.request('GET','/api/data')[1]['stores'][0]['id'],created['id'])
        self.assertEqual(new.request('GET',f'/api/accounts/{self.ids["single"]}/statement')[0],403)

    def test_nonsecure_mode_is_explicit_and_wal_is_rejected(self):
        insecure=WSGIClient(create_application(self.db,['localhost:8080'],secure_cookies=False),domain='localhost:8080')
        status,data,headers=insecure.request('POST','/api/login',{'username':'encuentro.admin','password':PASSWORD},csrf=False,scheme='http',headers={'Origin':'http://localhost:8080'})
        self.assertEqual(status,200,data);self.assertNotIn('; Secure',next(v for k,v in headers if k=='Set-Cookie'))
        with app.connect(self.db) as conn:conn.execute('PRAGMA journal_mode=WAL')
        with self.assertRaises(ValueError):create_application(self.db,[DOMAIN])


if __name__=='__main__':unittest.main()
