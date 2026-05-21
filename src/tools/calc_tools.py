"""calc_tools.py — Mathematical analysis tools.

Phase 2 — Not yet implemented. Stubs raise NotImplementedError so any
agent that tries to call these will fail loudly rather than silently
return a wrong number.

Phase 2 plan:
  dcf_valuation()    — multi-stage DCF with terminal value
  var_calculation()  — VaR / CVaR over price_history
  ratio_analysis()   — P/E, P/B, EV/EBITDA from fundamentals (needs AlphaVantage)
  ev_calculation()   — Enterprise value from market cap + net debt
"""


def dcf_valuation(*args, **kwargs):
    raise NotImplementedError("Phase 2 — DCF valuation tool not yet built")


def var_calculation(*args, **kwargs):
    raise NotImplementedError("Phase 2 — VaR / CVaR calculation tool not yet built")


def ratio_analysis(*args, **kwargs):
    raise NotImplementedError("Phase 2 — ratio analysis tool not yet built (depends on AlphaVantage fetcher)")


def ev_calculation(*args, **kwargs):
    raise NotImplementedError("Phase 2 — enterprise value calc tool not yet built")
