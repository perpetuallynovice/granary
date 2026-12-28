"""The list of bank-data services the app can sync from.

`PROVIDERS` maps a service's word (such as `simplefin`) to its reader, a
`Provider`. The runner looks a service up here when it syncs.

Why this list has its own small module: a provider module (for example
`simplefin.py`) needs `providers.ServiceClient` to send its requests. If
`providers.py` also held this list, it would have to import `simplefin.py`
back, and the two modules would each need the other to load first. That is
called a *circular import*: Python cannot finish loading either one. Keeping
the list here breaks the circle: this module imports the providers, and
nothing imports this module except the runner and the tests.
"""

from finance import sync_rows
from finance.sync import enable_banking, simplefin
from finance.sync.providers import Provider

# The readers the app knows.
PROVIDERS: dict[str, Provider] = {
    sync_rows.METHOD_SIMPLEFIN: simplefin.PROVIDER,
    sync_rows.METHOD_ENABLE_BANKING: enable_banking.PROVIDER,
}
