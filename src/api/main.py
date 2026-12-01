"""Main API entry point."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src.api.public import public_router
from src.api.routers import router
from src.api.search import search_router
from src.config.settings import get_settings

API_DESCRIPTION = """API for accessing Watchtower news and knowledge data. Every route is a GET.

**Reading it from a script:** behind its public name the API sits behind Cloudflare, which answers 403 to Python's
default `urllib` User-Agent (browsers and `curl` pass). Send a `User-Agent` that says what you are:

```python
request = urllib.request.Request(url, headers={"User-Agent": "my-script/1.0 (+https://github.com/<you>/my-script)"})
```
"""

app = FastAPI(
    title="Watchtower API",
    description=API_DESCRIPTION,
    version="0.1.0",
)

# Configure CORS — read-only API, restrict origins from config and methods to GET
settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.api.cors_origins,
    allow_credentials=True,
    allow_methods=settings.api.cors_methods,
    allow_headers=["Authorization", "Content-Type"],
)

app.include_router(router, prefix="/api/v1")
app.include_router(public_router, prefix="/api/v1")
app.include_router(search_router, prefix="/api/v1")


# Health check at both root and API prefix for convenience
@app.get("/health")
@app.get("/api/v1/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "ok"}
