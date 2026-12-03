"""Pruebas reproducibles sin dependencias: python -m unittest -v test_app.

Usa SQLite temporal y nunca modifica data/ de la demo. Las referencias se
calcularon independientemente y están en tests/reference_cases.json.
"""
import http.cookiejar
import importlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from decimal import Decimal as D
import finance

ROOT = Path(__file__).resolve().parent
REFERENCE = json.loads((ROOT / 'tests/reference_cases.json').read_text(encoding='utf-8'))
CASES = {c['id']: c for c in REFERENCE['casos']}
PASSWORD = 'CuentaVecina2026!'
PNG = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Zr2sAAAAASUVORK5CYII='


def conditions(**updates):
    cfg = dict(rate_type='EFECTIVA', rate_value='0.02', rate_period=30, rate_cap=None,
               mora_type='EFECTIVA', mora_value='0.03', mora_period=30, mora_cap=None,
               cutoff_day=20, cutoff_time='23:59:59', payment_day=26, max_months=3,
               credit_limit='500.00', currency='PEN')
    cfg.update(updates)
    return cfg


class FinancialModelTests(unittest.TestCase):
    def check_schedule(self, plan, case):
        exp = CASES[case]['esperado']
        self.assertEqual(plan['financed_capital'], exp['principal_registrado'])
        self.assertEqual(plan['regular_payment'], exp['cuota_regular'])
        self.assertEqual(plan['grace_days'], exp['dias_gracia'])
        mapping = dict(number='numero', due_date='fecha', opening='saldo_inicial',
                       interest='interes', payment='cuota', amortization='amortizacion', closing='saldo_final')
        self.assertEqual(len(plan['schedule']), len(exp['cronograma']))
        for row, expected in zip(plan['schedule'], exp['cronograma']):
            for a, b in mapping.items():
                self.assertEqual(row[a], expected[b], (case, row['number'], a))
            self.assertEqual(D(row['payment']), D(row['interest']) + D(row['amortization']))
            self.assertEqual(D(row['closing']), D(row['opening']) - D(row['amortization']))
        self.assertEqual(sum(D(r['amortization']) for r in plan['schedule']), D(plan['financed_capital']))
        self.assertEqual(plan['schedule'][-1]['closing'], '0.00')

    def test_case_a_single_payment_and_five_days_of_mora(self):
        plan = finance.purchase_plan('100', '2026-09-15T10:00:00', conditions(), 'AL_CORTE')
        exp = CASES['A']['esperado']
        self.assertEqual(plan['days_financed'], exp['dias_compensatorios'])
        self.assertEqual(plan['schedule'][0]['interest'], exp['interes_compensatorio'])
        self.assertEqual(plan['schedule'][0]['payment'], exp['base_mora'])
        days = finance.days360('2026-09-26', '2026-10-01')
        self.assertEqual(days, 5)
        mora = finance.money(D(exp['base_mora']) * finance.effective_rate('EFECTIVA', '.03', 30, None, days))
        self.assertEqual(str(mora), exp['mora'])
        self.assertEqual(str(D(exp['base_mora']) + mora), exp['total_exigible'])

    def test_case_b_french_grace_final_cent(self):
        self.check_schedule(finance.purchase_plan('300', '2026-09-15T10:00:00', conditions(), 'CUOTAS', 3), 'B')

    def test_case_c_nominal_post_cutoff_new_year(self):
        cfg = conditions(rate_type='NOMINAL', rate_value='.24', rate_period=360, rate_cap=30)
        plan = finance.purchase_plan('300', '2026-09-21T10:00:00', cfg, 'CUOTAS', 3)
        self.check_schedule(plan, 'C')
        self.assertEqual(plan['base_payment_date'], '2026-10-26')
        self.assertEqual(plan['cutoff_at'], '2026-10-20T23:59:59')

    def test_case_d_zero_rate(self):
        plan = finance.purchase_plan('100', '2026-09-15T10:00:00', conditions(rate_value='0'), 'CUOTAS', 3)
        self.check_schedule(plan, 'D')

    def test_nominal_effective_equivalence(self):
        cfg = conditions(rate_type='NOMINAL', rate_value='.24', rate_period=360, rate_cap=30)
        effective = finance.purchase_plan('300', '2026-09-15T10:00:00', conditions(), 'CUOTAS', 3)
        nominal = finance.purchase_plan('300', '2026-09-15T10:00:00', cfg, 'CUOTAS', 3)
        self.assertEqual(effective['schedule'], nominal['schedule'])
        tem = finance.effective_rate('EFECTIVA', '.24', 360, None, 30)
        self.assertNotEqual(tem, D('.02'))
        self.assertAlmostEqual(tem, D(REFERENCE['comparacion_tasas']['TEA24_TEM_fraccion']), places=35)

    def test_inclusive_cutoff_timestamp(self):
        cfg = conditions(cutoff_time='18:00:00')
        a = finance.purchase_plan('300', '2026-09-20T18:00:00', cfg, 'CUOTAS', 3)
        b = finance.purchase_plan('300', '2026-09-20T18:00:01', cfg, 'CUOTAS', 3)
        self.assertEqual((a['base_payment_date'], a['grace_days']), ('2026-09-26', 6))
        self.assertEqual((b['base_payment_date'], b['grace_days']), ('2026-10-26', 36))

    def test_day_convention_and_invalid_values(self):
        self.assertEqual(finance.days360('2026-01-31', '2026-02-28'), 28)
        self.assertEqual(finance.days360('2026-09-26', '2026-09-26'), 0)
        with self.assertRaises(ValueError):
            finance.days360('2026-10-01', '2026-09-26')
        for value in ['NaN', 'Infinity', '-Infinity', 'número']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                finance.decimal(value)
        with self.assertRaises(ValueError):
            finance.effective_rate('NOMINAL', '.24', 360, None, 30)
        with self.assertRaises(ValueError):
            finance.purchase_plan('100', '2026-09-15T10:00:00', conditions(), 'CUOTAS', 4)


class Client:
    def __init__(self, base):
        self.base, self.csrf = base, None
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def request(self, method, path, payload=None, csrf=True):
        headers = {'Accept': 'application/json'}
        body = None if payload is None else json.dumps(payload).encode('utf-8')
        if body is not None:
            headers['Content-Type'] = 'application/json'
        if csrf and self.csrf:
            headers['X-CSRF-Token'] = self.csrf
        request = urllib.request.Request(self.base + path, data=body, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=10) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                result = json.loads(raw)
            except json.JSONDecodeError:
                result = {'raw': raw.decode('utf-8', errors='replace')}
            return error.code, result

    def login(self, email):
        status, result = self.request('POST', '/api/login', {'email': email, 'password': PASSWORD}, csrf=False)
        if status != 200:
            raise AssertionError(f'Login: {status}: {result}')
        self.csrf = result['csrf_token']
        if result['user'].get('must_change_password'):
            status, result = self.request('POST', '/api/change-password', {'current_password': PASSWORD, 'new_password': PASSWORD+'Actualizada'})
            if status != 200:
                raise AssertionError(f'Cambio de clave inicial: {status}: {result}')
        return result


class APITests(unittest.TestCase):
    counter = 0

    @classmethod
    def setUpClass(cls):
        cls.backend = importlib.import_module('app')
        # Silenciar solo los accesos HTTP del servidor temporal; unittest conserva fallos.
        quiet_log = patch.object(cls.backend.Handler, 'log_message', return_value=None)
        quiet_log.start()
        cls.addClassCleanup(quiet_log.stop)
        cls.temp = tempfile.TemporaryDirectory(prefix='cuentavecina-tests-')
        cls.db = Path(cls.temp.name) / 'test.sqlite3'
        cls.backend.initialize_db(str(cls.db))
        cls.server = cls.backend.create_server(str(cls.db), host='127.0.0.1', port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.server.server_address[1]}'
        cls.admin = Client(cls.base)
        cls.admin.login('admin@cuentavecina.test')
        cls.store_ids, cls.managers, cls.product_ids = [], [], []
        for label in ['A', 'B']:
            email = f'manager{label.lower()}@test.invalid'
            status, result = cls.admin.request('POST', '/api/stores', dict(
                name=f'Tienda de pruebas {label}', activity='Bodega', address='Dirección ficticia',
                ruc='', admin_name=f'Administrador {label}', admin_email=email, admin_password=PASSWORD))
            if status not in (200, 201):
                raise AssertionError(f'Crear tienda: {status} {result}')
            manager = Client(cls.base)
            manager.login(email)
            status, data = manager.request('GET', '/api/data')
            store = next(s for s in data['stores'] if s['name'] == f'Tienda de pruebas {label}')
            cls.store_ids.append(store['id'])
            cls.managers.append(manager)
            product = dict(store_id=store['id'], name=f'Producto prueba {label}', kind='PRODUCTO',
                           description='Producto ficticio de pruebas.', brand='Prueba', supplier='',
                           unit='UNIDAD', currency='PEN', cash_price='95.00', credit_price='100.00',
                           image=PNG, allow_single=1, allow_installments=1)
            status, response = manager.request('POST', '/api/products', product)
            if status not in (200, 201):
                raise AssertionError(f'Crear producto: {status} {response}')
            status, data = manager.request('GET', '/api/data')
            cls.product_ids.append(next(p['id'] for p in data['products'] if p['name'] == product['name']))

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, 'server'):
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=5)
        if hasattr(cls, 'temp'):
            cls.temp.cleanup()

    def new_account(self, index=0, **updates):
        type(self).counter += 1
        serial = type(self).counter
        payload = dict(store_id=self.store_ids[index], client_name=f'Cliente Prueba {serial}',
                       email=f'client{serial}@test.invalid', password=PASSWORD,
                       document=str(81000000 + serial), address='Domicilio ficticio', phone='', **conditions())
        payload.update(updates)
        status, result = self.managers[index].request('POST', '/api/accounts', payload)
        self.assertIn(status, (200, 201), result)
        status, data = self.managers[index].request('GET', '/api/data')
        self.assertEqual(status, 200, data)
        return next(a for a in data['accounts'] if a['email'] == payload['email'])

    def purchase(self, account, index=0, mode='AL_CORTE', quantity='1', bought_at='2026-09-15T10:00:00', months=None):
        return dict(account_id=account['id'], bought_at=bought_at, mode=mode, months=months,
                    items=[dict(product_id=self.product_ids[index], quantity=quantity)])

    def buy(self, account, **kwargs):
        status, result = self.managers[kwargs.get('index', 0)].request('POST', '/api/purchases', self.purchase(account, **kwargs))
        self.assertIn(status, (200, 201), result)
        return result

    def statement(self, account, as_of='2026-10-01'):
        status, result = self.managers[0].request('GET', f"/api/accounts/{account['id']}/statement?as_of={as_of}")
        self.assertEqual(status, 200, result)
        return result

    def test_authentication_and_csrf(self):
        guest = Client(self.base)
        status, result = guest.request('GET', '/api/data')
        self.assertEqual(status, 401, result)
        status, result = guest.request('POST', '/api/login', dict(email='admin@cuentavecina.test', password='incorrecta'), csrf=False)
        self.assertEqual(status, 401, result)
        account = self.new_account()
        status, result = self.managers[0].request('POST', '/api/purchases', self.purchase(account), csrf=False)
        self.assertEqual(status, 403, result)

    def test_store_isolation_and_wrong_product(self):
        a, b = self.new_account(), self.new_account(1)
        status, data = self.managers[0].request('GET', '/api/data')
        self.assertEqual(status, 200)
        self.assertNotIn(b['id'], [a['id'] for a in data['accounts']])
        self.assertNotIn(self.product_ids[1], [p['id'] for p in data['products']])
        status, result = self.managers[0].request('GET', f"/api/accounts/{b['id']}/statement?as_of=2026-10-01")
        self.assertIn(status, (403, 404), result)
        payload = self.purchase(a)
        payload['items'][0]['product_id'] = self.product_ids[1]
        status, result = self.managers[0].request('POST', '/api/purchases', payload)
        self.assertIn(status, (400, 403, 404), result)

    def test_preview_has_no_write_then_case_b_commit(self):
        account = self.new_account()
        payload = self.purchase(account, mode='CUOTAS', months=3, quantity='3')
        status, before = self.managers[0].request('GET', '/api/data')
        status, preview = self.managers[0].request('POST', '/api/purchases/preview', payload)
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview['financed_capital'], '302.19')
        self.assertEqual([r['payment'] for r in preview['schedule']], ['104.78', '104.78', '104.79'])
        status, after = self.managers[0].request('GET', '/api/data')
        self.assertEqual(len(before['purchases']), len(after['purchases']))
        status, result = self.managers[0].request('POST', '/api/purchases', payload)
        self.assertIn(status, (200, 201), result)
        status, data = self.managers[0].request('GET', '/api/data')
        saved = next(a for a in data['accounts'] if a['id'] == account['id'])
        self.assertEqual(D(saved['principal_pending']), D('302.19'))
        self.assertEqual(D(saved['available']), D('197.81'))

    def test_limit_includes_capitalized_grace(self):
        account = self.new_account(credit_limit='300.00')
        payload = self.purchase(account, mode='CUOTAS', months=3, quantity='3')
        status, result = self.managers[0].request('POST', '/api/purchases', payload)
        self.assertEqual(status, 400, result)
        status, data = self.managers[0].request('GET', '/api/data')
        self.assertFalse(any(p['account_id'] == account['id'] for p in data['purchases']))

    def test_nominal_post_cutoff_case_c(self):
        account = self.new_account(rate_type='NOMINAL', rate_value='.24', rate_period=360, rate_cap=30)
        payload = self.purchase(account, mode='CUOTAS', months=3, quantity='3', bought_at='2026-09-21T10:00:00')
        status, preview = self.managers[0].request('POST', '/api/purchases/preview', payload)
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview['grace_days'], 35)
        self.assertEqual(preview['financed_capital'], '307.01')
        self.assertEqual([r['due_date'] for r in preview['schedule']], ['2026-11-26', '2026-12-26', '2027-01-26'])
        self.assertEqual([r['payment'] for r in preview['schedule']], ['106.46', '106.46', '106.45'])

    def test_partial_full_and_duplicate_payment(self):
        account = self.new_account()
        self.buy(account)
        statement = self.statement(account)
        self.assertEqual(D(statement['total_due']), D('101.23'))
        self.assertEqual(D(statement['total_mora']), D('.50'))
        pay = dict(account_id=account['id'], paid_at='2026-10-01', amount='101.22', method='EFECTIVO', reference='')
        status, result = self.managers[0].request('POST', '/api/payments', pay)
        self.assertEqual(status, 400, result)
        self.assertEqual(D(self.statement(account)['total_due']), D('101.23'))
        pay['amount'] = '101.23'
        status, result = self.managers[0].request('POST', '/api/payments', pay)
        self.assertIn(status, (200, 201), result)
        paid = self.statement(account)
        self.assertEqual(D(paid['total_due']), D('0'))
        self.assertEqual(D(paid['principal_pending']), D('0'))
        status, result = self.managers[0].request('POST', '/api/payments', pay)
        self.assertEqual(status, 400, result)
        status, data = self.managers[0].request('GET', '/api/data')
        self.assertEqual(len([p for p in data['payments'] if p['account_id'] == account['id']]), 1)

    def test_client_is_read_only_and_scoped(self):
        account, another = self.new_account(), self.new_account()
        client = Client(self.base)
        client.login(account['email'])
        status, data = client.request('GET', '/api/data')
        self.assertEqual(status, 200, data)
        self.assertIn(account['id'], [a['id'] for a in data['accounts']])
        self.assertNotIn(another['id'], [a['id'] for a in data['accounts']])
        status, result = client.request('POST', '/api/purchases', self.purchase(account))
        self.assertEqual(status, 403, result)
        status, result = client.request('GET', f"/api/accounts/{another['id']}/statement?as_of=2026-10-01")
        self.assertIn(status, (403, 404), result)

    def test_historical_conditions_are_preserved(self):
        account = self.new_account()
        self.buy(account)
        status, result = self.managers[0].request('POST', f"/api/accounts/{account['id']}/conditions", conditions(rate_value='.05', mora_value='.06'))
        self.assertIn(status, (200, 201), result)
        self.assertEqual(D(self.statement(account)['total_due']), D('101.23'))

    def test_system_administrator_has_no_financial_access(self):
        account = self.new_account()
        self.buy(account)
        status, data = self.admin.request('GET', '/api/data')
        self.assertEqual(status, 200, data)
        for collection in ('accounts', 'purchases', 'obligations', 'payments'):
            self.assertEqual(data[collection], [], collection)
        status, result = self.admin.request('GET', f"/api/accounts/{account['id']}/statement?as_of=2026-10-01")
        self.assertIn(status, (403, 404), result)

    def test_inactive_account_blocks_new_credit_but_accepts_existing_debt(self):
        account = self.new_account()
        self.buy(account)
        status, result = self.managers[0].request('POST', f"/api/accounts/{account['id']}/toggle", {'active': 0})
        self.assertEqual(status, 200, result)
        status, result = self.managers[0].request('POST', '/api/purchases', self.purchase(account))
        self.assertEqual(status, 400, result)
        pay = dict(account_id=account['id'], paid_at='2026-10-01', amount='101.23', method='EFECTIVO', reference='')
        status, result = self.managers[0].request('POST', '/api/payments', pay)
        self.assertEqual(status, 200, result)
        self.assertEqual(D(self.statement(account)['total_due']), D('0'))

    def test_database_reopen_preserves_transactions(self):
        account = self.new_account()
        self.buy(account)
        self.backend.initialize_db(str(self.db))
        import sqlite3
        with sqlite3.connect(self.db) as connection:
            count = connection.execute('SELECT COUNT(*) FROM purchases WHERE account_id = ?', (account['id'],)).fetchone()[0]
            self.assertEqual(count, 1)
        status, data = self.managers[0].request('GET', '/api/data')
        self.assertEqual(len([p for p in data['purchases'] if p['account_id'] == account['id']]), 1)

    def test_cutoff_projects_payment_excludes_later_purchase_and_is_idempotent(self):
        account = self.new_account()
        self.buy(account, bought_at='2026-09-15T10:00:00')
        self.buy(account, bought_at='2026-09-21T10:00:00')
        connection = self.backend.connect(str(self.db))
        try:
            before = connection.execute('SELECT COUNT(*) FROM obligations WHERE account_id=?', (account['id'],)).fetchone()[0]
            self.backend.materialize_cutoffs(connection, current_datetime='2026-09-20T23:59:59', account_id=account['id'])
            connection.commit()
            snapshots = connection.execute(
                "SELECT payload FROM cutoff_snapshots WHERE account_id=? AND cutoff_at LIKE '2026-09-20%'",
                (account['id'],)).fetchall()
            self.assertEqual(len(snapshots), 1)
            state = json.loads(snapshots[0]['payload'])
            self.assertEqual(D(state['total_due']), D('100.73'))
            self.assertEqual(state['payment_date'], '2026-09-26')
            self.assertTrue(state['projection'])
            self.assertEqual(len(state['rows']), 1)
            self.assertEqual(state['rows'][0]['bought_at'][:10], '2026-09-15')
            self.assertEqual(self.backend.materialize_cutoffs(connection, current_datetime='2026-09-20T23:59:59', account_id=account['id']), 0)
            connection.commit()
            after = connection.execute('SELECT COUNT(*) FROM obligations WHERE account_id=?', (account['id'],)).fetchone()[0]
            self.assertEqual(before, after)
        finally:
            connection.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
