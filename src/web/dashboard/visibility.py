"""Which tabs a request may see: the public hostname hides the private ones (T-251).

The dashboard answers under two kinds of name: the public one, that anyone can open, and the addresses of the
user's network (a server name, an address, ``localhost``). The tab «Precios» shows what the user watches and what
it costs, so it is drawn and answered only under the second kind (decision of the user, 2026-12-01).

The name is read from the request's ``Host`` and ``X-Forwarded-Host`` headers: a proxy that rewrites the first
keeps the original in the second, and a request that names the public host in either is public whoever sent it,
so a header added by a client can only make a request more public, never less. Outside a request (a script, a
test) nothing is hidden.
"""

from flask import has_request_context, request

# The name the dashboard is served under on the internet (the same the «Abrir la API» button links to, ``app.PUBLIC_API_BASE``).
PUBLIC_HOSTS = frozenset({"watchtower.josmerod.es"})
# Tabs that only the user's network sees.
PRIVATE_TABS = frozenset({"tab-price-watch"})


def _host_names() -> set[str]:
    """The host names of the request, without their port and in lower case."""
    names: set[str] = set()
    for header in ("Host", "X-Forwarded-Host"):
        for value in request.headers.get(header, "").split(","):
            value = value.strip().lower()
            if value.startswith("[") and "]" in value:  # an IPv6 literal, ``[::1]:7780``
                names.add(value[1 : value.index("]")])
            elif value.count(":") == 1:  # a name or an IPv4 address with its port
                names.add(value.rsplit(":", 1)[0])
            elif value:
                names.add(value)
    return names


def is_public_request() -> bool:
    """Whether the request names the public host."""
    return has_request_context() and bool(_host_names() & PUBLIC_HOSTS)


def hidden_tabs() -> frozenset[str]:
    """The tabs this request must neither see nor get an answer from."""
    return PRIVATE_TABS if is_public_request() else frozenset()
