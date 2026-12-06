import os
from decimal import Decimal

# ---------------------------------------------------------------------------
# Web search configuration
# ---------------------------------------------------------------------------

FINANCE_DOMAINS = [
    # Nigeria — regulatory & market
    "cbn.gov.ng", "sec.gov.ng", "ngxgroup.com", "fmf.gov.ng",
    # Nigeria — financial news & research
    "businessday.ng", "nairametrics.com", "prosharenigeria.com",
    "thisdaylive.com", "vanguardngr.com",
    # Canada — regulatory & market
    "bankofcanada.ca", "osc.ca", "csa-acvm.ca", "tmx.com",
    # Canada — financial news
    "financialpost.com", "bnnbloomberg.ca", "theglobeandmail.com",
    # Global authorities relevant to both
    "reuters.com", "ft.com", "bloomberg.com", "imf.org", "worldbank.org",
]

SEARCH_TOOL = {
    "name": "web_search",
    "description": (
        "Search the web for current information — Nigerian investment climate, exchange rates, "
        "CBN policies, SEC regulations, Canadian market news, or any topic requiring up-to-date "
        "financial information."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "The search query"}
        },
        "required": ["query"],
    },
}

NETWORTH_HISTORY_TOOL = {
    "name": "get_networth_history",
    "description": (
        "Retrieve daily net worth snapshots from the database for the past N months. "
        "Use this when the user asks about net worth trends, growth over time, net worth at a "
        "specific point in the past, or comparisons between periods (e.g. 'beginning of this year', "
        "'6 months ago', 'last quarter'). Default is 6 months."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "months": {"type": "integer", "description": "Number of months of history to retrieve (default 6)"}
        },
        "required": [],
    },
}

RECENT_TRANSACTIONS_TOOL = {
    "name": "get_recent_transactions",
    "description": (
        "Retrieve all financial transactions (DR/CR) across every asset class for the past N days. "
        "Use this when the user asks about recent activity, cash flow, what happened recently, "
        "money movement, or transaction history. Default is 30 days. "
        "Business entries also have a 'kind' saying what they were: Funding, Capital injection, "
        "Capital withdrawal, Revaluation, Plow back, Profit distribution or Liquidation. A withdrawal "
        "or distribution moves money to savings and is not a loss; a revaluation is unrealised; "
        "an entry whose description starts 'Reversal of:' cancels an earlier one."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "days": {"type": "integer", "description": "Number of days to look back (default 30)"}
        },
        "required": [],
    },
}

MATURING_INVESTMENTS_TOOL = {
    "name": "get_maturing_investments",
    "description": (
        "Retrieve active investments maturing within the next N days, sorted by nearest maturity date. "
        "Use this when the user asks which investments are maturing soon, what's due for renewal, "
        "or rollover planning. Default is 60 days."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "days": {"type": "integer", "description": "Number of days ahead to check (default 60)"}
        },
        "required": [],
    },
}

EXTRACT_TOOL = {
    "name": "read_url",
    "description": (
        "Fetch and read the full text of any public web page — use when you have a specific URL "
        "from a search result and need the complete article, regulatory document, CBN circular, "
        "NGX bulletin, or any page on the host site (uzonwokoro.com, ai.uzonwokoro.com). "
        "Prefer this over web_search when the exact URL is already known."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "The full URL of the page to read"}
        },
        "required": ["url"],
    },
}


def _tavily_key() -> str:
    # the Heroku config var was created as TRAVILY_API_KEY (typo); accept both names
    return os.getenv("TAVILY_API_KEY") or os.getenv("TRAVILY_API_KEY", "")


def tavily_search(query: str) -> str:
    """Execute a finance-scoped web search via Tavily and return formatted results."""
    from tavily import TavilyClient
    client = TavilyClient(api_key=_tavily_key())
    data = client.search(
        query=query,
        max_results=5,
        topic="finance",
        include_domains=FINANCE_DOMAINS,
    )
    results = []
    for r in data.get("results", []):
        results.append(f"**{r['title']}**\n{r['content']}\nSource: {r['url']}")
    return "\n\n---\n\n".join(results) if results else "No results found."


def tavily_extract(url: str) -> str:
    """Fetch the full text content of a specific URL via Tavily."""
    from tavily import TavilyClient
    client = TavilyClient(api_key=_tavily_key())
    data = client.extract(urls=[url])
    results = data.get("results", [])
    if not results:
        return f"Could not extract content from {url}."
    return results[0].get("raw_content", "No content returned.")


# ---------------------------------------------------------------------------
# Financial data tools
# ---------------------------------------------------------------------------

def get_exchange_rates() -> list[dict]:
    """Return all current exchange rates stored in the database."""
    from networth.models import ExchangeRate
    return [
        {
            "base": er.base_currency,
            "target": er.target_currency,
            "rate": er.rate,
            "updated_at": er.updated_at.isoformat(),
        }
        for er in ExchangeRate.objects.all()
    ]


def get_savings() -> list[dict]:
    """Return all savings accounts with current balances."""
    from networth.models import Saving
    return [
        {
            "owner": s.owner.email,
            "holder": s.holder,
            "value": str(s.value.amount),
            "currency": s.value_currency,
            "host_country": s.host_country,
            "category": s.category,
            "description": s.description,
        }
        for s in Saving.objects.select_related("owner").all()
    ]


def get_investments() -> list[dict]:
    """Return all investments (active and inactive)."""
    from networth.models import Investment
    return [
        {
            "owner": inv.owner.email,
            "holder": inv.holder,
            "principal": str(inv.principal.amount),
            "currency": inv.principal_currency,
            "rate": inv.rate,
            "start_date": inv.start_date.isoformat(),
            "duration_days": inv.duration,
            "host_country": inv.host_country,
            "category": inv.category,
            "is_active": inv.is_active,
        }
        for inv in Investment.objects.select_related("owner").all()
    ]


def get_liabilities() -> list[dict]:
    """Return all liabilities with outstanding balances."""
    from networth.models import Liability
    return [
        {
            "owner": l.owner.email,
            "name": l.name,
            "initial_amount": str(l.initial_amount.amount),
            "balance_amount": str(l.balance_amount.amount),
            "currency": l.balance_amount_currency,
            "interest_rate": float(l.interest),
            "pay_method": l.pay_method,
            "host_country": l.host_country,
            "date": l.date.isoformat() if l.date else None,
        }
        for l in Liability.objects.select_related("owner").all()
    ]


def get_borrowed_funds() -> list[dict]:
    """Return all borrowed funds (short-term liabilities)."""
    from networth.models import BorrowedFund
    results = []
    for bf in BorrowedFund.objects.select_related("owner").all():
        totals = bf.totals()
        results.append({
            "owner": bf.owner.email,
            "source": bf.source,
            "borrowed_amount": str(bf.borrowed_amount.amount),
            "settlement_amount": str(bf.settlement_amount.amount),   # still owed
            "currency": bf.borrowed_amount_currency,
            "date": bf.date.isoformat() if bf.date else None,
            "terminal_date": bf.terminal_date.isoformat() if bf.terminal_date else None,
            "is_active": bf.is_active,
            "overdue": bf.is_overdue(),
            "repaid": str(totals["repaid"].amount),
            "interest_and_charges": str(totals["charges"].amount),
            "description": bf.description,
        })
    return results


def get_stocks() -> list[dict]:
    """Return all stock holdings. Active stocks have no date_sold. Market value (units x
    latest price) is what counts in net worth."""
    from django.utils import timezone
    from networth.models import Stock
    year = timezone.localdate().year
    return [
        {
            "owner": s.owner.email,
            "holder": s.holder,
            "units": s.units,
            "unit_cost": str(s.unit_cost.amount),
            "unit_price": str(s.unit_price.amount),
            "currency": s.unit_cost_currency,
            "cost_value": str((s.unit_cost * s.units).amount),
            "market_value": str((s.unit_price * s.units).amount),
            "host_country": s.host_country,
            "stock_type": s.stock_type,
            "date_bought": s.date_bought.isoformat() if s.date_bought else None,
            "date_sold": s.date_sold.isoformat() if s.date_sold else None,
            "is_active": s.date_sold is None,
            "price_as_of": s.price_date().date().isoformat(),
            "dividends_this_year": str(s.income(year)["dividends"].amount),
            "realised_gains_this_year": str(s.income(year)["realised"].amount),
        }
        for s in Stock.objects.select_related("owner").all()
    ]


def get_businesses() -> list[dict]:
    """Return all business holdings with capital value, and for active ones how the
    current financial year is going."""
    from networth.models import Business
    results = []
    for b in Business.objects.select_related("owner").all():
        row = {
            "owner": b.owner.email,
            "name": b.name,
            "shares": b.shares,
            "unit_cost": str(b.unit_cost.amount),
            "capital": str((b.unit_cost * b.shares).amount),
            "currency": b.unit_cost_currency,
            "host_country": b.host_country,
            "date": b.date.isoformat() if b.date else None,
            "is_active": b.is_active,
            "description": b.description,
        }
        if b.is_active:
            periods = b.periods()
            if periods:
                year = periods[-1]
                row["year_start"] = year.start.isoformat()
                row["earnings_this_year"] = str(year.earnings.amount)
                row["return_pct_this_year"] = str(year.return_pct) if year.return_pct is not None else None
        results.append(row)
    return results


def get_fixed_assets() -> list[dict]:
    """Return all fixed assets (property, equipment, etc.)."""
    from django.utils import timezone
    from networth.models import FixedAsset
    year = timezone.localdate().year
    results = []
    for fa in FixedAsset.objects.select_related("owner", "rent").all():
        row = {
            "owner": fa.owner.email,
            "name": fa.name,
            "value": str(fa.value.amount),
            "currency": fa.value_currency,
            "host_country": fa.host_country,
            "date": fa.date.isoformat() if fa.date else None,
            "growth_rate": fa.growth_rate,
            "is_active": fa.is_active,
            "description": fa.description,
            "cost": str(fa.cost().amount),
        }
        rent = fa.rent
        if fa.is_active and rent is not None and rent.is_active:
            income = fa.income(year)
            row.update({
                "rent": str(rent.amount),
                "rent_every": rent.term(),
                "rent_next_due": rent.due_date().isoformat(),
                "rent_overdue": rent.is_overdue(),
                "net_rental_income_this_year": str(income["net"].amount),
            })
        results.append(row)
    return results


def get_net_worth_summary() -> dict:
    """Calculate total net worth across all asset classes, converted to USD."""
    from datetime import datetime, timezone
    from networth.models import (
        BorrowedFund, Business, ExchangeRate,
        FixedAsset, Investment, Liability, Saving, Stock,
    )

    exchange_rates_qs = list(ExchangeRate.objects.all())
    rates = {er.target_currency: Decimal(str(er.rate)) for er in exchange_rates_qs}
    rates["USD"] = Decimal("1")

    def to_usd(amount, currency: str) -> float:
        rate = rates.get(currency, Decimal("1"))
        return float(Decimal(str(amount)) / rate)

    savings_usd      = sum(to_usd(s.value.amount, s.value_currency) for s in Saving.objects.all())
    investments_usd  = sum(to_usd(i.principal.amount, i.principal_currency) for i in Investment.objects.filter(is_active=True))
    stocks_usd       = sum(to_usd(s.unit_price.amount * s.units, s.unit_cost_currency) for s in Stock.objects.filter(date_sold__isnull=True))
    businesses_usd   = sum(to_usd(b.unit_cost.amount * b.shares, b.unit_cost_currency) for b in Business.objects.filter(is_active=True))
    fixed_assets_usd = sum(to_usd(fa.value.amount, fa.value_currency) for fa in FixedAsset.objects.filter(is_active=True))
    liabilities_usd  = sum(to_usd(l.balance_amount.amount, l.balance_amount_currency) for l in Liability.objects.all())
    borrowed_usd     = sum(to_usd(bf.settlement_amount.amount, bf.settlement_amount_currency) for bf in BorrowedFund.objects.filter(is_active=True))

    total_assets      = savings_usd + investments_usd + stocks_usd + businesses_usd + fixed_assets_usd
    total_liabilities = liabilities_usd + borrowed_usd
    oldest_rate       = min((er.updated_at for er in exchange_rates_qs), default=None)
    newest_rate       = max((er.updated_at for er in exchange_rates_qs), default=None)

    return {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "exchange_rates_last_updated": {
            "oldest": oldest_rate.isoformat() if oldest_rate else None,
            "newest": newest_rate.isoformat() if newest_rate else None,
        },
        "savings_usd":          round(savings_usd, 2),
        "investments_usd":      round(investments_usd, 2),
        "stocks_usd":           round(stocks_usd, 2),
        "businesses_usd":       round(businesses_usd, 2),
        "fixed_assets_usd":     round(fixed_assets_usd, 2),
        "total_assets_usd":     round(total_assets, 2),
        "liabilities_usd":      round(liabilities_usd, 2),
        "borrowed_funds_usd":   round(borrowed_usd, 2),
        "total_liabilities_usd": round(total_liabilities, 2),
        "net_worth_usd":        round(total_assets - total_liabilities, 2),
    }


# ---------------------------------------------------------------------------
# Historical & analytical tools
# ---------------------------------------------------------------------------

def get_networth_history(months: int = 6) -> list[dict]:
    """Return daily net worth snapshots for the past N months (default 6)."""
    from datetime import datetime, timezone, timedelta
    from networth.models import FinancialData
    since = datetime.now(timezone.utc) - timedelta(days=months * 30)
    snapshots = FinancialData.objects.filter(date__gte=since).order_by("date")
    return [
        {
            "date":        s.date.date().isoformat(),
            "net_worth":   str(s.worth.amount),
            "currency":    s.worth_currency,
            "savings":     str(s.savings.amount),
            "investments": str(s.investment.amount),
            "stocks":      str(s.stock.amount),
            "businesses":  str(s.business.amount),
            "fixed_assets":str(s.fixed_asset.amount),
            "liabilities": str(s.liability.amount),
            "roi":         str(s.roi.amount),
            "daily_roi":   str(s.daily_roi.amount),
        }
        for s in snapshots
    ]


def get_recent_transactions(days: int = 30) -> list[dict]:
    """Return all financial transactions across every asset class for the past N days (default 30)."""
    from datetime import datetime, timezone, timedelta
    from networth.models import (
        SavingsTransaction, InvestmentTransaction, StockTransaction,
        BusinessTransaction, FixedAssetTransaction, LiabilityTransaction,
        BorrowedFundTransaction,
    )
    since = datetime.now(timezone.utc) - timedelta(days=days)
    results = []

    sources = [
        (SavingsTransaction,      "savings",       lambda t: t.savings.holder),
        (InvestmentTransaction,   "investment",    lambda t: t.investment.holder),
        (StockTransaction,        "stock",         lambda t: t.stock.holder),
        (BusinessTransaction,     "business",      lambda t: t.business.name),
        (FixedAssetTransaction,   "fixed_asset",   lambda t: t.fixed_asset.name),
        (LiabilityTransaction,    "liability",     lambda t: t.liability.name),
        (BorrowedFundTransaction, "borrowed_fund", lambda t: t.borrowed_fund.source),
    ]

    for model, category, name_fn in sources:
        for t in model.objects.filter(timestamp__gte=since).order_by("-timestamp"):
            row = {
                "date":             t.timestamp.date().isoformat(),
                "category":         category,
                "name":             name_fn(t),
                "type":             t.transaction_type,
                "amount":           str(t.amount.amount),
                "currency":         t.amount_currency,
                "description":      t.description,
            }
            if model is BusinessTransaction:
                row["kind"] = t.get_kind_display()
            results.append(row)

    results.sort(key=lambda x: x["date"], reverse=True)
    return results


def get_maturing_investments(days: int = 60) -> list[dict]:
    """Return active investments maturing within the next N days (default 60)."""
    from datetime import date, timedelta
    from networth.models import Investment
    today    = date.today()
    deadline = today + timedelta(days=days)
    results  = []
    for inv in Investment.objects.filter(is_active=True).select_related("owner"):
        maturity = inv.start_date + timedelta(days=inv.duration)
        if today <= maturity <= deadline:
            days_left = (maturity - today).days
            results.append({
                "owner":       inv.owner.email,
                "holder":      inv.holder,
                "principal":   str(inv.principal.amount),
                "currency":    inv.principal_currency,
                "rate":        inv.rate,
                "start_date":  inv.start_date.isoformat(),
                "maturity_date": maturity.isoformat(),
                "days_until_maturity": days_left,
                "category":    inv.category,
                "host_country":inv.host_country,
            })
    results.sort(key=lambda x: x["days_until_maturity"])
    return results
