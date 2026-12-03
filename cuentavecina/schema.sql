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
CREATE UNIQUE INDEX IF NOT EXISTS users_username ON users(username COLLATE NOCASE) WHERE username IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS products_code ON products(store_id,code COLLATE NOCASE) WHERE code<>'';
