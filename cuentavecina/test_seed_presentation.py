"""Pruebas de la base única: python -m unittest -v test_seed_presentation."""

from datetime import date
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import app
from seed_presentation import seed_presentation


class PresentationSeedTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='cv-presentacion-')
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'presentacion.sqlite3'
        self.password = 'ClavePrivadaDePrueba2026!'

    def seed(self):
        return seed_presentation(self.path, self.password)

    def connection(self):
        conn = app.connect(self.path)
        self.addCleanup(conn.close)
        return conn

    def accounts(self, conn):
        return {
            row['username']: row for row in conn.execute(
                '''SELECT a.*,u.username FROM accounts a JOIN users u
                   ON u.id=a.client_user_id ORDER BY a.id'''
            )
        }

    def manager(self, conn):
        return conn.execute(
            "SELECT * FROM users WHERE username='encuentro.admin'"
        ).fetchone()

    def counts(self, conn):
        tables = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )]
        return {table: conn.execute(
            f'SELECT COUNT(*) FROM "{table}"'
        ).fetchone()[0] for table in tables}

    def test_three_independent_cases_in_one_database(self):
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            cases = self.seed()
        self.assertEqual(output.getvalue(), '')
        self.assertEqual([p.name for p in self.path.parent.iterdir()], [self.path.name])
        conn = self.connection()
        self.assertEqual(conn.execute('PRAGMA journal_mode').fetchone()[0], 'delete')
        counts = self.counts(conn)
        for table, expected in {
            'stores': 1, 'products': 1, 'users': 5, 'accounts': 3,
            'purchases': 2, 'obligations': 2, 'payments': 1,
            'payment_allocations': 1, 'cutoff_snapshots': 2,
        }.items():
            self.assertEqual(counts[table], expected, table)
        self.assertEqual(conn.execute('SELECT name FROM stores').fetchone()[0],
                         'Bodega El Encuentro')
        self.assertEqual(conn.execute(
            "SELECT value FROM app_meta WHERE key='scenario'"
        ).fetchone()[0], 'presentacion')
        self.assertEqual(json.loads(conn.execute(
            "SELECT value FROM app_meta WHERE key='demo_cases'"
        ).fetchone()[0]), cases)
        self.assertEqual([(c['label'], c['kind']) for c in cases], [
            ('Pago único', 'single'), ('Compra en cuotas', 'installments'),
            ('Cuenta pagada', 'paid'),
        ])
        accounts = self.accounts(conn)
        self.assertEqual(set(accounts), {'ana.torres', 'ana.cuotas', 'ana.pagada'})
        self.assertEqual(len({a['id'] for a in accounts.values()}), 3)
        self.assertEqual(len({a['client_user_id'] for a in accounts.values()}), 3)
        self.assertEqual(len({a['store_id'] for a in accounts.values()}), 1)
        for alias, document in [('ana.torres', '00000000'),
                                ('ana.cuotas', '00000001'),
                                ('ana.pagada', '00000002')]:
            self.assertEqual(accounts[alias]['document'], document)
            self.assertEqual(accounts[alias]['client_name'], 'Ana Torres')
        self.assertEqual(accounts['ana.cuotas']['email'], 'ana.cuotas@example.test')
        self.assertEqual(accounts['ana.pagada']['email'], 'ana.pagada@example.test')
        for user in conn.execute('SELECT * FROM users'):
            self.assertTrue(app.password_ok(self.password, user['password_hash']))
            self.assertFalse(app.password_ok(app.DEMO_PASSWORD, user['password_hash']))
            self.assertEqual(user['must_change_password'], 0)
        self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_case_a_pending_and_case_c_paid_have_exact_amounts(self):
        self.seed()
        conn = self.connection()
        accounts = self.accounts(conn)
        pending = accounts['ana.torres']
        state = app.statement(conn, pending, date(2026, 9, 26))
        self.assertEqual((state['total_capital'], state['total_interest'],
                          state['total_mora'], state['total_due'], state['available']),
                         ('100.00', '0.73', '0.00', '100.73', '400.00'))
        late = app.statement(conn, pending, date(2026, 10, 1))
        self.assertEqual((late['total_mora'], late['total_due']), ('0.50', '101.23'))
        self.assertEqual(late['rows'][0]['status'], 'PENDIENTE')
        paid = accounts['ana.pagada']
        state = app.statement(conn, paid, date(2026, 10, 1))
        self.assertEqual((state['total_due'], state['principal_pending'],
                          state['available']), ('0.00', '0.00', '500.00'))
        self.assertEqual(state['rows'][0]['status'], 'PAGADA')
        payment = conn.execute('SELECT * FROM payments').fetchone()
        self.assertEqual((payment['account_id'], payment['amount'],
                          payment['paid_at'], payment['reference']),
                         (paid['id'], '101.23', '2026-10-01', 'REC-0001-PAGADO'))
        allocation = json.loads(payment['allocation'])
        self.assertEqual((allocation['capital'], allocation['interest'],
                          allocation['mora']), ('100.00', '0.73', '0.50'))
        for account in (pending, paid):
            snapshot = conn.execute(
                'SELECT payload FROM cutoff_snapshots WHERE account_id=?',
                (account['id'],),
            ).fetchone()
            self.assertEqual(json.loads(snapshot['payload'])['total_due'], '100.73')

    def test_case_b_starts_empty_and_can_buy_without_affecting_a_or_c(self):
        self.seed()
        conn = self.connection()
        accounts = self.accounts(conn)
        account = accounts['ana.cuotas']
        self.assertEqual(app.account_output(conn, account)['available'], '500.00')
        self.assertEqual(conn.execute(
            'SELECT COUNT(*) FROM purchases WHERE account_id=?', (account['id'],)
        ).fetchone()[0], 0)
        data = {
            'account_id': account['id'], 'bought_at': '2026-09-15T10:30:00',
            'mode': 'CUOTAS', 'months': 3,
            'items': [{'product_id': 1, 'quantity': '3'}],
        }
        preview = app.purchase_preview(conn, self.manager(conn), data)[1]
        self.assertEqual((preview['capital'], preview['financed_capital'],
                          preview['available_after'], preview['grace_days']),
                         ('300.00', '302.19', '197.81', 11))
        self.assertEqual([row['payment'] for row in preview['schedule']],
                         ['104.78', '104.78', '104.79'])
        with conn:
            app.record_purchase(conn, self.manager(conn), data)
        self.seed()
        self.assertEqual(app.account_output(conn, account)['available'], '197.81')
        self.assertEqual(app.account_output(conn, accounts['ana.torres'])['available'],
                         '400.00')
        self.assertEqual(app.account_output(conn, accounts['ana.pagada'])['available'],
                         '500.00')

    def test_reinitializing_preserves_counts_ids_passwords_and_file(self):
        cases = self.seed()
        conn = self.connection()
        counts = self.counts(conn)
        passwords = [tuple(row) for row in conn.execute(
            'SELECT id,password_hash FROM users ORDER BY id'
        )]
        before = self.path.read_bytes()
        self.assertEqual(seed_presentation(self.path, 'OtraClaveQueNoSeAplica!'), cases)
        self.assertEqual(self.counts(conn), counts)
        self.assertEqual([tuple(row) for row in conn.execute(
            'SELECT id,password_hash FROM users ORDER BY id'
        )], passwords)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], [self.path.name])

    def test_payment_a_reference_is_free_and_survives_reinitialization(self):
        self.seed()
        conn = self.connection()
        account = self.accounts(conn)['ana.torres']
        with conn:
            app.Handler.pay(None, conn, self.manager(conn), {
                'account_id': account['id'], 'paid_at': '2026-10-01',
                'amount': '101.23', 'method': 'EFECTIVO', 'reference': 'REC-0001',
            })
        counts = self.counts(conn)
        self.seed()
        self.assertEqual(self.counts(conn), counts)
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM accounts').fetchone()[0], 3)
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0], 2)
        self.assertEqual(app.statement(conn, account, date(2026, 10, 1))['total_due'],
                         '0.00')
        self.assertEqual({r[0] for r in conn.execute('SELECT reference FROM payments')},
                         {'REC-0001', 'REC-0001-PAGADO'})

    def test_foreign_scenario_and_unrelated_database_are_preserved(self):
        for scenario in ('pago-unico', 'cuotas', 'pagado'):
            with self.subTest(scenario=scenario):
                path = self.path.parent / (scenario + '.sqlite3')
                app.initialize_db(path, scenario, password=self.password,
                                  journal_mode='DELETE')
                before = path.read_bytes()
                with self.assertRaisesRegex(ValueError, 'no se modificó'):
                    seed_presentation(path, self.password)
                self.assertEqual(path.read_bytes(), before)
        unrelated = self.path.parent / 'otro.sqlite3'
        with sqlite3.connect(unrelated) as conn:
            conn.execute('CREATE TABLE notas (texto TEXT)')
            conn.execute('INSERT INTO notas VALUES (?)', ('Conservar',))
        before = unrelated.read_bytes()
        with self.assertRaises(ValueError):
            seed_presentation(unrelated, self.password)
        self.assertEqual(unrelated.read_bytes(), before)

    def test_incomplete_presentation_is_rejected_without_changes(self):
        self.seed()
        conn = self.connection()
        with conn:
            conn.execute("DELETE FROM app_meta WHERE key='demo_cases'")
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.seed()
        self.assertEqual(self.path.read_bytes(), before)

    def test_failed_build_and_invalid_password_leave_no_database(self):
        with self.assertRaises(app.APIError):
            seed_presentation(self.path, 'corta')
        self.assertFalse(self.path.exists())
        with patch.object(app.Handler, 'pay', side_effect=RuntimeError('Interrumpido')):
            with self.assertRaisesRegex(RuntimeError, 'Interrumpido'):
                self.seed()
        self.assertEqual(list(self.path.parent.iterdir()), [])
        self.seed()
        self.assertTrue(self.path.exists())


if __name__ == '__main__':
    unittest.main()
