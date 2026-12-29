import llm

import time
from datetime import datetime, timedelta
from collections import defaultdict
from rich.table import Table
from rich.columns import Columns
from rich.panel import Panel
from rich import box
from rich.text import Text
from . import core

# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

def calculate_avg_cost(user, ticker):
    """
    Calculates the average cost basis per share for a given ticker
    based on the user's trade history. Returns 0.0 if no history.
    """
    history = user.get('history', [])
    total_cost = 0.0
    total_qty = 0

    # Filter relevant trades
    trades = [t for t in history if t.get('ticker') == ticker and t.get('type') in ('buy', 'sell')]
    trades.sort(key=lambda x: x.get('timestamp', 0))

    for t in trades:
        qty = t.get('qty', 0)
        price = t.get('price', 0.0)

        if t['type'] == 'buy':
            total_cost += price * qty
            total_qty += qty
        elif t['type'] == 'sell':
            if total_qty > 0:
                # FIFO/Average Cost assumption: Selling reduces total cost proportionally
                avg = total_cost / total_qty
                total_qty -= qty
                total_cost = avg * total_qty
            else:
                # Should not happen if history is consistent
                total_qty -= qty

    return (total_cost / total_qty) if total_qty > 0 else 0.0

def get_user_net_worth(user, fx_cache=None):
    if fx_cache is None:
        fx_cache = {'USD': 1.0}

    balances = core.get_balances(user)
    total_cash_usd = 0.0

    # Cash Value
    for currency, amount in balances.items():
        cur = currency.upper()
        rate = fx_cache.get(cur)
        if rate is None:
            rate = core.get_fx_rate(cur, 'USD') if cur != 'USD' else 1.0
            fx_cache[cur] = rate if rate is not None else 0.0
        total_cash_usd += amount * (fx_cache[cur] if fx_cache[cur] is not None else 0.0)

    # Holdings Value
    portfolio = user.get('portfolio', {})
    holdings_usd = 0.0

    for ticker, entry in portfolio.items():
        qty = int(entry.get('qty', 0)) if isinstance(entry, dict) else int(entry)
        if qty <= 0:
            continue

        # We only need current price, no history for simple net worth
        price, _, data_currency = core.get_market_data(ticker, range_interval="1d")
        if price is None:
            continue

        data_currency = (data_currency or 'USD').upper()
        fx_rate = fx_cache.get(data_currency)
        if fx_rate is None:
            fx_rate = core.get_fx_rate(data_currency, 'USD')
            fx_cache[data_currency] = fx_rate if fx_rate is not None else 0.0

        if fx_rate is not None:
            holdings_usd += price * qty * fx_rate

    return total_cash_usd + holdings_usd

def get_historical_net_worth(user, fx_cache):
    """
    Reconstructs a daily history of net worth for delta calculations.
    Returns a sorted list of (date_obj, net_worth_usd).
    """
    balances = core.get_balances(user)
    total_cash_usd = 0.0
    # Current cash baseline
    for currency, amount in balances.items():
        rate = fx_cache.get(currency, 1.0) if currency != 'USD' else 1.0
        total_cash_usd += amount * rate

    portfolio = user.get('portfolio', {})
    daily_holdings = defaultdict(float)
    current_holdings_usd = 0.0
    today_key = datetime.utcnow().strftime('%Y-%m-%d')

    for ticker, entry in portfolio.items():
        qty = int(entry.get('qty', 0)) if isinstance(entry, dict) else int(entry)
        if qty <= 0:
            continue

        # Get 1mo history
        price, hist, data_currency = core.get_market_data(ticker, range_interval="1mo")
        data_currency = (data_currency or 'USD').upper()
        fx_rate = fx_cache.get(data_currency, 1.0) if data_currency != 'USD' else 1.0

        if price:
             current_holdings_usd += price * qty * fx_rate

        if hist:
            for point in hist:
                h_price = point.get('price')
                ts = point.get('ts')
                if h_price is None or ts is None:
                    continue
                d_key = datetime.utcfromtimestamp(ts).strftime('%Y-%m-%d')
                if d_key == today_key:
                    continue
                daily_holdings[d_key] += h_price * qty * fx_rate

    daily_holdings[today_key] = current_holdings_usd

    # Convert to list
    sorted_daily = []
    for date_str, val in daily_holdings.items():
        try:
            dt = datetime.strptime(date_str, '%Y-%m-%d').date()
            # We approximate cash as constant for past (simple model)
            # Ideally we'd replay history, but this is the legacy "vtrade" approximation
            sorted_daily.append((dt, val + total_cash_usd))
        except ValueError:
            continue

    sorted_daily.sort(key=lambda x: x[0])
    return sorted_daily

# -----------------------------------------------------------------------------
# Command Logic
# -----------------------------------------------------------------------------

def cmd_trade_request(args, user_key, db, trade_type="buy"):
    if user_key not in db:
        core.print_irc(f"[error]Error:[/] You need an account first. Use [bold]!vtrade claim <alias>[/].")
        return
    if len(args) < 3:
        core.print_irc(f"Usage: [bold]!vtrade {trade_type} <ticker> <quantity> [convert][/]")
        return
    ticker = args[1].upper()
    try:
        qty = int(args[2])
        if qty <= 0:
            raise ValueError
    except ValueError:
        core.print_irc(f"[error]Error:[/] Quantity must be a positive integer.")
        return

    price, _, currency = core.get_market_data(ticker)

    currency = (currency or 'USD').upper()
    if price is None:
        core.print_irc(f"[error]Error:[/] Could not fetch price for [bold]{ticker}[/].")
        return

    user = db[user_key]
    balances = core.get_balances(user)
    flags = [part.lower() for part in args[3:]]
    wants_conversion = 'convert' in flags
    total_local = price * qty
    fx_info = None
    sell_fx_info = None
    post_usd = balances.get('USD', 0.0)
    post_local = balances.get(currency, 0.0)

    if trade_type == 'buy':
        if currency == 'USD':
            if balances.get('USD', 0.0) < total_local:
                core.print_irc(f"[loss]Insufficient Funds.[/] Cost: {core.format_currency(total_local)}, Available: {core.format_currency(balances.get('USD', 0.0))}.")
                return
            post_usd = balances.get('USD', 0.0) - total_local
            post_local = balances.get('USD', 0.0) - total_local # Same for USD
        else:
            local_balance = balances.get(currency, 0.0)
            missing_local = max(0.0, total_local - local_balance)
            if missing_local > 0:
                if not wants_conversion:
                    core.print_irc(f"[loss]Foreign Currency Required:[/] {ticker} trades in [bold]{currency}[/]. You can append [bold]convert[/] or use [bold]!vtrade convert USD {currency} <amount>[/] to acquire {currency}.")
                    return
                rate = core.get_fx_rate('USD', currency)
                if rate is None:
                    core.print_irc(f"[error]Error:[/] Could not determine FX rate for USD -> {currency}.")
                    return
                source_amount = missing_local / ((1 - core.FX_FEE_PERCENT) * rate)
                fee_amount = source_amount * core.FX_FEE_PERCENT
                target_received = missing_local
                fx_info = {
                    'from': 'USD',
                    'to': currency,
                    'rate': rate,
                    'source_amount': source_amount,
                    'fee_amount': fee_amount,
                    'target_received': target_received,
                    'fee_percent': core.FX_FEE_PERCENT
                }
                if balances.get('USD', 0.0) < source_amount:
                    core.print_irc(f"[loss]Insufficient USD for conversion.[/] Need {core.format_currency(source_amount)} to convert to {core.format_money(target_received, currency)}, currently have {core.format_currency(balances.get('USD', 0.0))}.")
                    return
                post_usd = balances.get('USD', 0.0) - source_amount
                post_local = (local_balance + target_received) - total_local
            else:
                post_usd = balances.get('USD', 0.0)
                post_local = local_balance - total_local
    else:  # sell
        entry = core.peek_portfolio_entry(user, ticker)
        owned = entry['qty'] if entry else 0
        if owned < qty:
            core.print_irc(f"[loss]Insufficient Shares.[/] You own [bold]{owned}[/] shares of {ticker}.")
            return
        if currency == 'USD':
            post_usd = balances.get('USD', 0.0) + total_local
        else:
            post_local = balances.get(currency, 0.0) + total_local
            if wants_conversion:
                rate = core.get_fx_rate(currency, 'USD')
                if rate is None:
                    core.print_irc(f"[error]Error:[/] Could not determine FX rate for {currency} -> USD.")
                    return
                fee_amount = total_local * core.FX_FEE_PERCENT
                net_local = total_local - fee_amount
                usd_received = net_local * rate
                sell_fx_info = {
                    'from': currency,
                    'to': 'USD',
                    'rate': rate,
                    'source_amount': total_local,
                    'fee_amount': fee_amount,
                    'net_source': net_local,
                    'target_received': usd_received,
                    'fee_percent': core.FX_FEE_PERCENT
                }
                post_local -= total_local
                post_usd = balances.get('USD', 0.0) + usd_received

    pending = core.load_json(core.PENDING_FILE)
    now = time.time()
    pending = {k: v for k, v in pending.items() if v['expiry'] > now}
    code = core.generate_code()
    expiry = now + 120
    pending[code] = {
        'user_key': user_key,
        'type': trade_type,
        'ticker': ticker,
        'qty': qty,
        'price': price,
        'currency': currency,
        'total': total_local,
        'expiry': expiry,
        'fx_on_buy': fx_info,
        'fx_on_sell': sell_fx_info
    }
    core.save_json(core.PENDING_FILE, pending)

    # Pretty Preview using Table
    table = Table(title=f"Verify {trade_type.upper()} Order", box=box.ROUNDED)
    table.add_column("Ticker", style="cyan")
    table.add_column("Qty", justify="right")
    table.add_column("Price", justify="right")
    table.add_column("Total", justify="right")

    table.add_row(ticker, str(qty), core.format_money(price, currency, False), core.format_money(total_local, currency))

    core.print_irc(table)

    if fx_info:
        core.print_irc(f" [yellow]Auto-conversion:[/] {core.format_currency(fx_info['source_amount'])} ([red]-fee[/]) -> {core.format_money(fx_info['target_received'], currency)}")
    if sell_fx_info:
         core.print_irc(f" [yellow]Auto-conversion:[/] {core.format_money(sell_fx_info['source_amount'], currency)} -> {core.format_currency(sell_fx_info['target_received'])} ([red]-fee[/])")

    core.print_irc(f"To confirm, type: [bold cyan]!vtrade confirm {code}[/] (Expires in 120s)")


def cmd_portfolio_overview(db):
    traders = [u for u in db.values() if u.get('alias')]
    if not traders:
        core.print_irc(f"[italic]No traders have joined vTrade yet.[/]")
        return

    fx_cache = {'USD': 1.0}
    ranked_traders = []

    # Gather Net Worths
    for user in traders:
        net_worth = get_user_net_worth(user, fx_cache)
        ranked_traders.append((user, net_worth))

    ranked_traders.sort(key=lambda x: x[1], reverse=True)

    today_date = datetime.utcnow().date()

    for idx, (user, net_worth) in enumerate(ranked_traders, 1):
        alias = user['alias']
        created_ts = user.get('created_at', 0)
        created_date = datetime.fromtimestamp(created_ts).date() if created_ts else today_date

        # --- Header ---
        pnl = net_worth - 1000.0
        pnl_color = "green" if pnl >= 0 else "red"
        pnl_str = f"[{pnl_color}]{pnl:+,.2f} USD[/]"

        rank_str = str(idx)
        if idx == 1: rank_str = "🥇"
        elif idx == 2: rank_str = "🥈"
        elif idx == 3: rank_str = "🥉"

        # Rank + Styled Alias + P/L
        core.print_irc(f"{rank_str} [bold underline magenta]{alias}[/] ({pnl_str})")

        # --- Data Fetching for Graph & Holdings ---
        sorted_daily = get_historical_net_worth(user, fx_cache)
        portfolio = user.get('portfolio', {})

        # --- Left Cell: Graph ---
        if sorted_daily:
            prices = [v for d, v in sorted_daily]
            timestamps = [datetime(d.year, d.month, d.day).timestamp() for d, v in sorted_daily]
            graph_lines = core.render_graph(prices, timestamps, base_value=1000.0, height=4)
            graph_text = Text.from_markup("\n".join(graph_lines))
        else:
            graph_text = Text("No Graph Data")

        # --- Right Cell: Holdings Table ---
        holdings_table = Table(show_header=False, box=None, padding=(0, 1))
        holdings_table.add_column("Ticker", style="cyan")
        holdings_table.add_column("Pct", justify="right")
        holdings_table.add_column("Value", justify="right")

        has_holdings = False
        for ticker, entry in portfolio.items():
            qty = int(entry.get('qty', 0)) if isinstance(entry, dict) else int(entry)
            if qty <= 0: continue

            price, _, cur = core.get_market_data(ticker, range_interval="1mo")
            if not price: continue
            cur = (cur or 'USD').upper()
            avg_cost = calculate_avg_cost(user, ticker)

            # Calculate P/L
            pnl_val = (price - avg_cost) * qty
            pct_change = ((price - avg_cost) / avg_cost * 100) if avg_cost > 0 else 0.0

            pct_color = "green" if pct_change >= 0 else "red"
            pnl_val_color = "green" if pnl_val >= 0 else "red"

            holdings_table.add_row(
                ticker,
                f"[{pct_color}]{pct_change:+.1f}%[/]",
                f"[{pnl_val_color}]{core.format_money(pnl_val, cur, False)}[/]"
            )
            has_holdings = True

        if not has_holdings:
            holdings_table.add_row("[italic]No active holdings[/]", "", "")

        # --- Layout: Side-by-Side ---
        # We use a Table with no header/box to simulate the grid
        grid = Table(show_header=False, box=box.MINIMAL, padding=(0, 1), expand=False)
        grid.add_column("Graph", justify="left")
        grid.add_column("Holdings", justify="left")

        grid.add_row(graph_text, holdings_table)
        core.print_irc(grid)

        # --- Deltas (Bottom) ---
        deltas = []
        intervals = [1, 3, 7, 14, 28]
        for days in intervals:
            target_date = today_date - timedelta(days=days)
            if target_date < created_date:
                deltas.append(f"{days}d: [grey50]New[/]")
                continue
            past_val = core.get_value_snapshot(sorted_daily, 0, target_date)
            if past_val:
                pct = (net_worth - past_val) / past_val * 100
                deltas.append(f"{days}d: {core.format_pct_change(pct)}")
            else:
                deltas.append(f"{days}d: [grey50]-[/]")

        core.print_irc("Δ " + " | ".join(deltas))
        core.print_irc("[grey23]" + "-"*60 + "[/]")


def cmd_portfolio(args, db):
    target_alias = args[1] if len(args) > 1 else None
    if not target_alias:
        core.print_irc("Usage: !vtrade <alias>")
        return
    target_alias = target_alias.strip()
    if target_alias == '*':
        cmd_portfolio_overview(db)
        return

    target_user = None
    for v in db.values():
        if v.get('alias', '').lower() == target_alias.lower():
            target_user = v
            break

    if not target_user:
        core.print_irc(f"[error]Error:[/] User [bold]{target_alias}[/] not found.")
        return

    balances = core.get_balances(target_user)
    if 'USD' not in balances:
        balances['USD'] = 0.0

    core.print_irc(f"[bold underline]Portfolio for {target_user['alias']}[/]")

    # Cash Table
    cash_table = Table(show_header=False, box=box.SIMPLE, padding=(0, 2))
    cash_row = []
    for currency in sorted(balances.keys()):
        cash_row.append(f"{currency}: {core.format_money(balances[currency], currency, False)}")
    cash_table.add_row(*cash_row)
    core.print_irc(cash_table)

    # Holdings
    portfolio = target_user.get('portfolio', {})
    if not portfolio:
        core.print_irc(f"[italic]No active stock holdings.[/]")
        total_value = balances['USD'] # Simplification
    else:
        table = Table(box=box.SIMPLE_HEAD)
        table.add_column("Ticker", style="cyan")
        table.add_column("Qty", justify="right")
        table.add_column("Avg Cost", justify="right")
        table.add_column("Price", justify="right")
        table.add_column("Value", justify="right")
        table.add_column("P/L ($)", justify="right")
        table.add_column("P/L (%)", justify="right")

        total_holdings_usd = 0.0
        graph_data_points = [] # To be populated if needed, though graph is separate

        # Removed spinner for IRC
        for ticker, raw_entry in portfolio.items():
            entry = core.peek_portfolio_entry(target_user, ticker)
            if not entry or entry['qty'] <= 0:
                continue

            qty = entry['qty']
            price, hist, data_currency = core.get_market_data(ticker, range_interval="1mo")
            data_currency = (data_currency or entry.get('currency', 'USD')).upper()

            if price is None:
                table.add_row(ticker, str(qty), "?", "?", "?", "?", "?")
                continue

            # FX Rate
            fx_rate = core.get_fx_rate(data_currency, 'USD')
            if fx_rate is None:
                fx_rate = 1.0 if data_currency == 'USD' else 0.0

            val_local = price * qty
            val_usd = val_local * fx_rate
            total_holdings_usd += val_usd

            # Cost Basis
            avg_cost = calculate_avg_cost(target_user, ticker)

            # P/L
            # P/L is simpler in local currency to avoid FX noise on "trade performance",
            # but "net worth" is in USD.
            # Let's show P/L in local currency for the row context.
            pnl_local = (price - avg_cost) * qty
            pnl_pct = ((price - avg_cost) / avg_cost * 100) if avg_cost > 0 else 0.0

            pnl_color = "green" if pnl_local >= 0 else "red"

            table.add_row(
                ticker,
                str(qty),
                core.format_money(avg_cost, data_currency, False),
                core.format_money(price, data_currency, False),
                f"{core.format_money(val_local, data_currency, False)}\n[grey50]≈{core.format_currency(val_usd)}[/]",
                f"[{pnl_color}]{pnl_local:+,.2f} {data_currency}[/]",
                f"[{pnl_color}]{pnl_pct:+.2f}%[/]"
            )

            # Collect graph data if this is the main holding or we aggregate
            # For now, we just keep existing graph logic separate or simplified
            if hist:
                # Accumulate daily values for graph
                pass

        core.print_irc(table)

        # Total Net Worth logic calculation again for accuracy
        total_cash_usd = 0.0
        for cur, amt in balances.items():
             rate = core.get_fx_rate(cur, 'USD') or (1.0 if cur == 'USD' else 0.0)
             total_cash_usd += amt * rate

        total_net_worth = total_cash_usd + total_holdings_usd
        pnl_total = total_net_worth - 1000.0
        pnl_pct_total = (pnl_total / 1000.0) * 100

        core.print_irc(f"[bold]Total Net Worth:[/] {core.format_currency(total_net_worth)} ({core.format_pct_change(pnl_pct_total)})")

# -----------------------------------------------------------------------------
# Entrypoint
# -----------------------------------------------------------------------------

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^!vtrades?\s*(.*)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        # Initialize data directory from self.path
        core.set_data_dir(self.path / 'db')

        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        raw_input = args[0].strip().split() if (args and args[0]) else []
        if not raw_input:
            core.cmd_help()
            return
        command = raw_input[0].lower()
        if command in ['help', 'usage', '--help']:
            core.cmd_help()
            return
        db = core.load_json(core.DB_FILE)
        user_key = core.get_user_key(username, hostname)
        if command == 'claim':
            core.cmd_claim(raw_input, user_key, db)
        elif command == 'buy':
            cmd_trade_request(raw_input, user_key, db, 'buy')
        elif command == 'sell':
            cmd_trade_request(raw_input, user_key, db, 'sell')
        elif command == 'confirm':
            core.cmd_confirm(raw_input, user_key, db)
        elif command == 'convert':
            core.cmd_convert(raw_input, user_key, db)
        else:
            cmd_portfolio(["!vtrade", command], db)