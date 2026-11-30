# region imports
from rules import IB_LONG_SPREAD, IB_CASH_SPREAD, IB_BORROW_FEE
# endregion
"""
Broker interest the backtest would otherwise leave out. Pure Python, no LEAN imports.

QuantConnect/LEAN books no interest for equities: the InteractiveBrokers brokerage model
inherits DefaultBrokerageModel.GetMarginInterestRateModel, which returns
MarginInterestRateModel.Null (only some crypto-futures models override it), and cash earns
nothing. So a margin loan is free, idle cash and short proceeds earn nothing, and there is no
stock borrow fee. IbkrInterest works out the daily cash flows IB Pro would book and the
algorithm adds them to the cash balance.

Balances, as LEAN keeps them (margin account, USD):
    cash         portfolio cash: equity - long value + short proceeds. Negative = margin loan.
    short value  market value of short positions (positive number)

Daily accrual, actual days / 360 (IB's USD convention), bm = benchmark (annual decimal):
    cash < 0   pay   blended tiered rate on the loan: first $100k at max(bm,0) + 1.5%,
                     next $900k at + 1%, next $49m at + 0.75%, rest + 0.5%
    cash > 0   earn  max(0, bm - 0.5%) on the balance above $10,000, scaled by NAV / $100,000
                     when NAV is below $100,000 (IB pays proportionally less on small accounts)
    shorts     pay   borrow_fee on the short market value
Short proceeds sit in cash, so they first pay down any margin loan and then earn the credit rate,
as at IB where interest is worked out on the net cash balance.

long_spread overrides the first tier (the carry rule uses the same number).
"""

# (upper bound of the borrowed balance, spread over benchmark), IBKR Pro USD, checked 2026-11-30
USD_MARGIN_TIERS = (
    (100_000.0, IB_LONG_SPREAD),
    (1_000_000.0, 0.010),
    (50_000_000.0, 0.0075),
    (float("inf"), 0.005),
)
FREE_CASH = 10_000.0          # no credit interest on the first $10,000
FULL_RATE_NAV = 100_000.0     # full credit rate from this NAV; proportionally less below
DAY_COUNT = 360.0

INTEREST_MODES = ("ibkr", "none")


class IbkrInterest:
    def __init__(self, long_spread=IB_LONG_SPREAD, cash_spread=IB_CASH_SPREAD,
                 borrow_fee=IB_BORROW_FEE, tiers=USD_MARGIN_TIERS, free_cash=FREE_CASH,
                 full_rate_nav=FULL_RATE_NAV):
        self.tiers = [(tiers[0][0], float(long_spread))] + [tuple(t) for t in tiers[1:]]
        self.cash_spread = float(cash_spread)
        self.borrow_fee = float(borrow_fee)
        self.free_cash = float(free_cash)
        self.full_rate_nav = float(full_rate_nav)
        self.totals = {"margin": 0.0, "credit": 0.0, "borrow": 0.0}

    def loan_rate(self, loan, bm):
        """Blended annual rate on a margin loan of this size (positive dollars)."""
        if loan <= 0:
            return 0.0
        base, cost, lower = max(bm, 0.0), 0.0, 0.0
        for upper, spread in self.tiers:
            part = min(loan, upper) - lower
            if part <= 0:
                break
            cost += part * (base + spread)
            lower = upper
        return cost / loan

    def credit_rate(self, bm, nav):
        """Annual rate paid on cash above free_cash."""
        rate = max(0.0, bm - self.cash_spread)
        if self.full_rate_nav > 0:
            rate *= max(0.0, min(1.0, nav / self.full_rate_nav))
        return rate

    def accrue(self, cash, short_value, nav, bm, days):
        """Signed cash flow for `days` calendar days (positive = received). Updates totals."""
        if days <= 0 or bm is None:
            return 0.0
        f = days / DAY_COUNT
        margin = credit = 0.0
        if cash < 0:
            margin = -(-cash) * self.loan_rate(-cash, bm) * f
        else:
            credit = max(0.0, cash - self.free_cash) * self.credit_rate(bm, nav) * f
        borrow = -abs(short_value) * self.borrow_fee * f
        self.totals["margin"] += margin
        self.totals["credit"] += credit
        self.totals["borrow"] += borrow
        return margin + credit + borrow
