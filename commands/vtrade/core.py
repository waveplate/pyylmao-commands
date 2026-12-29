import os
import json
import time
import random
import string
import requests
from datetime import datetime
from rich.console import Console
from rich.theme import Theme

# -----------------------------------------------------------------------------
# Configuration & Constants (will be set by set_data_dir)
# -----------------------------------------------------------------------------

DATA_DIR = None
DB_FILE = None
PENDING_FILE = None

# Initialize Rich Console
custom_theme = Theme({
    "info": "cyan",
    "warning": "yellow",
    "error": "bold red",
    "success": "bold green",
    "header": "bold magenta underline",
    "value": "bold cyan",
    "money": "green",
    "loss": "red"
})
console = Console(theme=custom_theme, highlight=False)

# Currency & FX config
FX_FEE_PERCENT = 0.005
FX_CACHE_TTL = 300  # seconds
FX_CACHE = {}
BASE_FX_CURRENCY = 'USD'

# Graphing Constants
HEATMAP_ENABLED = True
COLOR_MIN_INDEX = 20
COLOR_MAX_INDEX = 80
COLOR_INDEX_INCREMENT = 12
BLOCK_CHARS = ["\u2581", "\u2582", "\u2583", "\u2584", "\u2585", "\u2586", "\u2587", "\u2588"]

# -----------------------------------------------------------------------------
# Data Directory Setup
# -----------------------------------------------------------------------------

def set_data_dir(path):
    """Set the data directory and file paths to the given path."""
    global DATA_DIR, DB_FILE, PENDING_FILE
    DATA_DIR = path
    DB_FILE = os.path.join(DATA_DIR, 'users.json')
    PENDING_FILE = os.path.join(DATA_DIR, 'pending.json')
    ensure_dir()

def ensure_dir():
    if DATA_DIR and not os.path.exists(DATA_DIR):
        os.makedirs(DATA_DIR)

# -----------------------------------------------------------------------------
# Data Persistence & Helpers
# -----------------------------------------------------------------------------

def print_irc(renderable, **kwargs):
    """
    Helper to render content for IRC using the custom console method and print it.
    Falls back to console.print if the method is missing (dev/safety).
    """
    if hasattr(console, 'render_irc'):
        try:
            irc_output = console.render_irc(renderable, **kwargs)
            if irc_output is not None:
                # Strip trailing newlines to prevent double spacing with print()
                print(str(irc_output).rstrip('\n'))
        except Exception as e:
             # Fallback if render_irc fails for some reason
             console.print(renderable, **kwargs)
    else:
        console.print(renderable, **kwargs)


def load_json(filepath):
    ensure_dir()
    if not os.path.exists(filepath):
        return {}
    try:
        with open(filepath, 'r') as f:
            return json.load(f)
    except Exception:
        return {}


def save_json(filepath, data):
    ensure_dir()
    with open(filepath, 'w') as f:
        json.dump(data, f, indent=4)


def get_user_key(username, hostname):
    return f"{username}@{hostname}"


def generate_code():
    return ''.join(random.choices(string.ascii_lowercase + string.digits, k=4))


def format_currency(val):
    color = "green" if val >= 0 else "red"
    return f"[{color}]${val:,.2f}[/{color}]"


def format_money(val, currency='USD', include_code=True):
    if val is None:
        val = 0.0
    currency = currency.upper()
    if currency == 'USD':
        formatted = format_currency(val)
        return f"{formatted}{' USD' if include_code else ''}"
    color = "green" if val >= 0 else "red"
    return f"[{color}]{val:,.2f} {currency}[/{color}]"


def get_balances(user):
    raw = user.get('balances')
    if isinstance(raw, dict):
        return dict(raw)
    return {'USD': float(user.get('cash', 0.0))}


def save_balances(user, balances):
    normalized = {k.upper(): float(v) for k, v in balances.items()}
    user['balances'] = normalized
    user['cash'] = normalized.get('USD', user.get('cash', 0.0))


def peek_portfolio_entry(user, ticker):
    raw = user['portfolio'].get(ticker)
    if raw is None:
        return None
    if isinstance(raw, dict):
        return {
            'qty': int(raw.get('qty', 0)),
            'currency': raw.get('currency', 'USD')
        }
    return {
        'qty': int(raw),
        'currency': 'USD'
    }


def ensure_portfolio_entry(user, ticker, currency):
    raw = user['portfolio'].get(ticker)
    if isinstance(raw, dict):
        entry = raw
    else:
        entry = {
            'qty': int(raw) if raw is not None else 0
        }
    entry['currency'] = currency
    entry['qty'] = int(entry.get('qty', 0))
    user['portfolio'][ticker] = entry
    return entry


def get_fx_rate(from_currency, to_currency):
    from_currency = from_currency.upper()
    to_currency = to_currency.upper()
    if from_currency == to_currency:
        return 1.0
    key = f"{from_currency}->{to_currency}"
    now = time.time()
    cached = FX_CACHE.get(key)
    if cached and (now - cached['ts'] < FX_CACHE_TTL):
        return cached['rate']
    url = f"https://api.fxratesapi.com/latest?base={from_currency}&currencies={to_currency}"
    try:
        resp = requests.get(url, timeout=5)
        resp.raise_for_status()
        data = resp.json()
        rate = data.get('rates', {}).get(to_currency)
        if rate is not None:
            FX_CACHE[key] = {'rate': rate, 'ts': now}
            return rate
    except Exception as exc:
        print(f"FX lookup failure ({from_currency}->{to_currency}): {exc}")
    return None

# -----------------------------------------------------------------------------
# Market Data Fetching
# -----------------------------------------------------------------------------

def get_market_data(ticker, range_interval="1d"):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range={range_interval}&interval=1d"
    headers = {"User-Agent": "Mozilla/5.0 (compatible; IRCBot/1.0)"}
    try:
        resp = requests.get(url, headers=headers, timeout=5)
        if resp.status_code != 200:
            return None, None, 'USD'
        data = resp.json()
        result = data.get("chart", {}).get("result", [])
        if not result:
            return None, None, 'USD'
        quote = result[0]
        meta = quote.get("meta", {})
        current_price = meta.get("regularMarketPrice")
        currency = meta.get('currency', 'USD')
        timestamps = quote.get("timestamp", [])
        indicators = quote.get("indicators", {}).get("quote", [{}])[0]
        closes = indicators.get("close", [])
        history = []
        if timestamps and closes:
            for ts, price in zip(timestamps, closes):
                if price is not None:
                    history.append({"ts": ts, "price": price})
        return current_price, history, currency
    except Exception as e:
        print(f"Error fetching {ticker}: {e}")
        return None, None, 'USD'

# -----------------------------------------------------------------------------
# Visualization Logic
# -----------------------------------------------------------------------------

def value_to_color(value, vmin, vmax):
    return ""

def render_graph(prices, timestamps, base_value=1000.0, height=4):
    if not prices:
        return ["No data available."]
    min_price = min(prices)
    max_price = max(prices)
    # Ensure height is at least 2
    height = max(2, height)
    
    inc = (max_price - min_price) / height if max_price != min_price else 1
    y_labels = [min_price + i * inc for i in range(height + 1)]
    max_label_width = max(len(f"${val:.0f}") for val in y_labels)
    columns = []
    col_colors = []
    for price in prices:
        color_code = "[green]" if price >= base_value else "[red]"
        col_colors.append(color_code)
        if max_price == min_price:
            full = height // 2
            frac = 0.5
        else:
            rel = (price - min_price) / inc
            rel = min(rel, height)
            full = int(rel)
            frac = rel - full
        col = []
        for r in range(height):
            if full >= height:
                cell = "\u2588"
            else:
                if r < full:
                    cell = "\u2588"
                elif r == full:
                    block_index = int(frac * 8)
                    block_index = min(block_index, 7)
                    cell = BLOCK_CHARS[block_index]
                else:
                    cell = " "
            col.append(cell)
        columns.append(col)
    output_lines = []
    for row in range(height - 1, -1, -1):
        label = f"${y_labels[row+1]:.0f}".rjust(max_label_width)
        line = f"[grey46]{label} [/grey46]"
        for idx, col in enumerate(columns):
            line += f"{col_colors[idx]}{col[row]}[/]"
        output_lines.append(line)
    total_width = max_label_width + 1 + len(prices)
    output_lines.append(f"[grey46]{'-' * total_width}[/grey46]")
    left_margin = max_label_width + 1
    label_chars = [' '] * len(prices)
    dates = [datetime.fromtimestamp(ts).strftime("%d") for ts in timestamps]
    for idx, day in enumerate(dates):
        if idx % 5 == 0:
            if idx < len(label_chars):
                label_chars[idx] = day[0]
            if idx + 1 < len(label_chars) and len(day) > 1:
                label_chars[idx+1] = day[1]
    output_lines.append(f"{' ' * left_margin}{''.join(label_chars)}")
    return output_lines

def format_pct_change(value):
    if value is None:
        return "[yellow]N/A[/yellow]"
    color = "green" if value >= 0 else "red"
    return f"[{color}]{value:+.2f}%[/{color}]"


def get_value_snapshot(sorted_daily, cash_value, target_date):
    best = None
    for date_obj, val in sorted_daily:
        if date_obj <= target_date:
            best = val
        else:
            break
    if best is None:
        return None
    return best + cash_value

# -----------------------------------------------------------------------------
# Moved Command Logic
# -----------------------------------------------------------------------------

def cmd_help():
    print_irc("[bold orange3]--- vTrade Help Menu ---[/]")
    print_irc("Welcome to vTrade! A simulated stock trading game. Start with $1000.")
    print_irc("")
    print_irc("[bold]1. Create Account:[/]")
    print_irc("   [cyan]!vtrade claim <alias>[/]  - Claim your initial $1000.")
    print_irc("")
    print_irc("[bold]2. Trading:[/]")
    print_irc("   [cyan]!vtrade buy <ticker> <amount> [convert][/]  - Request to buy stock (e.g., $TSLA). Add [bold]convert[/] to auto-convert USD to the stock's currency if needed.")
    print_irc("   [cyan]!vtrade sell <ticker> <amount> [convert][/] - Request to sell stock. Add [bold]convert[/] to convert proceeds back to USD for recording.")
    print_irc("   [grey50]* You will receive a 4-digit code to confirm trades.[/]")
    print_irc("   [cyan]!vtrade confirm <code>[/] - Finalize the transaction.")
    print_irc("")
    print_irc("[bold]3. Portfolio:[/]")
    print_irc("   [cyan]!vtrade <alias>[/] - View trading history and performance graph.")
    print_irc("   [cyan]!vtrade help[/]   - Show this menu.")
    print_irc("")
    print_irc("[bold]4. Currency:[/]")
    print_irc(f"   [cyan]!vtrade convert <from> <to> <amount>[/] - Convert currencies at {FX_FEE_PERCENT * 100:.2f}% fee.")
    print_irc("   [grey50]You can also use the [bold]convert[/][grey50] flag when trading foreign stocks to have USD automatically swapped.[/]")

def cmd_claim(args, user_key, db):
    if user_key in db:
        print_irc(f"[error]Error:[/] You already have an account identified by [bold]{user_key}[/].")
        return
    if len(args) < 2:
        print_irc(f"Usage: [bold]!vtrade claim <alias>[/]")
        return
    alias = args[1]
    for u, data in db.items():
        if data.get('alias', '').lower() == alias.lower():
            print_irc(f"[error]Error:[/] The alias [bold]{alias}[/] is already taken.")
            return
    db[user_key] = {
        "alias": alias,
        "cash": 1000.0,
        "balances": {'USD': 1000.0},
        "portfolio": {},
        "history": [],
        "created_at": time.time()
    }
    save_json(DB_FILE, db)
    print_irc(f"[success]Success![/] Account [bold]{alias}[/] created with {format_currency(1000.0)}.")

def cmd_convert(args, user_key, db):
    if user_key not in db:
        print_irc(f"[error]Error:[/] You need an account first. Use [bold]!vtrade claim <alias>[/].")
        return
    if len(args) < 4:
        print_irc(f"Usage: [bold]!vtrade convert <from> <to> <amount>[/]")
        return
    from_currency = args[1].upper()
    to_currency = args[2].upper()
    if from_currency == to_currency:
        print_irc(f"[error]Error:[/] You must pick two different currencies to convert between.")
        return
    try:
        amount = float(args[3])
        if amount <= 0:
            raise ValueError
    except ValueError:
        print_irc(f"[error]Error:[/] Amount must be a positive number.")
        return
    rate = get_fx_rate(from_currency, to_currency)
    if rate is None:
        print_irc(f"[error]Error:[/] Could not determine FX rate for {from_currency} -> {to_currency}.")
        return
    user = db[user_key]
    balances = get_balances(user)
    available = balances.get(from_currency, 0.0)
    if available < amount:
        print_irc(f"[error]Insufficient Funds.[/] {from_currency} Balance: {format_money(available, from_currency)}, Requested: {format_money(amount, from_currency)}.")
        return
    fee_amount = amount * FX_FEE_PERCENT
    net_source = amount - fee_amount
    received = net_source * rate
    balances[from_currency] = available - amount
    balances[to_currency] = balances.get(to_currency, 0.0) + received
    save_balances(user, balances)
    history_entry = {
        'timestamp': time.time(),
        'type': 'convert',
        'from': from_currency,
        'to': to_currency,
        'amount_from': amount,
        'fee': fee_amount,
        'rate': rate,
        'received': received
    }
    user.setdefault('history', []).append(history_entry)
    save_json(DB_FILE, db)
    print_irc(f"[success]Conversion Complete![/] {format_money(amount, from_currency)} -> {format_money(received, to_currency)} at {rate:.6f} (fee {format_money(fee_amount, from_currency)}).")

def cmd_confirm(args, user_key, db):
    if len(args) < 2:
        print_irc("Usage: !vtrade confirm <code>")
        return
    code = args[1]
    pending = load_json(PENDING_FILE)
    now = time.time()
    pending = {k: v for k, v in pending.items() if v['expiry'] > now}
    if code not in pending:
        save_json(PENDING_FILE, pending)
        print_irc(f"[error]Error:[/] Invalid or expired confirmation code.")
        return
    data = pending[code]
    if data['user_key'] != user_key:
        print_irc(f"[error]Error:[/] That confirmation code belongs to another user.")
        return
    db = load_json(DB_FILE)
    user = db[user_key]
    balances = get_balances(user)
    currency = data.get('currency', 'USD').upper()
    total_local = data.get('total', 0.0)
    fx_buy = data.get('fx_on_buy')
    fx_sell = data.get('fx_on_sell')
    if data['type'] == 'buy':
        if currency == 'USD':
            if balances.get('USD', 0.0) < total_local:
                print_irc(f"[error]Error:[/] Funds changed since request. Transaction failed.")
                del pending[code]
                save_json(PENDING_FILE, pending)
                return
            balances['USD'] -= total_local
        else:
            if fx_buy:
                usd_balance = balances.get('USD', 0.0)
                if usd_balance < fx_buy['source_amount']:
                    print_irc(f"[error]Error:[/] USD balance changed since request. Transaction failed.")
                    del pending[code]
                    save_json(PENDING_FILE, pending)
                    return
                balances['USD'] = usd_balance - fx_buy['source_amount']
                balances[currency] = balances.get(currency, 0.0) + fx_buy['target_received']
            local_balance = balances.get(currency, 0.0)
            if local_balance < total_local:
                print_irc(f"[error]Error:[/] Currency balance changed since request. Transaction failed.")
                del pending[code]
                save_json(PENDING_FILE, pending)
                return
            balances[currency] = local_balance - total_local
        entry = ensure_portfolio_entry(user, data['ticker'], currency)
        entry['qty'] += data['qty']
    elif data['type'] == 'sell':
        entry = ensure_portfolio_entry(user, data['ticker'], currency)
        if entry['qty'] < data['qty']:
            print_irc(f"[error]Error:[/] Holdings changed since request. Transaction failed.")
            del pending[code]
            save_json(PENDING_FILE, pending)
            return
        entry['qty'] -= data['qty']
        if entry['qty'] <= 0:
            del user['portfolio'][data['ticker']]
        if currency == 'USD':
            balances['USD'] = balances.get('USD', 0.0) + total_local
        else:
            balances[currency] = balances.get(currency, 0.0) + total_local
            if fx_sell:
                balances[currency] = balances.get(currency, 0.0) - fx_sell['source_amount']
                balances['USD'] = balances.get('USD', 0.0) + fx_sell['target_received']
    history_entry = {
        'timestamp': time.time(),
        'type': data['type'],
        'ticker': data['ticker'],
        'qty': data['qty'],
        'price': data['price'],
        'currency': currency,
        'total': total_local
    }
    if fx_buy:
        history_entry['fx'] = fx_buy
    if fx_sell:
        history_entry['fx'] = fx_sell
    user.setdefault('history', []).append(history_entry)
    save_balances(user, balances)
    del pending[code]
    save_json(DB_FILE, db)
    save_json(PENDING_FILE, pending)
    print_irc(f"[success]Transaction Executed![/] {data['type'].upper()} {data['qty']} {data['ticker']} complete.")