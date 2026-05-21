def compute_metrics(data: dict) -> dict:
    info = data.get('info', {})
    income = data.get('income_statement', {})
    balance = data.get('balance_sheet', {})
    cashflow = data.get('cash_flow', {})
    price = data.get('price_history', {})

    m = {}

    # Company identity
    m['company_name'] = info.get('longName') or info.get('shortName') or data.get('ticker', 'N/A')
    m['sector'] = info.get('sector', 'N/A')
    m['industry'] = info.get('industry', 'N/A')
    m['employees'] = info.get('fullTimeEmployees')
    desc = info.get('longBusinessSummary', '')
    m['description'] = desc[:600] if desc else ''
    m['currency'] = info.get('currency', 'KRW')

    # Price
    m['current_price'] = info.get('currentPrice') or info.get('regularMarketPrice') or price.get('current')
    m['price_52w_high'] = info.get('fiftyTwoWeekHigh') or price.get('high_52w')
    m['price_52w_low'] = info.get('fiftyTwoWeekLow') or price.get('low_52w')
    m['change_1m'] = price.get('change_1m')
    m['change_3m'] = price.get('change_3m')
    m['change_1y'] = price.get('change_1y')

    # Market data
    m['market_cap'] = info.get('marketCap')
    m['market_cap_formatted'] = _fmt_krw(m['market_cap'])
    m['enterprise_value'] = info.get('enterpriseValue')

    # Valuation multiples
    m['pe_ratio'] = info.get('trailingPE') or info.get('forwardPE')
    m['forward_pe'] = info.get('forwardPE')
    m['pb_ratio'] = info.get('priceToBook')
    m['ps_ratio'] = info.get('priceToSalesTrailing12Months')
    m['ev_ebitda'] = info.get('enterpriseToEbitda')
    m['dividend_yield'] = info.get('dividendYield')
    m['beta'] = info.get('beta')

    # Income statement (annual)
    annual_is = income.get('annual', {})
    if annual_is:
        dates = sorted(annual_is.keys(), reverse=True)
        revenues, op_incomes, net_incomes, gross_profits = [], [], [], []

        for d in dates[:5]:
            p = annual_is[d]
            rev = _first(p, 'Total Revenue', 'Revenue')
            op  = _first(p, 'Operating Income', 'EBIT', 'Operating Income Or Loss')
            net = _first(p, 'Net Income', 'Net Income From Continuing And Discontinued Operation')
            gp  = _first(p, 'Gross Profit')
            if rev is not None: revenues.append((d, rev))
            if op  is not None: op_incomes.append((d, op))
            if net is not None: net_incomes.append((d, net))
            if gp  is not None: gross_profits.append((d, gp))

        if revenues:
            m['revenue_latest'] = revenues[0][1]
            m['revenue_formatted'] = _fmt_krw(revenues[0][1])
            m['revenue_history'] = {d: v for d, v in revenues}
            if len(revenues) >= 2:
                m['revenue_growth_yoy'] = (revenues[0][1] / revenues[1][1] - 1) * 100

        latest_rev = revenues[0][1] if revenues else None

        if op_incomes and latest_rev:
            m['operating_income'] = op_incomes[0][1]
            m['operating_margin'] = op_incomes[0][1] / latest_rev * 100

        if net_incomes and latest_rev:
            m['net_income'] = net_incomes[0][1]
            m['net_margin'] = net_incomes[0][1] / latest_rev * 100

        if gross_profits and latest_rev:
            m['gross_margin'] = gross_profits[0][1] / latest_rev * 100

    # TTM revenue from quarterly
    quarterly_is = income.get('quarterly', {})
    if quarterly_is:
        qdates = sorted(quarterly_is.keys(), reverse=True)[:4]
        ttm = sum(
            _first(quarterly_is[d], 'Total Revenue', 'Revenue') or 0
            for d in qdates
        )
        if ttm:
            m['ttm_revenue'] = ttm
            m['ttm_revenue_formatted'] = _fmt_krw(ttm)

    # Balance sheet
    annual_bs = balance.get('annual', {})
    if annual_bs:
        dates = sorted(annual_bs.keys(), reverse=True)
        if dates:
            bs = annual_bs[dates[0]]
            m['total_assets'] = _first(bs, 'Total Assets')
            m['total_equity'] = _first(bs, 'Stockholders Equity', 'Total Stockholder Equity')
            m['total_debt'] = _first(bs, 'Total Debt', 'Long Term Debt')
            m['cash'] = _first(bs, 'Cash And Cash Equivalents', 'Cash', 'Cash And Short Term Investments')
            m['cash_formatted'] = _fmt_krw(m['cash'])
            curr_assets = _first(bs, 'Current Assets')
            curr_liab = _first(bs, 'Current Liabilities')
            if m['total_equity'] and m['total_debt']:
                m['de_ratio'] = m['total_debt'] / m['total_equity']
            if curr_assets and curr_liab and curr_liab != 0:
                m['current_ratio'] = curr_assets / curr_liab

    # Cash flow
    annual_cf = cashflow.get('annual', {})
    if annual_cf:
        dates = sorted(annual_cf.keys(), reverse=True)
        if dates:
            cf = annual_cf[dates[0]]
            op_cf = _first(cf, 'Operating Cash Flow', 'Total Cash From Operating Activities')
            capex = _first(cf, 'Capital Expenditure', 'Capital Expenditures')
            m['operating_cashflow'] = op_cf
            m['capex'] = capex
            if op_cf and capex is not None:
                m['fcf'] = op_cf + capex  # capex stored as negative
                m['fcf_formatted'] = _fmt_krw(m['fcf'])

    return m


def _first(d: dict, *keys):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def _fmt_krw(value) -> str:
    if value is None:
        return 'N/A'
    try:
        v = float(value)
        if abs(v) >= 1e12:
            return f"{v/1e12:.1f}조원"
        if abs(v) >= 1e8:
            return f"{v/1e8:.0f}억원"
        if abs(v) >= 1e6:
            return f"{v/1e6:.0f}백만원"
        return f"{v:,.0f}원"
    except Exception:
        return 'N/A'
