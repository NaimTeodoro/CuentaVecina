"""Modelo financiero académico de CuentaVecina: Decimal y convención 30E/360.

Las tasas ingresan como fracciones (2 % = Decimal('0.02')). El principal
matemático conserva precisión al calcular la cuota; el cronograma monetario
se registra en céntimos y su último pago concilia el saldo. Véase el informe.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

CENT = Decimal('0.01')
PERIODS = (1, 30, 60, 90, 180, 360)


def decimal(value):
    try:
        x = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError('Ingrese un número válido.') from None
    if not x.is_finite() or abs(x) > Decimal('1000000000000'):
        raise ValueError('El número está fuera del rango admitido.')
    return x


def money(value):
    return decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def days360(start, end):
    """30E/360: sustituir cada día 31 por 30; febrero mantiene su día."""
    a, b = as_date(start), as_date(end)
    if b < a:
        raise ValueError('La fecha final no puede ser anterior a la inicial.')
    return 360 * (b.year - a.year) + 30 * (b.month - a.month) + min(b.day, 30) - min(a.day, 30)


def add_months(value, count):
    d = as_date(value)
    y, m = divmod(d.year * 12 + d.month - 1 + count, 12)
    # Los días de corte y de pago del prototipo se limitan a 1..28.
    return date(y, m + 1, d.day)


def effective_rate(rate_type, value, period, capitalization, target_days):
    v = decimal(value)
    p, d = int(period), int(target_days)
    if v < 0 or v > 100 or p not in PERIODS or d < 0 or d > 36000:
        raise ValueError('Revise la tasa, su período y los días de cálculo.')
    with localcontext() as ctx:
        ctx.prec = 40
        if rate_type == 'EFECTIVA':
            return (1 + v) ** (Decimal(d) / Decimal(p)) - 1
        if rate_type == 'NOMINAL':
            if capitalization is None:
                raise ValueError('Una tasa nominal requiere su frecuencia de capitalización.')
            c = int(capitalization)
            if c not in PERIODS or c > p or p % c:
                raise ValueError('La capitalización debe dividir el período de la tasa nominal.')
            return (1 + v * Decimal(c) / Decimal(p)) ** (Decimal(d) / Decimal(c)) - 1
    raise ValueError('Seleccione tasa nominal o efectiva.')


def purchase_plan(capital, bought_at, conditions, mode, months=None):
    """Retorna datos reproducibles; el servicio valida roles, catálogo y cupo."""
    capital = money(capital)
    if capital <= 0:
        raise ValueError('El importe de la compra debe ser mayor que cero.')
    b = datetime.fromisoformat(str(bought_at)) if not isinstance(bought_at, datetime) else bought_at
    if b.tzinfo is not None:
        raise ValueError('Use fecha y hora local de Lima, sin sufijo de zona horaria.')
    cday, pday = int(conditions['cutoff_day']), int(conditions['payment_day'])
    if not 1 <= cday < pday <= 28:
        raise ValueError('En este prototipo corte y pago deben estar entre 1 y 28; el pago sigue al corte.')
    cutoff_time = str(conditions.get('cutoff_time', '23:59:59'))
    cut = datetime.fromisoformat(f'{b.year:04d}-{b.month:02d}-{cday:02d}T{cutoff_time}')
    base = date(b.year, b.month, pday)
    if b > cut:
        nc = add_months(cut.date(), 1)
        cut = datetime.combine(nc, cut.time())
        base = add_months(base, 1)
    d = days360(b, base)
    rate_args = (conditions['rate_type'], conditions['rate_value'], conditions['rate_period'], conditions.get('rate_cap'))
    with localcontext() as ctx:
        ctx.prec = 40
        i = effective_rate(*rate_args, 30)
        idays = effective_rate(*rate_args, d)
        result = {'capital': str(capital), 'cutoff_at': cut.isoformat(),
                  'base_payment_date': base.isoformat(), 'days_financed': d,
                  'effective_monthly_rate': str(i), 'effective_period_rate': str(idays)}
        if mode == 'AL_CORTE':
            interest = money(capital * idays)
            pay = capital + interest
            result.update(grace_days=0, grace_interest='0.00', financed_capital=str(capital),
                          mathematical_principal=str(capital), regular_payment=str(pay),
                          schedule=[{'number': 1, 'due_date': base.isoformat(),
                                     'opening': str(capital), 'interest': str(interest),
                                     'amortization': str(capital), 'payment': str(pay), 'closing': '0.00'}])
            return result
        if mode != 'CUOTAS':
            raise ValueError('Seleccione pago al corte o cuotas mensuales.')
        n = int(months or 0)
        if not 1 <= n <= min(36, int(conditions.get('max_months', 36))):
            raise ValueError('El número de cuotas excede el plazo autorizado.')
        exact_principal = capital * (1 + idays)
        principal = money(exact_principal)
        exact_payment = exact_principal / n if i == 0 else exact_principal * i / (1 - (1 + i) ** (-n))
        regular = money(exact_payment)
        balance, rows = principal, []
        for k in range(1, n + 1):
            interest = money(balance * i)
            payment = regular if k < n else balance + interest
            amortization = payment - interest
            closing = balance - amortization
            if amortization <= 0 or closing < 0:
                raise ValueError('Importe demasiado pequeño para ese plazo: reduzca las cuotas.')
            rows.append({'number': k, 'due_date': add_months(base, k).isoformat(),
                         'opening': str(balance), 'interest': str(interest),
                         'amortization': str(amortization), 'payment': str(payment), 'closing': str(closing)})
            balance = closing
        result.update(grace_days=d, grace_interest=str(principal-capital),
                      financed_capital=str(principal), mathematical_principal=str(exact_principal),
                      exact_payment=str(exact_payment), regular_payment=str(regular), schedule=rows)
        return result
