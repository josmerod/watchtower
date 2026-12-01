"""The platform adapters of the price watch, keyed as the products list names them.

The brief's list, and what came of it (one polite request per candidate, 2026-12-01):

* ``chollometro`` — the search page, read every cycle. :mod:`.chollometro`
* ``amazon`` — Amazon's prices through camelcamelcamel's product page, once a day. :mod:`.camelcamelcamel`
* ``shopmania`` — the "similar comparator", once a day. :mod:`.shopmania`
* eBay (``/sch/i.html?_rss=1``, the visitor page, ``m.ebay.es``): 403 Akamai "Something went wrong on our end" for
  every route — it wants a browser's User-Agent or the key of its Browse API. None.
* Wallapop: ``es.wallapop.com/search`` answers an empty shell and ``api.wallapop.com/api/v3/search`` 403
  CloudFront "Request blocked" — the app's signed calls. None.
* Milanuncios: ``/busqueda?q=`` is 404, ``/anuncios/?q=`` answers generic featured ads, and the category page
  renders 5 of 6,012 cards (the rest come from the browser's calls). None.
* Idealo: 403 Akamai on the search and on a product page. None. Kelkoo: 403 DataDome. None.
* Kuantokusta and Doctronic: no ``.es`` host resolves. None.
"""

from src.etl.price_watch.adapters.base import Adapter, Offer
from src.etl.price_watch.adapters.camelcamelcamel import ADAPTER as CAMEL
from src.etl.price_watch.adapters.chollometro import ADAPTER as CHOLLOMETRO
from src.etl.price_watch.adapters.shopmania import ADAPTER as SHOPMANIA

ADAPTERS: dict[str, Adapter] = {adapter.key: adapter for adapter in (CHOLLOMETRO, CAMEL, SHOPMANIA)}

PLATFORM_LABELS: dict[str, str] = {key: adapter.label for key, adapter in ADAPTERS.items()}  # what the tab and the alerts call each platform key

__all__ = ["ADAPTERS", "PLATFORM_LABELS", "Adapter", "Offer"]
