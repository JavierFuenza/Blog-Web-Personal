"""Pruebas de seguridad del blog (blog.javierfuenzam.com).

Los identificadores (BLOG-01, ...) son los de docs/seguridad.md, donde estan el
detalle de cada hallazgo y como arreglarlo.

Las pruebas marcadas con `pendiente(...)` describen el comportamiento seguro que
TODAVIA NO existe: hoy fallan a proposito (xfail estricto). Cuando se arregla el
hallazgo, la prueba pasa, pytest la informa como XPASS y la corrida falla: en ese
momento se borra el marcador `pendiente`. La meta es cero xfail.

    uv run pytest
"""

import asyncio
import posixpath
import re
import sys
import tomllib
import types
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from src import feed, render, views

ROOT = Path(__file__).resolve().parent.parent

# main.py importa modulos que solo existen en el runtime de Workers.
for _nombre in ("workers", "asgi", "js"):
    sys.modules.setdefault(_nombre, types.ModuleType(_nombre))
sys.modules["workers"].WorkerEntrypoint = object
sys.modules["js"].fetch = None
sys.path.insert(0, str(ROOT / "src"))
import api_client  # noqa: E402
import main  # noqa: E402

XSS = '"><script>alert(1)</script><img src=x onerror=alert(1)>'
API = "https://api.example"


def pendiente(ident, motivo):
    return pytest.mark.xfail(strict=True, reason=f"{ident} (docs/seguridad.md): {motivo}")


class _Detector(HTMLParser):
    """Recorre las etiquetas REALES del HTML (no el texto escapado) y anota lo activo."""

    PELIGROSAS = {"script", "iframe", "frame", "frameset", "object", "embed", "applet", "svg", "math",
                  "base", "form", "link"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.problemas = []

    def handle_starttag(self, tag, attrs):
        if tag in self.PELIGROSAS:
            self.problemas.append(f"<{tag}>")
        for nombre, valor in attrs:
            limpio = re.sub(r"[\x00-\x20]", "", (valor or "")).lower()
            if nombre.startswith("on"):
                self.problemas.append(f"{tag}[{nombre}]")
            elif nombre in ("href", "src", "action", "formaction", "xlink:href") and \
                    limpio.startswith(("javascript:", "data:", "vbscript:")):
                self.problemas.append(f"{tag}[{nombre}={valor}]")
            elif tag == "meta" and nombre == "http-equiv" and limpio == "refresh":
                self.problemas.append("meta refresh")

    handle_startendtag = handle_starttag


def sin_html_activo(html):
    """True si el HTML no tiene etiquetas peligrosas, manejadores on*= ni URLs javascript:/data:/vbscript:."""
    d = _Detector()
    d.feed(html)
    d.close()
    assert not d.problemas, d.problemas
    return True


def test_el_detector_detecta():
    for malo in ("<script>x</script>", '<img src=x onerror="a()">', '<a href=" JaVa\tScript:x">y</a>',
                 '<a href="&#106;avascript:x">y</a>', "<svg/onload=x>"):
        with pytest.raises(AssertionError):
            sin_html_activo(malo)
    assert sin_html_activo('<p title="&quot;&gt;&lt;script&gt;">&lt;script&gt;</p><a href="https://x.cl">x</a>')


# --- Markdown -----------------------------------------------------------------------------

@pytest.mark.parametrize("md", [
    "[x](javascript:alert(1))", "[x](JaVaScRiPt:alert(1))", "[x](  javascript:alert(1))",
    "[x](&#106;avascript:alert(1))", "![i](javascript:alert(1))", "[x](data:text/html;base64,PHNjcmlwdD4=)",
    "[x](vbscript:msgbox(1))", "[x]: javascript:alert(1)\n\n[a][x]", "<javascript:alert(1)>",
])
def test_markdown_neutraliza_enlaces_peligrosos(md):
    assert sin_html_activo(render.to_html(md))


@pytest.mark.parametrize("md", [
    "<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "<iframe src=//evil.example></iframe>",
    '<a href="javascript:alert(1)">x</a>', "<svg onload=alert(1)>", "texto <b onmouseover=alert(1)>x</b>",
    "```\n</code></pre><script>alert(1)</script>\n```", "`<script>alert(1)</script>`",
])
def test_markdown_escapa_html_crudo(md):
    assert sin_html_activo(render.to_html(md))


@pendiente("BLOG-03", "mistune no esta fijado a >=3: con mistune 2 los enlaces javascript: pasan")
def test_mistune_fijado_a_version_segura():
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    mistune = next(d for d in deps if d.lower().startswith("mistune"))
    assert re.search(r">=\s*3", mistune), mistune


# --- Plantillas y RSS ----------------------------------------------------------------------

def test_lista_escapa_titulo_extracto_y_slug():
    html = views.render_list([{"slug": XSS, "title": XSS, "excerpt": XSS, "published_at": None}],
                             page=1, has_prev=False, has_next=False)
    assert sin_html_activo(html)


def test_post_escapa_titulo_descripcion_y_url():
    html = views.render_post({"title": XSS, "published_at": None}, body_html="<p>ok</p>",
                             description=XSS, url=f"https://blog.javierfuenzam.com/{XSS}")
    assert sin_html_activo(html)


@pytest.mark.parametrize("titulo", [XSS, "a ]]> b", "a & b < c", "</title><script>x</script>"])
def test_rss_escapa_y_es_xml_valido(titulo):
    xml = feed.build_rss([{"slug": XSS, "title": titulo, "excerpt": XSS,
                           "published_at": "2026-01-01T00:00:00"}], "https://blog.javierfuenzam.com")
    raiz = ET.fromstring(xml)
    assert raiz.find("channel/item/title").text == titulo


# --- Worker completo (ASGI sin red) -------------------------------------------------------

class Respuesta:
    def __init__(self, status=404, datos=None):
        self.status, self.ok, self._datos = status, 200 <= status < 300, datos

    async def json(self):
        return types.SimpleNamespace(to_py=lambda: self._datos)


@pytest.fixture
def api_falsa(monkeypatch):
    """Reemplaza js.fetch: guarda las URLs pedidas y responde lo que diga `respuestas`."""
    pedidas, respuestas = [], {}

    async def fetch(url):
        pedidas.append(url)
        for patron, resp in respuestas.items():
            if patron in url:
                return resp
        return Respuesta(404)

    monkeypatch.setattr(api_client, "fetch", fetch)
    return types.SimpleNamespace(pedidas=pedidas, respuestas=respuestas)


def pedir(ruta, query=""):
    mensajes = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(m):
        mensajes.append(m)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
             "scheme": "https", "path": ruta, "raw_path": ruta.encode(), "query_string": query.encode(),
             "root_path": "", "headers": [(b"host", b"blog.javierfuenzam.com")],
             "client": ("203.0.113.1", 1234), "server": ("blog.javierfuenzam.com", 443),
             "env": types.SimpleNamespace(API_BASE=API)}
    asyncio.run(main.app(scope, receive, send))
    inicio = next(m for m in mensajes if m["type"] == "http.response.start")
    cuerpo = b"".join(m.get("body", b"") for m in mensajes if m["type"] == "http.response.body")
    cabeceras = {k.decode().lower(): v.decode() for k, v in inicio["headers"]}
    return inicio["status"], cabeceras, cuerpo.decode()


def test_404_no_refleja_el_slug(api_falsa):
    status, _, html = pedir(f"/{XSS}")
    assert status == 404 and sin_html_activo(html)


def test_post_con_enlace_javascript_se_neutraliza(api_falsa):
    api_falsa.respuestas["/by-slug/hola"] = Respuesta(200, {
        "slug": "hola", "title": XSS, "published_at": None,
        "body": "[clic](javascript:alert(1)) <script>alert(1)</script>"})
    status, _, html = pedir("/hola")
    assert status == 200 and sin_html_activo(html)


@pytest.mark.parametrize("slug", ["a?limit=1000", "a#x", "..", ".", "a/../../api/posts", "a b"])
def test_slug_no_altera_la_peticion_a_la_api(api_falsa, slug):
    asyncio.run(api_client.get_post_by_slug(API, slug))
    for url in api_falsa.pedidas:
        partes = urlsplit(url)
        assert partes.query == "" and partes.fragment == ""
        assert partes.path.startswith("/api/entries/by-slug/")
        assert posixpath.normpath(partes.path) == partes.path
        assert partes.path.count("/") == 4 and " " not in partes.path


def test_slug_valido_llega_intacto_a_la_api(api_falsa):
    asyncio.run(api_client.get_post_by_slug(API, "mi-slug_1.2~x"))
    assert api_falsa.pedidas == [f"{API}/api/entries/by-slug/mi-slug_1.2~x"]


@pytest.mark.parametrize("slug", ["a?limit=1000", "a#x", "..", ".", "a/../../api/posts", "a b", "", None, "x" * 201])
def test_slug_invalido_no_sale_a_la_red(api_falsa, slug):
    assert asyncio.run(api_client.get_post_by_slug(API, slug)) is None
    assert api_falsa.pedidas == []


@pendiente("BLOG-02", "el blog no manda cabeceras de seguridad (CSP, nosniff, frame-ancestors)")
@pytest.mark.parametrize("ruta", ["/", "/hola", "/rss.xml", "/no-existe"])
def test_cabeceras_de_seguridad(api_falsa, monkeypatch, ruta):
    async def get_posts(base, limit, offset):
        return [{"slug": "hola", "title": "Hola", "excerpt": "x", "published_at": None}]

    monkeypatch.setattr(api_client, "get_posts", get_posts)
    api_falsa.respuestas["/by-slug/hola"] = Respuesta(200, {"slug": "hola", "title": "Hola", "body": "x"})
    _, h, _ = pedir(ruta)
    assert h.get("x-content-type-options") == "nosniff"
    if ruta != "/rss.xml":
        csp = h.get("content-security-policy", "")
        assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp
        assert "script-src" not in csp or "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";")[0]
        assert h.get("referrer-policy")


@pendiente("BLOG-04", "FastAPI publica /docs y /openapi.json (Swagger carga JS de un CDN en este origen)")
@pytest.mark.parametrize("ruta", ["/docs", "/redoc", "/openapi.json"])
def test_sin_documentacion_automatica(api_falsa, ruta):
    status, _, html = pedir(ruta)
    assert "swagger" not in html.lower() and "redoc" not in html.lower() and '"openapi"' not in html
