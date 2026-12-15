"""Async HTTP client over the Worker runtime's js.fetch.

requests/httpx (sync) are unsupported on Python Workers; only async fetch works.
"""

import re
from urllib.parse import quote

from js import fetch

# BLOG-01 en docs/seguridad.md: el slug sale de la URL del blog ya decodificado
# (`/a%3Flimit%3D1000` llega como `a?limit=1000`) y se pegaba tal cual en la URL de la
# API: parametros extra, `#` que corta el resto, `..` que sube de carpeta. El CMS genera
# slugs con [a-z0-9-], asi que ningun slug real queda fuera.
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~-]{0,199}")


async def _get_json(url):
    resp = await fetch(url)
    if resp.status == 404:
        return None
    if not resp.ok:
        raise RuntimeError(f"upstream {resp.status} for {url}")
    data = await resp.json()
    return data.to_py()


async def get_posts(base, limit, offset):
    url = f"{base}/api/posts?limit={limit}&offset={offset}"
    rows = await _get_json(url)
    return rows or []


async def get_post_by_slug(base, slug):
    if not _SLUG.fullmatch(slug or "") or ".." in slug:
        return None  # la ruta responde la 404 de siempre
    return await _get_json(f"{base}/api/entries/by-slug/{quote(slug, safe='')}")
