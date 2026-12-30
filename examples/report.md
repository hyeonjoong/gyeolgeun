# gyeolgeun, session from the trial in the README

1 file changed, 1 changed name. 2 places not looked at, 0 covered.

## Places that use what changed

- `billing/export.py:5`  `return {"id": order["id"], "net_eur": money.net_price(order["gross"])}`
  `net_price() in billing/money.py has a new body`. It relies on what the old code did.
  Seen: never opened, and no search showed this line.
- `billing/invoice.py:5`  `return f"{name}: {net_price(gross):.2f} EUR"`
  `net_price() in billing/money.py has a new body`. It relies on what the old code did.
  Seen: never opened, and no search showed this line.

This tool cannot see: calls through getattr, a variable or a framework, other projects that use this one, and files changed by a script or by commands such as mv, rm and git checkout.
