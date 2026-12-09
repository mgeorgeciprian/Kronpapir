"""Clientul HTTP pentru Iarna în Brașov: PoliteClient (robots.txt, 2 s, retry) + cache pe disc + TLS.

Cache: răspunsurile se păstrează `cache_ttl` secunde în data/cache/iarna/, ca o rulare repetată
(manuală sau după o eroare) să nu mai ceară aceleași pagini.

TLS: politiaromana.ro trimite doar certificatul propriu, fără certificatul intermediar Sectigo
(„unable to get local issuer certificate”). Browserele îl descarcă singure (AIA); noi îl avem în
`certs/` (certificat public, descărcat din http://crt.sectigo.com/SectigoPublicServerAuthenticationCADVR36.crt,
valabil până în 2036) și îl adăugăm la autoritățile sistemului. Verificarea rămâne completă:
lanțul trebuie să ajungă tot la rădăcina Sectigo din sistem, iar numele de host se verifică.
"""
import hashlib
import ssl
import time
import urllib.request
from pathlib import Path

from sources.http import PoliteClient

CERT_DIR = Path(__file__).resolve().parent / "certs"


def ssl_context():
    ctx = ssl.create_default_context()
    for pem in sorted(CERT_DIR.glob("*.pem")):
        ctx.load_verify_locations(cafile=str(pem))
    return ctx


class IarnaClient(PoliteClient):
    def __init__(self, cache_dir=None, cache_ttl=900, **kw):
        super().__init__(cache_dir=cache_dir, cache_ttl=cache_ttl, **kw)
        self._ctx = ssl_context()

    def _send(self, req):
        with urllib.request.urlopen(req, timeout=self.timeout, context=self._ctx) as resp:
            return resp.status, resp.read()

    def get(self, url, accept="*/*", max_bytes=5_000_000):
        """GET cu cache pe disc (bytes). Ce e în cache și mai nou de cache_ttl nu se mai cere."""
        path = None
        if self.cache_dir:
            path = self.cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".bin")
            if path.exists() and time.time() - path.stat().st_mtime < self.cache_ttl:
                return path.read_bytes()
        raw = self.request_bytes(url, accept=accept, max_bytes=max_bytes)
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(raw)
            tmp.replace(path)
        return raw
