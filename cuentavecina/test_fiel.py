"""Pruebas de escenarios, aliases y fichas de la versión fiel.
Ejecutar: python -m unittest -v test_app test_fiel
"""
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import app
from test_app import Client, PASSWORD, conditions


class FaithfulAPITests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='cuentavecina-fiel-')
        self.addCleanup(self.temp.cleanup)
        self.quiet=patch.object(app.Handler,'log_message',return_value=None)
        self.quiet.start(); self.addCleanup(self.quiet.stop)
        self.servers=[]
        self.addCleanup(self.close_servers)

    def close_servers(self):
        for server,thread in self.servers:
            server.shutdown();server.server_close();thread.join(timeout=2)

    def start(self,scenario='pago-unico'):
        path=Path(self.temp.name)/(scenario+'.sqlite3')
        server=app.create_server(path,port=0,scenario=scenario)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.servers.append((server,thread))
        base=f'http://127.0.0.1:{server.server_port}'
        return server,path,base

    def client(self,base,identifier):
        c=Client(base)
        status,result=c.request('POST','/api/login',{'username':identifier,'password':PASSWORD},csrf=False)
        self.assertEqual(status,200,result)
        c.csrf=result['csrf_token']
        return c

    def test_seed_exact_alias_login_and_email_compatibility(self):
        server,path,base=self.start()
        manager=self.client(base,'encuentro.admin')
        status,data=manager.request('GET','/api/data')
        self.assertEqual(status,200)
        self.assertEqual(data['scenario'],'pago-unico')
        self.assertEqual(data['user']['name'],'Luis Ramírez')
        self.assertEqual(data['stores'][0]['name'],'Bodega El Encuentro')
        self.assertEqual(data['stores'][0]['phone'],'999 999 999')
        acct=data['accounts'][0]
        self.assertEqual((acct['client_name'],acct['username'],acct['document'],acct['district']),('Ana Torres','ana.torres','00000000','Los Olivos, Lima'))
        self.assertEqual((acct['credit_limit'],acct['max_months'],acct['mora_value'],acct['available']),('500.00',3,'0.03','400.00'))
        product=data['products'][0]
        self.assertEqual((product['code'],product['name'],product['cash_price'],product['credit_price']),('PROD-001','Canasta de abarrotes','95.00','100.00'))
        email=Client(base);logged=email.login('tienda@example.test')
        self.assertEqual(logged['user']['id'],data['user']['id'])
        customer=self.client(base,'ana.torres')
        status,result=customer.request('POST','/api/products/1',{'name':'Cambio no autorizado'})
        self.assertEqual(status,403,result)

    def test_independent_scenarios_and_persisted_cutoff_after_payment(self):
        for scenario,purchases,payments,pending in [('pago-unico',1,0,'100.00'),('cuotas',0,0,'0.00'),('pagado',1,1,'0.00')]:
            server,path,base=self.start(scenario)
            manager=self.client(base,'encuentro.admin')
            status,data=manager.request('GET','/api/data')
            self.assertEqual(len(data['purchases']),purchases)
            self.assertEqual(len(data['payments']),payments)
            self.assertEqual(data['accounts'][0]['principal_pending'],pending)
            app.initialize_db(path,scenario=scenario)
            status,again=manager.request('GET','/api/data')
            self.assertEqual(len(again['purchases']),purchases)
            if scenario=='pagado':
                self.assertEqual(data['payments'][0]['amount'],'101.23')
                self.assertEqual(data['payments'][0]['reference'],'REC-0001')
                self.assertEqual(data['obligations'][0]['status'],'PAGADA')
                status,reports=manager.request('GET','/api/accounts/1/cutoffs?period=2026-09')
                self.assertEqual(status,200,reports)
                self.assertEqual(reports['cutoffs'][0]['payload']['total_due'],'100.73')

    def test_case_b_preview_stays_independent(self):
        server,path,base=self.start('cuotas')
        manager=self.client(base,'encuentro.admin')
        status,plan=manager.request('POST','/api/purchases/preview',{'account_id':1,'bought_at':'2026-09-15T10:00:00','mode':'CUOTAS','months':3,'items':[{'product_id':1,'quantity':'3'}]})
        self.assertEqual(status,200,plan)
        self.assertEqual((plan['capital'],plan['financed_capital'],plan['grace_days'],plan['available_after']),('300.00','302.19',11,'197.81'))
        self.assertEqual([r['payment'] for r in plan['schedule']],['104.78','104.78','104.79'])
        self.assertEqual(manager.request('GET','/api/data')[1]['purchases'],[])

    def test_store_product_and_client_edit_preserve_purchase(self):
        server,path,base=self.start()
        admin=self.client(base,'admin.sistema')
        status,result=admin.request('POST','/api/stores/1',{'admin_name':'Luis Ramírez Actualizado','phone':'888 888 888','address':'Los Olivos, Lima'})
        self.assertEqual(status,200,result)
        manager=self.client(base,'encuentro.admin')
        status,result=manager.request('POST','/api/products/1',{'name':'Canasta actualizada','credit_price':'110.00'})
        self.assertEqual(status,200,result)
        status,result=manager.request('POST','/api/accounts/1/profile',{'district':'Independencia, Lima','phone':'777 777 777','username':'ana.nueva'})
        self.assertEqual(status,200,result)
        status,data=manager.request('GET','/api/data')
        self.assertEqual(data['products'][0]['credit_price'],'110.00')
        self.assertEqual(data['purchases'][0]['items'][0]['unit_price'],'100.00')
        self.assertEqual(data['purchases'][0]['items'][0]['name'],'Canasta de abarrotes')
        self.assertEqual(data['accounts'][0]['username'],'ana.nueva')
        self.client(base,'ana.nueva')
        status,result=manager.request('POST','/api/accounts/1/profile',{'username':'encuentro.admin'})
        self.assertEqual(status,400,result)

    def test_new_user_must_change_initial_password(self):
        server,path,base=self.start()
        admin=self.client(base,'admin.sistema')
        status,result=admin.request('POST','/api/stores',{'name':'Nueva tienda','activity':'Bodega','address':'Dirección ficticia','ruc':'','admin_name':'Comerciante nuevo','admin_email':'nuevo@example.test','admin_username':'nuevo.admin','admin_password':PASSWORD})
        self.assertEqual(status,200,result)
        new=Client(base)
        status,result=new.request('POST','/api/login',{'username':'nuevo.admin','password':PASSWORD},csrf=False)
        self.assertEqual(status,200,result)
        self.assertEqual(result['user']['must_change_password'],1)
        new.csrf=result['csrf_token']
        self.assertEqual(new.request('GET','/api/data')[0],403)
        status,result=new.request('POST','/api/change-password',{'current_password':PASSWORD,'new_password':PASSWORD})
        self.assertEqual(status,400,result)
        status,result=new.request('POST','/api/change-password',{'current_password':PASSWORD,'new_password':PASSWORD+'Nueva'})
        self.assertEqual(status,200,result)
        self.assertEqual(result['user']['must_change_password'],0)
        self.assertEqual(new.request('GET','/api/data')[0],200)
        status,result=new.request('POST','/api/login',{'username':'nuevo.admin','password':PASSWORD},csrf=False)
        self.assertEqual(status,401,result)

    def test_scenario_sessions_do_not_overwrite_other_ports(self):
        first,p1,base1=self.start('pago-unico')
        second,p2,base2=self.start('cuotas')
        browser=self.client(base1,'encuentro.admin')
        csrf1=browser.csrf
        browser.base=base2
        browser.login('encuentro.admin')
        self.assertEqual(browser.request('GET','/api/data')[1]['scenario'],'cuotas')
        browser.base=base1;browser.csrf=csrf1
        self.assertEqual(browser.request('GET','/api/data')[1]['scenario'],'pago-unico')
        status,result=browser.request('POST','/api/purchases/preview',{'account_id':1,'bought_at':'2026-09-15T10:00:00','mode':'AL_CORTE','items':[{'product_id':1,'quantity':'1'}]})
        self.assertEqual(status,200,result)
        names={c.name for c in browser.cookies}
        self.assertIn(f'cv_session_{first.server_port}',names)
        self.assertIn(f'cv_session_{second.server_port}',names)

    def test_seed_prevents_overwriting_an_existing_scenario(self):
        server,path,base=self.start('pago-unico')
        with self.assertRaises(ValueError):
            app.initialize_db(path,scenario='cuotas')
        with app.connect(path) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM purchases').fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT value FROM app_meta WHERE key='scenario'").fetchone()[0],'pago-unico')

    def test_legacy_database_migrates_usernames_without_changing_records(self):
        path=Path(self.temp.name)/'legacy.sqlite3'
        legacy=app.SCHEMA.replace(' username TEXT COLLATE NOCASE,','').replace(" phone TEXT NOT NULL DEFAULT '',",'').replace(" code TEXT NOT NULL DEFAULT '',",'').replace(" document_type TEXT NOT NULL DEFAULT 'DNI',",'').replace(" district TEXT NOT NULL DEFAULT '',",'')
        conn=sqlite3.connect(path)
        conn.executescript(legacy)
        conn.execute("INSERT INTO users(email,name,password_hash,role) VALUES(?,?,?,?)",('legacy@example.test','Usuario anterior',app.password_hash(PASSWORD),'ADMIN_SISTEMA'))
        conn.commit();conn.close()
        app.initialize_db(path)
        with app.connect(path) as conn:
            row=conn.execute('SELECT * FROM users').fetchone()
            self.assertEqual((row['email'],row['name'],row['username']),('legacy@example.test','Usuario anterior','legacy'))
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM users').fetchone()[0],1)
            self.assertTrue(app.password_ok(PASSWORD,row['password_hash']))


if __name__=='__main__':
    unittest.main()
