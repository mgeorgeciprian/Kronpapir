"""
KronPapir - Romanian Local News Aggregator
Brașov/Covasna Area
"""

import gzip
import hashlib
import json
import os
import uuid
import random
import re
import threading
import time
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from html import escape as html_escape
from pathlib import Path
from functools import wraps
from contextlib import contextmanager

try:
    import fcntl  # POSIX only; the production server is Linux
except ImportError:  # pragma: no cover
    fcntl = None

from flask import Flask, render_template, jsonify, request, abort, session, redirect, url_for, Response
from werkzeug.security import generate_password_hash, check_password_hash

import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from editorial import presentation as pres  # noqa: E402
from editorial import store as editorial_store  # noqa: E402
from editorial import markdown_export  # noqa: E402
from web import jobs as jobs_web  # noqa: E402
from web import agenda as agenda_web  # noqa: E402
from web import business as business_web  # noqa: E402
from web import avarii as avarii_web  # noqa: E402
from web import autorizatii as autorizatii_web  # noqa: E402
from web import posturi as posturi_web  # noqa: E402
from web import iarna as iarna_web  # noqa: E402
from web import vreme as vreme_web  # noqa: E402
from web import azi as azi_web  # noqa: E402
from web import ratbv as ratbv_web  # noqa: E402
from web import imobiliare as imobiliare_web  # noqa: E402
from web import sport as sport_web  # noqa: E402
from web import educatie as educatie_web  # noqa: E402

app = Flask(__name__, template_folder='../templates', static_folder='../static')
app.config['JSON_SORT_KEYS'] = False
app.secret_key = os.getenv('FLASK_SECRET_KEY', 'kronpapir-secret-key-change-this')

_BUCHAREST = ZoneInfo('Europe/Bucharest')

# Configuration
BASE_DIR = Path(__file__).parent.parent
DATA_DIR = BASE_DIR / 'data' / 'processed'
RAW_ARTICLES_DIR = BASE_DIR / 'data' / 'articles'

# Admin configuration
ADMIN_PASSWORD = os.getenv('ADMIN_PASSWORD', 'kronpapir2026')

# Contributor configuration
CONTRIBUTORS_DIR = BASE_DIR / 'data' / 'contributors'
CONTRIBUTORS_FILE = CONTRIBUTORS_DIR / 'users.json'
CONTRIBUTOR_ARTICLES_DIR = CONTRIBUTORS_DIR / 'articles'

# AdSense configuration
ADSENSE_CLIENT_ID = os.getenv('ADSENSE_CLIENT_ID', '').strip()
# AdSense pornește doar cu un ID real (ca-pub- + 16 cifre) și ADSENSE_ENABLED=true în .env.
ADSENSE_ENABLED = (os.getenv('ADSENSE_ENABLED', 'false').lower() == 'true'
                   and re.fullmatch(r'ca-pub-\d{16}', ADSENSE_CLIENT_ID) is not None)
# Sloturi manuale opționale; fără ele, reclamele vin din „Anunțuri automate” (setate în contul AdSense).
ADSENSE_SLOT_HEADER = os.getenv('ADSENSE_SLOT_HEADER', '').strip()
ADSENSE_SLOT_FOOTER = os.getenv('ADSENSE_SLOT_FOOTER', '').strip()
GA_MEASUREMENT_ID = os.getenv('GA_MEASUREMENT_ID', 'G-1FXEVTYR8T').strip()
GOOGLE_SEARCH_CONSOLE_TOKEN = os.getenv('GOOGLE_SEARCH_CONSOLE_TOKEN', '')
PIXABAY_API_KEY = os.getenv('PIXABAY_API_KEY', '')

# Email (contact form)
SMTP_EMAIL = os.getenv('SMTP_EMAIL', '')
SMTP_PASSWORD = os.getenv('SMTP_PASSWORD', '')
CONTACT_DIR = BASE_DIR / 'data' / 'contact'
GA4_ENABLED = os.getenv('GA4_ENABLED', 'false').lower() == 'true'
GA4_MEASUREMENT_ID = os.getenv('GA4_MEASUREMENT_ID', '')

# Analytics configuration
ANALYTICS_DIR = BASE_DIR / 'data' / 'analytics'


# Security headers
@app.after_request
def add_security_headers(response):
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'SAMEORIGIN'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    response.headers['Permissions-Policy'] = 'geolocation=(), microphone=(), camera=()'
    response.headers['X-XSS-Protection'] = '1; mode=block'
    if not app.debug:
        response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
    return response


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('admin_logged_in'):
            return redirect(url_for('admin_login'))
        return f(*args, **kwargs)
    return decorated


def contributor_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('contributor_id'):
            return redirect(url_for('contributor_login'))
        return f(*args, **kwargs)
    return decorated


_contributors_lock = threading.Lock()


def load_contributors():
    """Load all contributors from users.json."""
    with _contributors_lock:
        if CONTRIBUTORS_FILE.exists():
            with open(CONTRIBUTORS_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data.get('contributors', [])
    return []


def save_contributors(contributors_list):
    """Save contributors list to users.json."""
    CONTRIBUTORS_DIR.mkdir(parents=True, exist_ok=True)
    with _contributors_lock:
        with open(CONTRIBUTORS_FILE, 'w', encoding='utf-8') as f:
            json.dump({'contributors': contributors_list}, f, ensure_ascii=False, indent=2)


def get_contributor_by_id(cid):
    """Find a contributor by ID."""
    for c in load_contributors():
        if c.get('id') == cid:
            return c
    return None


def get_contributor_by_email(email):
    """Find a contributor by email."""
    for c in load_contributors():
        if c.get('email', '').lower() == email.lower():
            return c
    return None


def load_contributor_articles(contributor_id, status_filter=None):
    """Load articles for a specific contributor."""
    articles = []
    articles_dir = CONTRIBUTOR_ARTICLES_DIR / contributor_id
    if not articles_dir.exists():
        return articles
    for json_file in sorted(articles_dir.glob('*.json'), reverse=True):
        try:
            with open(json_file, 'r', encoding='utf-8') as f:
                art = json.load(f)
            if status_filter and art.get('status') != status_filter:
                continue
            articles.append(art)
        except Exception as e:
            print(f"Error loading contributor article {json_file}: {e}")
    articles.sort(key=lambda x: x.get('date', ''), reverse=True)
    return articles


def load_all_contributor_articles(status_filter=None):
    """Load all contributor articles (for admin review)."""
    articles = []
    if not CONTRIBUTOR_ARTICLES_DIR.exists():
        return articles
    for contributor_dir in CONTRIBUTOR_ARTICLES_DIR.iterdir():
        if not contributor_dir.is_dir():
            continue
        for json_file in contributor_dir.glob('*.json'):
            try:
                with open(json_file, 'r', encoding='utf-8') as f:
                    art = json.load(f)
                if status_filter and art.get('status') != status_filter:
                    continue
                articles.append(art)
            except Exception as e:
                print(f"Error loading contributor article {json_file}: {e}")
    articles.sort(key=lambda x: x.get('date', ''), reverse=True)
    return articles


def save_contributor_article(article):
    """Save a contributor article to its directory."""
    cid = article.get('contributor_id')
    aid = article.get('id')
    article_dir = CONTRIBUTOR_ARTICLES_DIR / cid
    article_dir.mkdir(parents=True, exist_ok=True)
    with open(article_dir / f"{aid}.json", 'w', encoding='utf-8') as f:
        json.dump(article, f, ensure_ascii=False, indent=2)


def get_contributor_article(contributor_id, article_id):
    """Get a single contributor article."""
    article_file = CONTRIBUTOR_ARTICLES_DIR / contributor_id / f"{article_id}.json"
    if article_file.exists():
        with open(article_file, 'r', encoding='utf-8') as f:
            return json.load(f)
    return None


def update_contributor_article_count(contributor_id):
    """Recount approved articles for a contributor and update."""
    contributors = load_contributors()
    approved = len(load_contributor_articles(contributor_id, status_filter='approved'))
    for c in contributors:
        if c.get('id') == contributor_id:
            c['article_count'] = approved
            break
    save_contributors(contributors)


# Categories
CATEGORIES = {
    'local': 'Știri Locale',
    'politica': 'Politică',
    'economie': 'Economie',
    'cultura': 'Cultură',
    'sport': 'Sport',
    'sanatate': 'Sănătate',
    'social': 'Social',
    'mediu': 'Mediu',
    'tehnologie': 'Tehnologie'
}

# Article categories for admin panel
ARTICLE_CATEGORIES = [
    'politica',
    'economie',
    'sport',
    'cultura',
    'social',
    'educatie',
    'sanatate',
    'tehnologie',
    'evenimente',
    'accidente'
]


def _truncate_at_sentence(text, max_len=200):
    """Truncate text at the first complete sentence within max_len."""
    paragraphs = re.findall(r'<p>(.*?)</p>', text, re.DOTALL)
    if paragraphs:
        clean = ' '.join(re.sub(r'<[^>]+>', '', p).strip() for p in paragraphs)
    else:
        clean = re.sub(r'<[^>]+>', '', text).strip()
    if len(clean) <= max_len:
        return clean
    for match in re.finditer(r'[.!?](?:\s|$)', clean):
        pos = match.start()
        if clean[pos] == '.' and pos > 0 and clean[pos - 1].isdigit():
            continue
        if pos + 1 <= max_len and pos >= 40:
            return clean[:pos + 1]
    truncated = clean[:max_len]
    last_space = truncated.rfind(' ')
    if last_space > 50:
        return truncated[:last_space] + '...'
    return truncated + '...'


def generate_slug(title):
    """Generate URL-friendly slug from title."""
    slug = title.lower()
    slug = re.sub(r'[^\w\s-]', '', slug)
    slug = re.sub(r'[-\s]+', '-', slug)
    return slug.strip('-')


def article_exists(article_id):
    """True if a processed article is on disk as <id>.json or <id>.json.gz."""
    return any((DATA_DIR / f"{article_id}{ext}").exists() for ext in ('.json', '.json.gz'))


def read_article_file(path):
    """Parse a processed article file, compressed or not."""
    if path.name.endswith('.gz'):
        with gzip.open(path, 'rb') as f:
            return json.loads(f.read())
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def find_article_file(article_id):
    """Return the file holding an article (.json wins over .json.gz), or None.

    Tries the filename first, then the 'id' inside each file: /admin/brute saves
    AI rewrites as <raw id>.json although the rewriter gives them a new uuid.
    """
    for ext in ('.json', '.json.gz'):
        path = DATA_DIR / f"{article_id}{ext}"
        if path.exists():
            return path
    for path in sorted(DATA_DIR.glob('*.json')) + sorted(DATA_DIR.glob('*.json.gz')):
        try:
            data = read_article_file(path)
        except Exception:
            continue
        if isinstance(data, dict) and data.get('id') == article_id:
            return path
    return None


_articles_cache = {'key': None, 'articles': []}
_articles_cache_lock = threading.Lock()


def _processed_dir_signature():
    """Amprenta folderului: nume, mtime și mărime pentru fiecare fișier (doar stat, fără citire)."""
    sig = []
    with os.scandir(DATA_DIR) as it:
        for entry in it:
            if entry.name.endswith(('.json', '.json.gz')):
                st = entry.stat()
                sig.append((entry.name, st.st_mtime_ns, st.st_size))
    sig.sort()
    return (str(DATA_DIR), hash(tuple(sig)))


def _read_all_processed():
    """Citește de pe disc toate articolele publicate (.json are prioritate față de .json.gz)."""
    articles = []
    json_files = sorted(DATA_DIR.glob('*.json'), reverse=True)
    for json_file in json_files:
        try:
            with open(json_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception as e:
            print(f"Error loading article {json_file.name}: {e}")
            continue
        if isinstance(data, list):
            articles.extend(data)
        else:
            articles.append(data)

    json_names = {f.name for f in json_files}
    seen_ids = {a.get('id') for a in articles} - {None}
    for gz_file in sorted(DATA_DIR.glob('*.json.gz'), reverse=True):
        if gz_file.name.removesuffix('.gz') in json_names:
            continue
        try:
            data = read_article_file(gz_file)
        except Exception as e:
            print(f"Error loading article {gz_file.name}: {e}")
            continue
        items = data if isinstance(data, list) else [data]
        articles.extend(a for a in items if a.get('id') not in seen_ids)

    # Plasă de siguranță: o ciornă ajunsă din greșeală în processed nu apare pe site.
    return [a for a in articles if isinstance(a, dict) and a.get('status') not in editorial_store.DRAFT_STATUSES]


def _cached_processed_articles():
    """Articolele publicate, din memorie; se recitesc doar când se schimbă un fișier."""
    key = _processed_dir_signature()
    with _articles_cache_lock:
        if _articles_cache['key'] != key:
            _articles_cache['articles'] = _read_all_processed()
            _articles_cache['key'] = key
        cached = _articles_cache['articles']
    # Copii superficiale: apelanții modifică articolele (slug, update) fără să strice cache-ul.
    return [dict(a) for a in cached]


def load_articles(limit=None, category=None, is_national=False, all_types=False, editorials_only=False):
    """Load articles from processed data files (.json and .json.gz)."""
    articles = []

    if not DATA_DIR.exists():
        return articles

    try:
        articles = _cached_processed_articles()
    except Exception as e:
        print(f"Error loading articles: {e}")

    # Dublurile (aceeași știre din altă sursă) nu apar în liste; pagina lor face 301 spre original
    if not all_types:
        articles = [a for a in articles if not a.get('duplicate_of')]

    # Filter editorials only
    if editorials_only:
        articles = [a for a in articles if a.get('is_editorial') or a.get('category') == 'editorial']
    elif not all_types:
        # Exclude editorials from normal article lists
        if category:
            articles = [a for a in articles if a.get('category', '').lower() == category.lower()]
        elif is_national:
            articles = [a for a in articles if a.get('type', 'local') == 'national' and not a.get('is_editorial')]
        else:
            articles = [a for a in articles if a.get('type', 'local') != 'national' and not a.get('is_editorial')]
    else:
        # Filter by category even in all_types mode
        if category:
            articles = [a for a in articles if a.get('category', '').lower() == category.lower()]

    # Generate slugs for articles that don't have them
    for article in articles:
        if not article.get('slug'):
            article['slug'] = generate_slug(article.get('title', 'article'))

    # Sort by date
    articles = sorted(articles, key=lambda x: x.get('date', ''), reverse=True)

    # Limit results
    if limit:
        articles = articles[:limit]

    return articles


def _extract_text_from_html(html):
    """Extract readable text from raw HTML, stripping scripts/styles."""
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, 'html.parser')
        # Remove scripts and styles only (keep structural elements for text extraction)
        for tag in soup.find_all(['script', 'style', 'iframe', 'noscript']):
            tag.decompose()
        # Try to find the main article body first
        article = soup.find('article') or soup.find(class_=re.compile(r'article[-_]?(body|content|text)|post[-_]?(body|content)', re.I))
        if article:
            text = article.get_text(separator='\n', strip=True)
            if len(text) > 200:
                lines = [l.strip() for l in text.splitlines() if l.strip()]
                return '\n'.join(lines)
        # Fallback: get all text, then strip nav-like short lines
        text = soup.get_text(separator='\n', strip=True)
        lines = [l.strip() for l in text.splitlines() if l.strip() and len(l.strip()) > 20]
        return '\n'.join(lines)
    except Exception:
        return ''


def _ensure_content(article):
    """Ensure article has usable text content for the AI rewriter."""
    content = article.get('content') or article.get('text') or ''
    # If content is too short and we have original_text (raw HTML), extract from it
    if len(content) < 200 and article.get('original_text'):
        extracted = _extract_text_from_html(article['original_text'])
        if len(extracted) > len(content):
            article['content'] = extracted
    return article


def load_raw_articles():
    """Load raw articles from data/articles/{source}/*.json directories."""
    articles = []

    if not RAW_ARTICLES_DIR.exists():
        return articles

    for json_file in RAW_ARTICLES_DIR.glob('**/*.json'):
        # Skip processed files and stats
        if '_processed' in json_file.name or json_file.name == 'scraper_stats.json':
            continue
        # Only consider files inside subdirectories (source folders)
        if json_file.parent == RAW_ARTICLES_DIR:
            continue

        try:
            with open(json_file, 'r', encoding='utf-8') as f:
                data = json.load(f)

            items = data if isinstance(data, list) else [data]
            for art in items:
                art_id = art.get('id') or json_file.stem
                art['id'] = art_id
                art['source_id'] = json_file.parent.name
                art['is_processed'] = article_exists(art_id)
                articles.append(art)
        except Exception as e:
            print(f"Error loading raw article {json_file}: {e}")

    # Sort by date descending
    articles.sort(key=lambda x: x.get('date', ''), reverse=True)
    return articles


def _fallback_copy_web(article):
    """Create an unprocessed copy of a raw article for the website."""
    article = _ensure_content(article)
    content = article.get('content') or article.get('text') or ''
    return {
        'id': article.get('id', ''),
        'title': article.get('title', 'Fără titlu'),
        'seo_title': article.get('title', 'Fără titlu')[:60],
        'content': content,
        'excerpt': _truncate_at_sentence(content, 200),
        'meta_description': _truncate_at_sentence(content, 155),
        'slug': '',
        'keywords': [],
        'category': article.get('category', 'Social'),
        'type': 'national' if article.get('category') == 'national' or article.get('source_category') == 'national' else 'local',
        'source': article.get('source', ''),
        'url': article.get('url', ''),
        'image': article.get('image_url') or article.get('image', ''),
        'date': article.get('date') or article.get('published') or datetime.now().isoformat(),
        'author': 'Redacția KronPapir',
        'processed': False,
    }


_analytics_lock = threading.Lock()
_ANALYTICS_SKIP = ('/static', '/admin', '/api/', '/robots', '/sitemap', '/google6', '/colaborator/panou',
                   '/colaborator/scrie', '/colaborator/editeaza', '/colaborator/sterge', '/colaborator/login',
                   '/colaborator/logout', '/colaborator/inregistrare', '/llms.txt', '/favicon.ico')


def _empty_analytics(today):
    return {'date': today, 'total_views': 0, 'unique_visitors': 0, 'bot_views': 0, 'visitors': [],
            'human_views': 0, 'human_visitors': 0, 'humans': [],
            'pages': {}, 'referrers': {}, 'utm_sources': {}, 'utm_campaigns': {}, 'views': []}


def _analytics_day(dt=None):
    """Ziua statisticilor, pe ora României (serverul poate rula pe UTC)."""
    return (dt or datetime.now(_BUCHAREST)).astimezone(_BUCHAREST).strftime('%Y-%m-%d')


def _client_ip():
    """IP-ul real al vizitatorului.

    Ordinea: CF-Connecting-IP (pus de Cloudflare), X-Real-IP (pus de nginx), apoi ULTIMA adresă din
    X-Forwarded-For (adăugată de proxy-ul nostru). Prima adresă din X-Forwarded-For o poate trimite
    oricine, deci nu o folosim.
    """
    for header in ('CF-Connecting-IP', 'X-Real-IP'):
        value = (request.headers.get(header) or '').strip()
        if value:
            return value
    forwarded = request.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[-1].strip()
    return request.remote_addr or ''


_BOT_UA_MARKERS = ('bot', 'crawler', 'spider', 'curl', 'wget', 'python-requests', 'headless',
                   'facebookexternalhit', 'preview', 'lighthouse', 'pagespeed', 'monitor', 'scrapy',
                   'httpclient', 'go-http', 'java/', 'okhttp', 'axios', 'node-fetch')


def _looks_like_bot():
    """Boții declarați și scripturile: fără User-Agent de browser sau fără Accept-Language."""
    ua = (request.headers.get('User-Agent') or '').lower()
    return (not ua or len(ua) < 20 or not request.headers.get('Accept-Language')
            or any(marker in ua for marker in _BOT_UA_MARKERS))


def _visitor_id(day):
    """Id anonim pe zi: hash din IP + user agent + dată + cheia secretă.

    Nu se pune niciun cookie și IP-ul nu se salvează. Data intră în hash, deci același om
    primește alt id în fiecare zi și nu poate fi urmărit de la o zi la alta.
    """
    raw = f"{app.secret_key}|{day}|{_client_ip()}|{request.headers.get('User-Agent', '')}"
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def _read_analytics(path, today):
    """Citește fișierul zilei; dacă e stricat, păstrează o copie .corrupt și recuperează ce se poate."""
    if not path.exists():
        return _empty_analytics(today)
    text = path.read_text(encoding='utf-8')
    try:
        data, _ = json.JSONDecoder(strict=False).raw_decode(text)
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    try:
        path.with_suffix(f'.corrupt-{int(time.time())}').write_text(text, encoding='utf-8')
    except OSError:
        pass
    return _empty_analytics(today)


def _write_analytics(path, data):
    """Scriere atomică: fișierul zilei nu ajunge niciodată pe jumătate scris."""
    tmp = path.with_suffix(f'.tmp-{os.getpid()}')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def record_bot_view(today=None):
    """Numără o afișare de la un bot (bot_views), fără să o pună la vizite."""
    record_view(None, today)


def record_view(view, today=None):
    """Adaugă o vizită în data/analytics/<zi>.json.

    Gunicorn rulează mai multe procese: lock pe fișier (flock) între procese, plus scriere atomică,
    ca fișierul să nu ajungă niciodată pe jumătate scris.
    """
    import fcntl
    today = today or _analytics_day()
    ANALYTICS_DIR.mkdir(parents=True, exist_ok=True)
    path = ANALYTICS_DIR / f'{today}.json'
    with _analytics_lock, open(ANALYTICS_DIR / '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = _read_analytics(path, today)
            if view is None:  # bot: doar numărul, fără pagină sau referrer
                data['bot_views'] = data.get('bot_views', 0) + 1
                _write_analytics(path, data)
                return
            data['total_views'] = data.get('total_views', 0) + 1
            visitor = view.pop('visitor', None)
            if visitor:
                visitors = set(data.get('visitors', []))
                visitors.add(visitor)
                data['visitors'] = sorted(visitors)
                data['unique_visitors'] = len(visitors)
            pages = data.setdefault('pages', {})
            pages[view['path']] = pages.get(view['path'], 0) + 1
            refs = data.setdefault('referrers', {})
            refs[view['referrer']] = refs.get(view['referrer'], 0) + 1
            if view['utm_source']:
                src = data.setdefault('utm_sources', {})
                src[view['utm_source']] = src.get(view['utm_source'], 0) + 1
            if view['utm_campaign']:
                camp = data.setdefault('utm_campaigns', {}).setdefault(
                    view['utm_campaign'], {'count': 0, 'source': view['utm_source']})
                camp['count'] = camp.get('count', 0) + 1
            data['views'] = (data.get('views', []) + [view])[-500:]
            _write_analytics(path, data)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def record_human(visitor, today=None):
    """Vizitator confirmat: pagina a rulat JavaScript în browser (semnalul /api/v).

    Cei mai mulți roboți descarcă HTML-ul fără să ruleze scripturi, deci nu ajung aici.
    `human_visitors` e cifra de „vizitatori unici” din panou; `unique_visitors` rămâne cifra brută.
    """
    import fcntl
    today = today or _analytics_day()
    ANALYTICS_DIR.mkdir(parents=True, exist_ok=True)
    path = ANALYTICS_DIR / f'{today}.json'
    with _analytics_lock, open(ANALYTICS_DIR / '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = _read_analytics(path, today)
            data['human_views'] = data.get('human_views', 0) + 1
            humans = set(data.get('humans', []))
            humans.add(visitor)
            data['humans'] = sorted(humans)
            data['human_visitors'] = len(humans)
            _write_analytics(path, data)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


@app.route('/api/v', methods=['POST'])
def analytics_beacon():
    """Semnalul trimis de browser după ce pagina s-a încărcat (navigator.sendBeacon, fără cookie)."""
    try:
        if not _looks_like_bot() and not session.get('admin_logged_in'):
            path = (request.get_data(as_text=True) or '')[:300]
            if path.startswith('/') and not path.startswith(_ANALYTICS_SKIP):
                record_human(_visitor_id(_analytics_day()))
    except Exception as e:
        print(f"Analytics beacon error: {e}")
    return ('', 204)


@app.after_request
def track_visit(response):
    """Statistici interne: doar paginile care există (200, HTML sau Markdown), fără boți și fără admin."""
    try:
        path = request.path
        if request.method != 'GET' or response.status_code != 200 or path.startswith(_ANALYTICS_SKIP):
            return response
        if not (response.mimetype or '').startswith(('text/html', 'text/markdown')):
            return response
        # Prefetch/prerender din browser nu e o vizită; nici adminul care se uită pe site
        purpose = (request.headers.get('Sec-Purpose') or request.headers.get('Purpose') or '').lower()
        if 'prefetch' in purpose or 'prerender' in purpose or session.get('admin_logged_in'):
            return response
        if _looks_like_bot():
            # Browserele reale trimit mereu Accept-Language; boții de obicei nu
            record_bot_view()
            return response
        referrer = request.referrer or ''
        try:
            referrer_domain = urllib.parse.urlparse(referrer).netloc or 'direct' if referrer else 'direct'
        except Exception:
            referrer_domain = 'direct'
        record_view({
            'path': path,
            'referrer': referrer_domain,
            'utm_source': request.args.get('utm_source', ''),
            'utm_medium': request.args.get('utm_medium', ''),
            'utm_campaign': request.args.get('utm_campaign', ''),
            'timestamp': datetime.now(_BUCHAREST).isoformat(timespec='seconds'),
            'visitor': _visitor_id(_analytics_day()),
        })
    except Exception as e:
        print(f"Analytics tracking error: {e}")
    return response


@app.route('/')
def index():
    """Homepage - latest local news with national summary sidebar."""
    if wants_markdown():
        return markdown_response(markdown_export.llms_txt(load_articles(limit=200)), canonical='https://kronpapir.ro/')
    local_articles = load_articles(limit=10, is_national=False)
    national_articles = load_articles(limit=5, is_national=True)
    editorial_articles = load_articles(limit=3, editorials_only=True)
    featured = local_articles[0] if local_articles else None
    latest = local_articles[1:7] if len(local_articles) > 1 else []
    most_read = local_articles[7:10] if len(local_articles) > 7 else []
    winter = iarna_web.home_box()

    return render_template(
        'index.html',
        featured=featured,
        latest=latest,
        national=national_articles,
        editorials=editorial_articles,
        most_read=most_read,
        primaria=business_web.primaria_sidebar(),
        winter=winter,
        azi=azi_web.strip(meteo=vreme_web.widget(), winter=winter),
        categories=CATEGORIES,
        adsense_enabled=ADSENSE_ENABLED,
        adsense_client_id=ADSENSE_CLIENT_ID
    )


@app.route('/local')
def local_news():
    """All local news with pagination."""
    page = request.args.get('page', 1, type=int)
    per_page = 15

    all_articles = load_articles(is_national=False)
    total = len(all_articles)
    start = (page - 1) * per_page
    end = start + per_page
    articles = all_articles[start:end]

    total_pages = (total + per_page - 1) // per_page

    return render_template(
        'local.html',
        articles=articles,
        page=page,
        total_pages=total_pages,
        total=total,
        categories=CATEGORIES
    )


@app.route('/national')
def national_news():
    """National news summary."""
    page = request.args.get('page', 1, type=int)
    per_page = 15

    all_articles = load_articles(is_national=True)
    total = len(all_articles)
    start = (page - 1) * per_page
    end = start + per_page
    articles = all_articles[start:end]

    total_pages = (total + per_page - 1) // per_page

    return render_template(
        'national.html',
        articles=articles,
        page=page,
        total_pages=total_pages,
        total=total,
        categories=CATEGORIES
    )


@app.route('/categorie/<category>')
def category(category):
    """Articles by category with pagination."""
    page = request.args.get('page', 1, type=int)
    per_page = 15

    all_articles = load_articles(category=category, is_national=False)
    total = len(all_articles)
    start = (page - 1) * per_page
    end = start + per_page
    articles = all_articles[start:end]

    total_pages = (total + per_page - 1) // per_page
    category_name = CATEGORIES.get(category, category)

    return render_template(
        'category.html',
        articles=articles,
        category=category,
        category_name=category_name,
        page=page,
        total_pages=total_pages,
        total=total,
        categories=CATEGORIES
    )


def wants_markdown() -> bool:
    """Clientul cere explicit Markdown (`Accept: text/markdown`) și nu preferă HTML-ul."""
    accept = request.accept_mimetypes
    explicit = any(value.lower() == 'text/markdown' for value, _ in accept)
    return explicit and accept['text/markdown'] >= accept['text/html']


def markdown_response(text: str, canonical: str = '', noindex: bool = False):
    resp = Response(text, mimetype='text/markdown')
    resp.headers['Content-Type'] = 'text/markdown; charset=utf-8'
    resp.headers['Vary'] = 'Accept'
    resp.headers['Cache-Control'] = 'public, max-age=300'
    if canonical:
        resp.headers['Link'] = f'<{canonical}>; rel="canonical"'
    if noindex:
        resp.headers['X-Robots-Tag'] = 'noindex'
    return resp


def article_page(current_article, as_markdown=False):
    """Pagina unui articol: HTML sau, la cerere, Markdown (aceeași adresă cu .md ori Accept: text/markdown)."""
    if as_markdown or wants_markdown():
        label = CATEGORIES.get(current_article.get('category', ''), '')
        return markdown_response(markdown_export.article_markdown(current_article, label),
                                 canonical=pres.article_url(current_article),
                                 noindex=pres.should_noindex(current_article))

    category = current_article.get('category')
    related = []
    if category:
        related = [
            a for a in load_articles(category=category)
            if a.get('id') != current_article.get('id')
        ][:5]

    contributor_info = None
    if current_article.get('contributor_id'):
        contributor_info = get_contributor_by_id(current_article['contributor_id'])

    resp = app.make_response(render_template(
        'article.html',
        article=current_article,
        related=related,
        contributor_info=contributor_info,
        categories=CATEGORIES,
        adsense_enabled=ADSENSE_ENABLED,
        adsense_client_id=ADSENSE_CLIENT_ID
    ))
    resp.headers['Vary'] = 'Accept'
    resp.headers['Link'] = f'<{markdown_export.markdown_url(current_article)}>; rel="alternate"; type="text/markdown"'
    return resp


@app.route('/articol/<article_id>')
def article(article_id):
    """Single article page."""
    as_markdown = article_id.endswith('.md')
    if as_markdown:
        article_id = article_id[:-3]
    all_articles = load_articles(all_types=True)

    # Find article by ID
    current_article = None
    for art in all_articles:
        if art.get('id') == article_id:
            current_article = art
            break

    if not current_article:
        abort(404)

    # Dublură a altei știri (aceeași știre din altă sursă): trimitem la articolul păstrat
    dup = current_article.get('duplicate_of') or {}
    if dup.get('slug') or dup.get('id'):
        target = f"/stiri/{dup['slug']}" if dup.get('slug') else f"/articol/{dup['id']}"
        return redirect(target + ('.md' if as_markdown else ''), code=301)

    return article_page(current_article, as_markdown)


@app.route('/stiri/<slug>')
def article_by_slug(slug):
    """Single article page accessed by slug."""
    as_markdown = slug.endswith('.md')
    if as_markdown:
        slug = slug[:-3]
    all_articles = load_articles(all_types=True)

    # Find article by slug
    current_article = None
    for art in all_articles:
        article_slug = art.get('slug') or generate_slug(art.get('title', ''))
        if article_slug == slug:
            current_article = art
            break

    if not current_article:
        abort(404)

    # Dublură a altei știri (aceeași știre din altă sursă): trimitem la articolul păstrat
    dup = current_article.get('duplicate_of') or {}
    if dup.get('slug') or dup.get('id'):
        target = f"/stiri/{dup['slug']}" if dup.get('slug') else f"/articol/{dup['id']}"
        return redirect(target + ('.md' if as_markdown else ''), code=301)

    return article_page(current_article, as_markdown)


@app.route('/editoriale')
def editoriale():
    """Editorialele redacției."""
    page = request.args.get('page', 1, type=int)
    per_page = 10

    all_editorials = load_articles(editorials_only=True)
    total = len(all_editorials)
    start = (page - 1) * per_page
    end = start + per_page
    articles = all_editorials[start:end]

    total_pages = (total + per_page - 1) // per_page

    # Featured editorial (most recent)
    featured_editorial = articles[0] if articles else None
    rest_editorials = articles[1:] if len(articles) > 1 else []

    return render_template(
        'editoriale.html',
        featured_editorial=featured_editorial,
        articles=rest_editorials,
        page=page,
        total_pages=total_pages,
        total=total,
        categories=CATEGORIES,
        adsense_enabled=ADSENSE_ENABLED,
        adsense_client_id=ADSENSE_CLIENT_ID
    )


@app.route('/localitate/<slug>')
def locality(slug):
    """Știri dintr-o localitate din zona Brașov (Săcele, Tărlungeni, ...)."""
    from utils.localities import LOCALITIES, detect_localities
    if slug not in LOCALITIES:
        abort(404)
    name = LOCALITIES[slug][0]
    page = request.args.get('page', 1, type=int)
    per_page = 15

    all_articles = [a for a in load_articles(all_types=True)
                    if not a.get('is_editorial') and slug in detect_localities(a)]
    total = len(all_articles)
    articles = all_articles[(page - 1) * per_page:page * per_page]

    return render_template(
        'category.html',
        articles=articles,
        category=None,
        category_name=f"Știri {name}",
        page_intro=f"Ultimele știri din {name} și împrejurimi: administrație, comunitate, școli, sport și anunțuri utile.",
        page=page,
        total_pages=(total + per_page - 1) // per_page,
        total=total,
        categories=CATEGORIES,
        localities={k: v[0] for k, v in LOCALITIES.items()},
    )


@app.route('/utile')
def utile():
    """Informații practice: întreruperi, programe, termene, restricții (ultimele 30 de zile)."""
    from utils.localities import LOCALITIES, is_service_article, is_recent
    page = request.args.get('page', 1, type=int)
    per_page = 15

    all_articles = [a for a in load_articles(all_types=True)
                    if not a.get('is_editorial') and a.get('type', 'local') != 'national'
                    and is_recent(a, 30) and is_service_article(a)]
    total = len(all_articles)
    articles = all_articles[(page - 1) * per_page:page * per_page]

    return render_template(
        'category.html',
        articles=articles,
        category=None,
        category_name="Informații utile Brașov",
        page_intro=("Întreruperi de apă și curent, restricții de trafic, programe, termene și alte anunțuri "
                    "practice din Brașov și împrejurimi, din ultimele 30 de zile. "
                    "În caz de urgență sunați la 112."),
        page=page,
        total_pages=(total + per_page - 1) // per_page,
        total=total,
        categories=CATEGORIES,
        localities={k: v[0] for k, v in LOCALITIES.items()},
    )


@app.route('/despre')
def about():
    """About page."""
    return render_template('despre.html', categories=CATEGORIES)


@app.route('/confidentialitate')
def privacy_policy():
    """Privacy policy page."""
    return render_template('confidentialitate.html', categories=CATEGORIES)


@app.route('/termeni')
def terms_conditions():
    """Terms and conditions page."""
    return render_template('termeni.html', categories=CATEGORIES)


# Data se schimbă manual, la fiecare modificare a textului din politica_editoriala.html.
EDITORIAL_POLICY_UPDATED = '26 noiembrie 2026'


@app.route('/politica-editoriala')
def editorial_policy():
    """Politica editorială publică (CLAUDE.md, regula 6): cum lucrează redacția și cum folosește AI."""
    return render_template('politica_editoriala.html', categories=CATEGORIES,
                           updated_label=EDITORIAL_POLICY_UPDATED)


def _sources_overview(days=30):
    """Sursele active din config/sources.yaml și câte articole am publicat de la fiecare în `days` zile."""
    import yaml
    try:
        cfg = yaml.safe_load((BASE_DIR / 'config' / 'sources.yaml').read_text(encoding='utf-8')) or {}
    except (OSError, yaml.YAMLError):
        cfg = {}
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    counts, dups = {}, {}
    for a in load_articles(all_types=True):
        if (a.get('date') or '') < cutoff or a.get('is_editorial') or a.get('contributor_id'):
            continue
        name = a.get('source') or ''
        if a.get('duplicate_of'):
            dups[name] = dups.get(name, 0) + 1
        else:
            counts[name] = counts.get(name, 0) + 1
    rows = []
    for s in cfg.get('sources') or []:
        if not s.get('enabled', True):
            continue
        rows.append({'name': s.get('name') or s.get('id'), 'url': s.get('url'),
                     'local': (s.get('category') or '') == 'local',
                     'description': (s.get('description') or '').split(' - ', 1)[-1],
                     'count': counts.get(s.get('name'), 0)})
    rows.sort(key=lambda r: (not r['local'], -r['count'], r['name'].lower()))
    return rows, sum(dups.values())


@app.route('/surse')
def sources_page():
    """Pagina publică cu sursele din care preluăm și cum le citez."""
    rows, merged = _sources_overview()
    return render_template('surse.html', categories=CATEGORIES, sources=rows, merged=merged,
                           updated_label=EDITORIAL_POLICY_UPDATED)


@app.route('/contact', methods=['GET', 'POST'])
def contact():
    """Contact page - GET shows form, POST handles submission."""
    if request.method == 'POST':
        try:
            nume = request.form.get('nume', '').strip()
            email = request.form.get('email', '').strip()
            subiect = request.form.get('subiect', '').strip()
            mesaj = request.form.get('mesaj', '').strip()
            gdpr = request.form.get('gdpr')

            if not all([nume, email, subiect, mesaj, gdpr]):
                return render_template('contact.html', categories=CATEGORIES,
                                     error='Vă rugăm să completați toate câmpurile marcate cu *')

            if '@' not in email or '.' not in email:
                return render_template('contact.html', categories=CATEGORIES,
                                     error='Adresa de email nu este validă')

            # Salvare locală (backup + GDPR retention)
            CONTACT_DIR.mkdir(parents=True, exist_ok=True)
            msg_id = str(uuid.uuid4())[:8]
            msg_data = {
                'id': msg_id,
                'nume': nume,
                'email': email,
                'subiect': subiect,
                'mesaj': mesaj,
                'gdpr_consent': True,
                'date': datetime.now().isoformat(),
                'ip': request.remote_addr,
            }
            msg_file = CONTACT_DIR / f"{msg_id}.json"
            with open(msg_file, 'w', encoding='utf-8') as f:
                json.dump(msg_data, f, ensure_ascii=False, indent=2)

            # Cleanup mesaje > 30 zile (GDPR retention)
            _cleanup_old_contact_messages()

            # Trimitere email prin Gmail SMTP
            if SMTP_EMAIL and SMTP_PASSWORD:
                try:
                    import smtplib
                    from email.mime.text import MIMEText

                    subject_map = {
                        'intrebare': 'Întrebare Generală',
                        'bug': 'Raportare Bug',
                        'sugestie': 'Sugestie',
                        'copyright': 'Copyright',
                        'publicitate': 'Parteneriat',
                        'alt': 'Altceva',
                    }
                    subj_label = subject_map.get(subiect, subiect)

                    body = f"Mesaj nou de contact KronPapir.ro\n{'='*40}\n\n"
                    body += f"Nume: {nume}\nEmail: {email}\nSubiect: {subj_label}\n\n"
                    body += f"Mesaj:\n{mesaj}\n\n{'='*40}\n"
                    body += f"Data: {msg_data['date']}\nIP: {msg_data['ip']}\nID: {msg_id}"

                    msg = MIMEText(body, 'plain', 'utf-8')
                    msg['Subject'] = f"[KronPapir Contact] {subj_label} — {nume}"
                    msg['From'] = SMTP_EMAIL
                    msg['To'] = 'redactia@kronpapir.ro'
                    msg['Reply-To'] = email

                    with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=10) as server:
                        server.login(SMTP_EMAIL, SMTP_PASSWORD)
                        server.send_message(msg)
                except Exception as e:
                    print(f"Email sending failed (message saved locally): {e}")

            return render_template('contact.html', categories=CATEGORIES,
                                 success='Mulțumim! Mesajul tău a fost trimis. Îți vom răspunde în maxim 48 de ore.')

        except Exception as e:
            print(f"Error handling contact form: {e}")
            return render_template('contact.html', categories=CATEGORIES,
                                 error='A apărut o eroare. Vă rugăm să încercați din nou.')

    return render_template('contact.html', categories=CATEGORIES)


def _cleanup_old_contact_messages():
    """Șterge mesajele de contact mai vechi de 30 zile (GDPR retention)."""
    if not CONTACT_DIR.exists():
        return
    cutoff = datetime.now().timestamp() - 30 * 86400
    for f in CONTACT_DIR.glob('*.json'):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except Exception:
            pass


# Widget-ul de curs: datele vin prin server, cu cache per worker. Vremea și aerul: web/vreme.py.
BNR_RATES_URL = 'https://curs.bnr.ro/nbrfxrates.xml'
WIDGET_TIMEOUT = 5
WIDGET_RETRY_SECONDS = 60
_widget_cache = {}
_widget_lock = threading.Lock()


def parse_bnr_rates(raw):
    """Extract the RON rates for EUR, USD and GBP from the BNR XML feed."""
    cube = ET.fromstring(raw).find('.//{*}Cube')  # {*}: BNR și-a schimbat deja namespace-ul
    rates = {r.get('currency'): float(r.text) / int(r.get('multiplier', 1))
             for r in cube.findall('{*}Rate')
             if r.get('currency') in ('EUR', 'USD', 'GBP')}
    if len(rates) != 3:
        raise ValueError('curs BNR incomplet')
    return {'date': cube.get('date'), 'rates': rates}


def cached_widget(key, url, parse, ttl, max_stale):
    """Return fresh or cached widget data, or None when nothing usable is left.

    A failed refresh keeps the last good value for up to max_stale seconds and
    waits WIDGET_RETRY_SECONDS before trying again, so a slow upstream can't
    hold up every page view.
    """
    now = time.time()
    with _widget_lock:
        entry = _widget_cache.get(key)
        if entry and now < entry['retry_at']:
            return entry['data'] if now - entry['fetched_at'] <= max_stale else None
        # Doar primul request reîmprospătează; restul folosesc valoarea veche
        if entry:
            entry['retry_at'] = now + WIDGET_RETRY_SECONDS
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'KronPapir/1.0'})
        with urllib.request.urlopen(req, timeout=WIDGET_TIMEOUT) as resp:
            data = parse(resp.read())
    except Exception as e:
        print(f"Widget {key} refresh failed: {e}")
        with _widget_lock:
            if entry:
                return entry['data'] if now - entry['fetched_at'] <= max_stale else None
            _widget_cache[key] = {'data': None, 'fetched_at': 0, 'retry_at': now + WIDGET_RETRY_SECONDS}
        return None
    with _widget_lock:
        _widget_cache[key] = {'data': data, 'fetched_at': now, 'retry_at': now + ttl}
    return data


def widget_response(data, max_age):
    if data is None:
        return jsonify({'error': 'indisponibil'}), 503
    response = jsonify(data)
    response.headers['Cache-Control'] = f'public, max-age={max_age}'
    return response


@app.route('/api/curs')
def api_curs():
    """Cursul BNR (RON pentru 1 EUR/USD/GBP)."""
    return widget_response(cached_widget('curs', BNR_RATES_URL, parse_bnr_rates, 3600, 4 * 86400), 600)


@app.route('/api/articles')
def api_articles():
    """JSON API for articles."""
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('limit', 20, type=int)
    category = request.args.get('category', None)
    is_national = request.args.get('type', 'local') == 'national'

    all_articles = load_articles(category=category, is_national=is_national)
    total = len(all_articles)
    start = (page - 1) * per_page
    end = start + per_page
    articles = all_articles[start:end]

    total_pages = (total + per_page - 1) // per_page

    return jsonify({
        'articles': articles,
        'pagination': {
            'page': page,
            'per_page': per_page,
            'total': total,
            'total_pages': total_pages
        }
    })


# Admin Panel Routes

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    """Admin login page."""
    if request.method == 'POST':
        password = request.form.get('password', '')
        if password == ADMIN_PASSWORD:
            session['admin_logged_in'] = True
            return redirect(url_for('admin_dashboard'))
        else:
            return render_template('admin_login.html', error='Parolă incorectă', categories=CATEGORIES)

    return render_template('admin_login.html', categories=CATEGORIES)


@app.route('/admin', methods=['GET'])
@admin_required
def admin_dashboard():
    """Admin dashboard showing article statistics."""
    all_articles = load_articles()
    today = datetime.now().strftime('%Y-%m-%d')
    today_articles = [a for a in all_articles if a.get('date', '').startswith(today)]

    recent_articles = all_articles[:10]

    # Raw article stats
    raw_articles = load_raw_articles()
    raw_total = len(raw_articles)
    raw_unprocessed = sum(1 for a in raw_articles if not a.get('is_processed'))

    # Load analytics data
    analytics_today = {}
    analytics_yesterday = {}
    analytics_week = []

    try:
        today_dt = datetime.now(_BUCHAREST)
        today = _analytics_day(today_dt)
        # Today, yesterday, last 7 days (fișierele stricate se recuperează, nu opresc panoul)
        analytics_today = _read_analytics(ANALYTICS_DIR / f'{today}.json', today)
        yesterday = (today_dt - timedelta(days=1)).strftime('%Y-%m-%d')
        analytics_yesterday = _read_analytics(ANALYTICS_DIR / f'{yesterday}.json', yesterday)
        for i in range(6, -1, -1):
            day = (today_dt - timedelta(days=i)).strftime('%Y-%m-%d')
            day_data = _read_analytics(ANALYTICS_DIR / f'{day}.json', day)
            # None pentru zilele de dinainte de confirmarea prin JavaScript
            analytics_week.append({'date': day, 'views': day_data.get('total_views', 0),
                                   'visitors': day_data.get('human_visitors')})
    except Exception as e:
        print(f"Error loading analytics: {e}")

    # Compute top referrers, pages, UTM data
    views_today = analytics_today.get('total_views', 0)
    views_yesterday = analytics_yesterday.get('total_views', 0)
    # Vizitatori unici = confirmați de browser (JavaScript); cifra brută include roboții nedeclarați
    visitors_today = analytics_today.get('human_visitors')
    visitors_yesterday = analytics_yesterday.get('human_visitors')
    raw_visitors_today = analytics_today.get('unique_visitors')
    raw_visitors_yesterday = analytics_yesterday.get('unique_visitors')
    bots_today = analytics_today.get('bot_views', 0)
    week_views = sum(d['views'] for d in analytics_week)
    week_visitors = sum(d['visitors'] or 0 for d in analytics_week)
    week_visitors_complete = all(d['visitors'] is not None for d in analytics_week)

    top_referrers = sorted(
        analytics_today.get('referrers', {}).items(),
        key=lambda x: x[1], reverse=True
    )[:5]

    top_pages = sorted(
        analytics_today.get('pages', {}).items(),
        key=lambda x: x[1], reverse=True
    )[:5]

    utm_sources = sorted(
        analytics_today.get('utm_sources', {}).items(),
        key=lambda x: x[1], reverse=True
    )

    utm_campaigns_raw = analytics_today.get('utm_campaigns', {})
    utm_campaigns = sorted(
        [{'name': k, 'source': v.get('source', ''), 'count': v.get('count', 0)}
         for k, v in utm_campaigns_raw.items()],
        key=lambda x: x['count'], reverse=True
    )

    top_referrer_name = top_referrers[0][0] if top_referrers else '-'

    return render_template(
        'admin_dashboard.html',
        total_articles=len(all_articles),
        today_articles=len(today_articles),
        recent_articles=recent_articles,
        raw_total=raw_total,
        raw_unprocessed=raw_unprocessed,
        categories=CATEGORIES,
        views_today=views_today,
        views_yesterday=views_yesterday,
        visitors_today=visitors_today,
        visitors_yesterday=visitors_yesterday,
        raw_visitors_today=raw_visitors_today,
        raw_visitors_yesterday=raw_visitors_yesterday,
        bots_today=bots_today,
        week_views=week_views,
        week_visitors=week_visitors,
        week_visitors_complete=week_visitors_complete,
        top_referrer_name=top_referrer_name,
        top_referrers=top_referrers,
        top_pages=top_pages,
        utm_sources=utm_sources,
        utm_campaigns=utm_campaigns,
        analytics_week=analytics_week,
    )


@app.route('/admin/scrie', methods=['GET', 'POST'])
@admin_required
def admin_write():
    """Article writing form and processing."""
    if request.method == 'POST':
        try:
            # Get form data
            title = request.form.get('title', '').strip()
            category = request.form.get('category', 'local').strip()
            article_type = request.form.get('type', 'local').strip()
            content = request.form.get('content', '').strip()
            image_url = request.form.get('image_url', '').strip()
            source = request.form.get('source', 'Admin').strip()

            # Validate required fields
            if not all([title, category, article_type, content]):
                return render_template(
                    'admin_write.html',
                    error='Vă rugăm să completați toate câmpurile marcate cu *',
                    categories=CATEGORIES,
                    article_categories=ARTICLE_CATEGORIES
                )

            # Create article object
            article = {
                'id': str(uuid.uuid4()),
                'title': title,
                'category': category,
                'type': article_type,
                'content': content,
                'image': image_url if image_url else None,
                'source': source,
                'date': datetime.now().isoformat(),
                'author': 'Redacția KronPapir'
            }

            # Ensure data directory exists
            DATA_DIR.mkdir(parents=True, exist_ok=True)

            # Save article as JSON
            article_file = DATA_DIR / f"{article['id']}.json"
            with open(article_file, 'w', encoding='utf-8') as f:
                json.dump(article, f, ensure_ascii=False, indent=2)

            return render_template(
                'admin_write.html',
                success='Articol salvat cu succes!',
                categories=CATEGORIES,
                article_categories=ARTICLE_CATEGORIES
            )

        except Exception as e:
            print(f"Error saving article: {e}")
            return render_template(
                'admin_write.html',
                error=f'A apărut o eroare: {str(e)}',
                categories=CATEGORIES,
                article_categories=ARTICLE_CATEGORIES
            )

    return render_template(
        'admin_write.html',
        categories=CATEGORIES,
        article_categories=ARTICLE_CATEGORIES
    )


@app.route('/admin/articole')
@admin_required
def admin_articles():
    """List all articles with search/filter and edit/delete options."""
    page = request.args.get('page', 1, type=int)
    per_page = 20

    # Get filter parameters
    q = request.args.get('q', '').strip()
    filter_category = request.args.get('category', '').strip()
    filter_type = request.args.get('type', '').strip()
    filter_source = request.args.get('source', '').strip()
    date_from = request.args.get('date_from', '').strip()
    date_to = request.args.get('date_to', '').strip()

    all_articles = load_articles(all_types=True)

    # Collect unique sources for dropdown before filtering
    all_sources = sorted(set(a.get('source', '') for a in all_articles if a.get('source')))

    # Apply filters
    if q:
        q_lower = q.lower()
        all_articles = [a for a in all_articles if
                        q_lower in a.get('title', '').lower() or
                        q_lower in a.get('content', '')[:500].lower() or
                        q_lower in a.get('excerpt', '').lower()]
    if filter_category:
        all_articles = [a for a in all_articles if a.get('category', '').lower() == filter_category.lower()]
    if filter_type:
        if filter_type == 'editorial':
            all_articles = [a for a in all_articles if a.get('is_editorial') or a.get('category') == 'editorial']
        elif filter_type == 'editorial_neverificat':
            # Editorialele vechi fără verificare: au noindex până le marchează George ca verificate
            all_articles = [a for a in all_articles
                            if pres.source_type(a) == 'editorial' and not pres.is_reviewed(a)]
        else:
            all_articles = [a for a in all_articles if a.get('type', 'local') == filter_type and not a.get('is_editorial')]
    if filter_source:
        all_articles = [a for a in all_articles if a.get('source', '') == filter_source]
    if date_from:
        all_articles = [a for a in all_articles if a.get('date', '')[:10] >= date_from]
    if date_to:
        all_articles = [a for a in all_articles if a.get('date', '')[:10] <= date_to]

    total = len(all_articles)
    start = (page - 1) * per_page
    end = start + per_page
    articles = all_articles[start:end]

    total_pages = (total + per_page - 1) // per_page

    # Build set of article IDs that have matching raw sources
    raw_article_ids = set()
    if RAW_ARTICLES_DIR.exists():
        for json_file in RAW_ARTICLES_DIR.glob('**/*.json'):
            if '_processed' in json_file.name or json_file.name == 'scraper_stats.json':
                continue
            if json_file.parent == RAW_ARTICLES_DIR:
                continue
            raw_article_ids.add(json_file.stem)

    # Check if any filter is active
    has_filters = any([q, filter_category, filter_type, filter_source, date_from, date_to])

    return render_template(
        'admin_articles.html',
        articles=articles,
        page=page,
        total_pages=total_pages,
        total=total,
        raw_article_ids=raw_article_ids,
        categories=CATEGORIES,
        article_categories=ARTICLE_CATEGORIES,
        all_sources=all_sources,
        q=q,
        filter_category=filter_category,
        filter_type=filter_type,
        filter_source=filter_source,
        date_from=date_from,
        date_to=date_to,
        has_filters=has_filters
    )


@app.route('/admin/articol/editeaza/<article_id>', methods=['GET', 'POST'])
@admin_required
def admin_edit(article_id):
    """Edit existing article."""
    # Toate tipurile: editoriale și naționale incluse (altfel 404 la editare)
    all_articles = load_articles(all_types=True)

    # Find article by ID
    article = None
    for art in all_articles:
        if art.get('id') == article_id:
            article = art
            break

    if not article:
        abort(404)

    if request.method == 'POST':
        try:
            # Get form data
            title = request.form.get('title', '').strip()
            category = request.form.get('category', 'local').strip()
            article_type = request.form.get('type', 'local').strip()
            content = request.form.get('content', '').strip()
            image_url = request.form.get('image_url', '').strip()
            source = request.form.get('source', 'Admin').strip()

            # Validate required fields
            if not all([title, category, article_type, content]):
                return render_template(
                    'admin_edit.html',
                    article=article,
                    error='Vă rugăm să completați toate câmpurile marcate cu *',
                    categories=CATEGORIES,
                    article_categories=ARTICLE_CATEGORIES
                )

            # Corectură publică (CLAUDE.md, regula 2): „Actualizare (data): …” vizibil în articol
            correction = re.sub(r'\s+', ' ', request.form.get('correction', '')).strip()[:600]
            if correction:
                article.setdefault('corrections', []).append(
                    {'date': datetime.now().isoformat(timespec='seconds'), 'text': correction})

            # Parse keywords from comma-separated hidden field
            keywords_raw = request.form.get('keywords', '').strip()
            keywords = [k.strip() for k in keywords_raw.split(',') if k.strip()] if keywords_raw else []

            # Update article object
            article.update({
                'title': title,
                'category': category,
                'type': article_type,
                'content': content,
                'image': image_url if image_url else None,
                'source': source,
                'keywords': keywords,
                'updated': datetime.now().isoformat()
            })

            # Save article as JSON, under its existing filename when it has one
            existing = find_article_file(article['id'])
            stem = existing.name.removesuffix('.gz').removesuffix('.json') if existing else article['id']
            article_file = DATA_DIR / f"{stem}.json"
            with open(article_file, 'w', encoding='utf-8') as f:
                json.dump(article, f, ensure_ascii=False, indent=2)
            (DATA_DIR / f"{stem}.json.gz").unlink(missing_ok=True)

            return render_template(
                'admin_edit.html',
                article=article,
                success='Articol actualizat cu succes!',
                categories=CATEGORIES,
                article_categories=ARTICLE_CATEGORIES
            )

        except Exception as e:
            print(f"Error updating article: {e}")
            return render_template(
                'admin_edit.html',
                article=article,
                error=f'A apărut o eroare: {str(e)}',
                categories=CATEGORIES,
                article_categories=ARTICLE_CATEGORIES
            )

    return render_template(
        'admin_edit.html',
        article=article,
        categories=CATEGORIES,
        article_categories=ARTICLE_CATEGORIES
    )


@app.route('/admin/articol/sterge/<article_id>', methods=['POST'])
@admin_required
def admin_delete(article_id):
    """Delete article."""
    try:
        deleted = False
        while (article_file := find_article_file(article_id)):
            article_file.unlink()
            deleted = True
        if deleted:
            return jsonify({'success': True, 'message': 'Articol șters cu succes'})
        else:
            return jsonify({'success': False, 'message': 'Articol nu găsit'}), 404
    except Exception as e:
        print(f"Error deleting article: {e}")
        return jsonify({'success': False, 'message': f'Eroare: {str(e)}'}), 500


@app.route('/admin/brute')
@admin_required
def admin_raw_articles():
    """List raw/scraped articles that can be processed."""
    articles = load_raw_articles()
    total = len(articles)
    unprocessed = sum(1 for a in articles if not a.get('is_processed'))
    sources = list(set(a.get('source_id', '') for a in articles))

    # Results from redirect after processing
    results = {
        'success': request.args.get('success', type=int),
        'failed': request.args.get('failed', type=int),
        'editorial': request.args.get('editorial', ''),
    }

    return render_template(
        'admin_raw_articles.html',
        articles=articles,
        total=total,
        unprocessed=unprocessed,
        sources=sources,
        results=results,
        categories=CATEGORIES
    )


@app.route('/admin/process', methods=['POST'])
@admin_required
def admin_process():
    """Process selected raw articles with AI rewriter."""
    raw_articles = load_raw_articles()
    raw_by_id = {a['id']: a for a in raw_articles}

    auto_mode = request.form.get('auto_mode', '')
    selected_ids = request.form.getlist('article_ids[]')

    if auto_mode == 'one_per_source':
        # Pick latest unprocessed article from each source
        latest_per_source = {}
        for art in raw_articles:
            if art.get('is_processed'):
                continue
            src = art.get('source_id', '')
            if src not in latest_per_source:
                latest_per_source[src] = art
        selected_ids = [a['id'] for a in latest_per_source.values()]

    if not selected_ids:
        return redirect(url_for('admin_raw_articles', success=0, failed=0))

    # Try to use AI rewriter
    api_key = os.environ.get('ANTHROPIC_API_KEY', '')
    rewriter = None

    if api_key:
        try:
            from ai.rewriter import ArticleRewriter
            from config.models import get_article_model
            rewriter = ArticleRewriter(
                api_key=api_key,
                model=get_article_model(),
            )
        except Exception as e:
            print(f"Could not initialize AI rewriter: {e}")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    success_count = 0
    failed_count = 0
    processed_articles = []

    for art_id in selected_ids:
        art = raw_by_id.get(art_id)
        if not art:
            continue

        dest = DATA_DIR / f"{art_id}.json"
        if article_exists(art_id):
            success_count += 1
            continue

        # Ensure article has usable content for AI
        art = _ensure_content(art)

        if rewriter:
            try:
                result = rewriter.rewrite_article(art)
                if result:
                    with open(dest, 'w', encoding='utf-8') as f:
                        json.dump(result, f, ensure_ascii=False, indent=2)
                    success_count += 1
                    processed_articles.append(result)
                    continue
                else:
                    failed_count += 1
            except Exception as e:
                print(f"AI processing failed for {art_id}: {e}")
                failed_count += 1

        # Fallback: copy without AI processing
        if not article_exists(art_id):
            fallback = _fallback_copy_web(art)
            with open(dest, 'w', encoding='utf-8') as f:
                json.dump(fallback, f, ensure_ascii=False, indent=2)
            success_count += 1
            processed_articles.append(fallback)

    # Generate editorial if enough national articles
    editorial_name = ''
    if rewriter:
        national_articles = [a for a in processed_articles
                             if a.get('type') == 'national'
                             or a.get('category') == 'national']
        if len(national_articles) >= 3:
            try:
                raw_national = [raw_by_id[a['id']] for a in national_articles
                                if a['id'] in raw_by_id]
                if len(raw_national) >= 3:
                    editorial = rewriter.write_editorial(raw_national, editorial_type='national')
                    if editorial:
                        ed_dest = DATA_DIR / f"{editorial['id']}.json"
                        with open(ed_dest, 'w', encoding='utf-8') as f:
                            json.dump(editorial, f, ensure_ascii=False, indent=2)
                        editorial_name = editorial.get('title', '')
            except Exception as e:
                print(f"Editorial generation failed: {e}")

    return redirect(url_for('admin_raw_articles',
                            success=success_count,
                            failed=failed_count,
                            editorial=editorial_name))


def _find_raw_for_processed(processed_article):
    """Find the matching raw article for a processed article."""
    if not RAW_ARTICLES_DIR.exists():
        return None

    source = processed_article.get('source', '')
    article_id = processed_article.get('id', '')

    for json_file in RAW_ARTICLES_DIR.glob('**/*.json'):
        if '_processed' in json_file.name or json_file.name == 'scraper_stats.json':
            continue
        if json_file.parent == RAW_ARTICLES_DIR:
            continue
        try:
            with open(json_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            items = data if isinstance(data, list) else [data]
            for art in items:
                art_id = art.get('id') or json_file.stem
                if art_id == article_id:
                    art['_raw_file'] = str(json_file)
                    return art
        except Exception:
            continue
    return None


@app.route('/admin/articol/compara/<article_id>')
@admin_required
def admin_compare(article_id):
    """Side-by-side comparison of raw vs processed article."""
    # Find processed article
    processed = None
    processed_filename = None
    article_file = find_article_file(article_id)
    if article_file:
        try:
            data = read_article_file(article_file)
            if isinstance(data, dict):
                processed = data
                processed_filename = article_file.name.removesuffix('.gz').removesuffix('.json')
        except Exception:
            pass

    if not processed:
        abort(404)

    # Find matching raw article
    raw = _find_raw_for_processed(processed)
    if raw:
        raw = _ensure_content(raw)

    return render_template(
        'admin_compare.html',
        processed=processed,
        raw=raw,
        processed_filename=processed_filename,
        categories=CATEGORIES
    )


@app.route('/admin/articol/reprocess/<processed_filename>', methods=['POST'])
@admin_required
def admin_reprocess(processed_filename):
    """Re-process a single article through AI rewriter."""
    dest = DATA_DIR / f"{processed_filename}.json"
    if not article_exists(processed_filename):
        return jsonify({'success': False, 'message': 'Articol procesat nu a fost gasit'}), 404

    try:
        processed = read_article_file(find_article_file(processed_filename))
    except Exception:
        return jsonify({'success': False, 'message': 'Eroare la citirea articolului'}), 500

    raw = _find_raw_for_processed(processed)
    if not raw:
        return jsonify({'success': False, 'message': 'Articolul brut original nu a fost gasit'}), 404

    raw = _ensure_content(raw)

    api_key = os.environ.get('ANTHROPIC_API_KEY', '')
    if not api_key:
        return jsonify({'success': False, 'message': 'ANTHROPIC_API_KEY nu e configurat'}), 500

    try:
        from ai.rewriter import ArticleRewriter
        from config.models import get_article_model
        rewriter = ArticleRewriter(
            api_key=api_key,
            model=get_article_model(),
        )
        result = rewriter.rewrite_article(raw)
        if result:
            # Keep original ID so the filename stays the same
            result['id'] = processed_filename
            with open(dest, 'w', encoding='utf-8') as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
            (DATA_DIR / f"{processed_filename}.json.gz").unlink(missing_ok=True)
            return jsonify({'success': True, 'message': 'Articol reprocesat cu succes!'})
        else:
            return jsonify({'success': False, 'message': 'AI rewriter a returnat None'}), 500
    except Exception as e:
        return jsonify({'success': False, 'message': f'Eroare: {str(e)}'}), 500


@app.route('/admin/api/images')
@admin_required
def admin_api_images():
    """Proxy to Pixabay API for stock image search."""
    query = request.args.get('q', '').strip()
    if not query or not PIXABAY_API_KEY:
        return jsonify({'hits': []})

    params = urllib.parse.urlencode({
        'key': PIXABAY_API_KEY,
        'q': query,
        'image_type': 'photo',
        'per_page': 12,
        'safesearch': 'true',
        'lang': 'ro',
    })
    url = f'https://pixabay.com/api/?{params}'

    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'KronPapir/1.0'})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        hits = [
            {
                'previewURL': h.get('previewURL', ''),
                'webformatURL': h.get('webformatURL', ''),
                'tags': h.get('tags', ''),
            }
            for h in data.get('hits', [])
        ]
        return jsonify({'hits': hits})
    except Exception as e:
        print(f"Pixabay API error: {e}")
        return jsonify({'hits': [], 'error': str(e)}), 500


ROMANIAN_STOPWORDS = {
    'si', 'in', 'la', 'de', 'cu', 'pe', 'din', 'pentru', 'care', 'este',
    'sunt', 'a', 'o', 'un', 'se', 'nu', 'sa', 'mai', 'ca', 'dar',
    'sau', 'ce', 'acest', 'aceasta', 'unei', 'unui', 'ale', 'al',
    'ai', 'dintre', 'prin', 'fost', 'fi', 'va', 'vor', 'au', 'am',
    'era', 'fiind', 'asupra', 'intre', 'dupa', 'fara', 'iar', 'cel',
    'cea', 'cei', 'cele', 'foarte', 'doar', 'deja', 'inca', 'astfel',
    'precum', 'pana', 'apoi', 'cand', 'unde', 'cum', 'cat', 'fie',
    'poate', 'putea', 'acesta', 'aceasta', 'acestia', 'acestea',
    'lui', 'lor', 'celor', 'asemenea', 'ori', 'chiar', 'atunci',
    'tot', 'toate', 'toata', 'toti', 'acum', 'despre', 'care',
}


@app.route('/admin/api/suggest-keywords', methods=['POST'])
@admin_required
def admin_api_suggest_keywords():
    """Suggest keywords for an article based on title and content."""
    data = request.get_json(silent=True) or {}
    title = data.get('title', '')
    content = data.get('content', '')

    # Try AI-powered suggestion first
    api_key = os.environ.get('ANTHROPIC_API_KEY', '')
    if api_key and title:
        try:
            import anthropic
            from config.models import get_article_model
            client = anthropic.Anthropic(api_key=api_key)
            prompt = f"Genereaza 8 cuvinte cheie SEO relevante pentru acest articol romanesc. Returneaza DOAR cuvintele cheie separate prin virgula, fara numerotare.\n\nTitlu: {title}\nContinut: {content[:500]}"
            response = client.messages.create(
                model=get_article_model(),
                max_tokens=2000,
                output_config={"effort": "low"},
                messages=[{"role": "user", "content": prompt}]
            )
            text = next((b.text for b in response.content if getattr(b, 'type', '') == 'text'), '').strip()
            keywords = [k.strip() for k in text.split(',') if k.strip()]
            if keywords:
                return jsonify({'keywords': keywords[:10]})
        except Exception as e:
            print(f"AI keyword suggestion failed: {e}")

    # Fallback: extract keywords from title
    text = f"{title} {content[:300]}".lower()
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'[^\w\s]', ' ', text)
    words = text.split()
    # Extract multi-word phrases from title
    title_clean = re.sub(r'[^\w\s]', ' ', title.lower()).strip()
    title_words = [w for w in title_clean.split() if w not in ROMANIAN_STOPWORDS and len(w) > 2]

    keywords = []
    # Add title as potential keyword if short enough
    if len(title_clean) <= 50:
        keywords.append(title_clean)
    # Add individual title words
    for w in title_words:
        if w not in keywords and len(w) > 3:
            keywords.append(w)

    return jsonify({'keywords': keywords[:8]})


@app.route('/admin/logout')
def admin_logout():
    """Logout from admin panel."""
    session.pop('admin_logged_in', None)
    return redirect(url_for('index'))


# ================================================
# Contributor Routes
# ================================================

@app.route('/colaborator/inregistrare', methods=['GET', 'POST'])
def contributor_register():
    """Contributor registration page."""
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '').strip()
        bio = request.form.get('bio', '').strip()

        if not all([name, email, password]):
            return render_template('contributor_register.html', error='Completați toate câmpurile obligatorii.', categories=CATEGORIES)

        if len(password) < 6:
            return render_template('contributor_register.html', error='Parola trebuie să aibă minim 6 caractere.', categories=CATEGORIES)

        if '@' not in email or '.' not in email:
            return render_template('contributor_register.html', error='Adresa de email nu este validă.', categories=CATEGORIES)

        if get_contributor_by_email(email):
            return render_template('contributor_register.html', error='Există deja un cont cu această adresă de email.', categories=CATEGORIES)

        contributor = {
            'id': str(uuid.uuid4()),
            'name': name,
            'email': email,
            'password_hash': generate_password_hash(password),
            'bio': bio,
            'registered_date': datetime.now().isoformat(),
            'status': 'active',
            'article_count': 0,
        }

        contributors = load_contributors()
        contributors.append(contributor)
        save_contributors(contributors)

        session['contributor_id'] = contributor['id']
        session['contributor_name'] = contributor['name']
        return redirect(url_for('contributor_dashboard'))

    return render_template('contributor_register.html', categories=CATEGORIES)


@app.route('/colaborator/login', methods=['GET', 'POST'])
def contributor_login():
    """Contributor login page."""
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '').strip()

        contributor = get_contributor_by_email(email)
        if not contributor or not check_password_hash(contributor.get('password_hash', ''), password):
            return render_template('contributor_login.html', error='Email sau parolă incorectă.', categories=CATEGORIES)

        if contributor.get('status') == 'suspended':
            return render_template('contributor_login.html', error='Contul tău a fost suspendat. Contactează redacția.', categories=CATEGORIES)

        session['contributor_id'] = contributor['id']
        session['contributor_name'] = contributor['name']
        return redirect(url_for('contributor_dashboard'))

    return render_template('contributor_login.html', categories=CATEGORIES)


@app.route('/colaborator/logout')
def contributor_logout():
    """Logout contributor."""
    session.pop('contributor_id', None)
    session.pop('contributor_name', None)
    return redirect(url_for('index'))


@app.route('/colaborator/panou')
@contributor_required
def contributor_dashboard():
    """Contributor dashboard with their articles and stats."""
    cid = session['contributor_id']
    contributor = get_contributor_by_id(cid)
    if not contributor:
        session.pop('contributor_id', None)
        return redirect(url_for('contributor_login'))

    articles = load_contributor_articles(cid)
    stats = {
        'total': len(articles),
        'draft': sum(1 for a in articles if a.get('status') == 'draft'),
        'pending': sum(1 for a in articles if a.get('status') == 'pending'),
        'approved': sum(1 for a in articles if a.get('status') == 'approved'),
        'rejected': sum(1 for a in articles if a.get('status') == 'rejected'),
    }

    return render_template('contributor_dashboard.html',
                           contributor=contributor, articles=articles,
                           stats=stats, categories=CATEGORIES)


@app.route('/colaborator/scrie', methods=['GET', 'POST'])
@contributor_required
def contributor_write():
    """Contributor article writing form."""
    cid = session['contributor_id']
    contributor = get_contributor_by_id(cid)
    if not contributor:
        return redirect(url_for('contributor_login'))

    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        cat = request.form.get('category', '').strip()
        content = request.form.get('content', '').strip()
        image_url = request.form.get('image_url', '').strip()
        action = request.form.get('action', 'draft')

        if not all([title, cat, content]):
            return render_template('contributor_write.html',
                                   error='Completați titlul, categoria și conținutul.',
                                   categories=CATEGORIES,
                                   article_categories=ARTICLE_CATEGORIES)

        status = 'pending' if action == 'submit' else 'draft'

        article = {
            'id': str(uuid.uuid4()),
            'title': title,
            'slug': generate_slug(title),
            'category': cat,
            'type': 'local',
            'content': content,
            'excerpt': _truncate_at_sentence(content, 200),
            'meta_description': _truncate_at_sentence(content, 155),
            'image': image_url or None,
            'source': 'Colaborator KronPapir',
            'date': datetime.now().isoformat(),
            'author': contributor['name'],
            'contributor_id': cid,
            'contributor_name': contributor['name'],
            'status': status,
            'admin_notes': '',
            'submitted_date': datetime.now().isoformat() if status == 'pending' else '',
            'approved_date': '',
        }

        save_contributor_article(article)

        msg = 'Articolul a fost trimis spre aprobare!' if status == 'pending' else 'Ciorna a fost salvată.'
        return render_template('contributor_write.html',
                               success=msg, categories=CATEGORIES,
                               article_categories=ARTICLE_CATEGORIES)

    return render_template('contributor_write.html',
                           categories=CATEGORIES,
                           article_categories=ARTICLE_CATEGORIES)


@app.route('/colaborator/editeaza/<article_id>', methods=['GET', 'POST'])
@contributor_required
def contributor_edit(article_id):
    """Edit own contributor article."""
    cid = session['contributor_id']
    article = get_contributor_article(cid, article_id)
    if not article:
        abort(404)

    if article.get('status') == 'approved':
        return redirect(url_for('contributor_dashboard'))

    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        cat = request.form.get('category', '').strip()
        content = request.form.get('content', '').strip()
        image_url = request.form.get('image_url', '').strip()
        action = request.form.get('action', 'draft')

        if not all([title, cat, content]):
            return render_template('contributor_edit.html', article=article,
                                   error='Completați titlul, categoria și conținutul.',
                                   categories=CATEGORIES,
                                   article_categories=ARTICLE_CATEGORIES)

        new_status = 'pending' if action == 'submit' else 'draft'

        article.update({
            'title': title,
            'slug': generate_slug(title),
            'category': cat,
            'content': content,
            'excerpt': _truncate_at_sentence(content, 200),
            'meta_description': _truncate_at_sentence(content, 155),
            'image': image_url or None,
            'status': new_status,
            'updated': datetime.now().isoformat(),
        })
        if new_status == 'pending':
            article['submitted_date'] = datetime.now().isoformat()

        save_contributor_article(article)

        msg = 'Articolul a fost retrimis spre aprobare!' if new_status == 'pending' else 'Ciorna a fost actualizată.'
        return render_template('contributor_edit.html', article=article,
                               success=msg, categories=CATEGORIES,
                               article_categories=ARTICLE_CATEGORIES)

    return render_template('contributor_edit.html', article=article,
                           categories=CATEGORIES,
                           article_categories=ARTICLE_CATEGORIES)


@app.route('/colaborator/sterge/<article_id>', methods=['POST'])
@contributor_required
def contributor_delete(article_id):
    """Delete own contributor article (only draft/rejected)."""
    cid = session['contributor_id']
    article = get_contributor_article(cid, article_id)
    if not article:
        return jsonify({'success': False, 'message': 'Articol negăsit'}), 404

    if article.get('status') not in ('draft', 'rejected'):
        return jsonify({'success': False, 'message': 'Articolul nu poate fi șters în starea curentă'}), 400

    article_file = CONTRIBUTOR_ARTICLES_DIR / cid / f"{article_id}.json"
    if article_file.exists():
        article_file.unlink()

    return jsonify({'success': True, 'message': 'Articol șters cu succes'})


@app.route('/colaborator/<contributor_id>')
def contributor_profile(contributor_id):
    """Public contributor profile page."""
    contributor = get_contributor_by_id(contributor_id)
    if not contributor or contributor.get('status') == 'suspended':
        abort(404)

    approved_articles = load_contributor_articles(contributor_id, status_filter='approved')

    return render_template('contributor_profile.html',
                           contributor=contributor,
                           articles=approved_articles,
                           categories=CATEGORIES)


# ================================================
# Admin Contributor Management
# ================================================

@app.route('/admin/colaboratori')
@admin_required
def admin_contributors():
    """List all contributors."""
    contributors = load_contributors()
    for c in contributors:
        c['_articles'] = load_contributor_articles(c['id'])
        c['_pending'] = sum(1 for a in c['_articles'] if a.get('status') == 'pending')
    return render_template('admin_contributors.html',
                           contributors=contributors, categories=CATEGORIES)


@app.route('/admin/colaboratori/articole')
@admin_required
def admin_contributor_articles():
    """Review contributor articles (filterable by status)."""
    status_filter = request.args.get('status', '').strip()
    if status_filter:
        articles = load_all_contributor_articles(status_filter=status_filter)
    else:
        articles = load_all_contributor_articles()

    return render_template('admin_contributor_articles.html',
                           articles=articles,
                           status_filter=status_filter,
                           categories=CATEGORIES)


@app.route('/admin/colaborator/aproba/<article_id>', methods=['POST'])
@admin_required
def admin_approve_contributor_article(article_id):
    """Approve a contributor article and copy to data/processed/."""
    all_arts = load_all_contributor_articles()
    article = None
    for a in all_arts:
        if a.get('id') == article_id:
            article = a
            break

    if not article:
        return jsonify({'success': False, 'message': 'Articol negăsit'}), 404

    # Update status in contributor storage
    article['status'] = 'approved'
    article['approved_date'] = datetime.now().isoformat()
    article['admin_notes'] = request.form.get('notes', '').strip()
    save_contributor_article(article)

    # Copy to data/processed/ for the live site
    published = {
        'id': article['id'],
        'title': article['title'],
        'seo_title': article['title'][:60],
        'slug': article.get('slug') or generate_slug(article['title']),
        'content': article['content'],
        'excerpt': article.get('excerpt') or _truncate_at_sentence(article['content'], 200),
        'meta_description': article.get('meta_description') or _truncate_at_sentence(article['content'], 155),
        'keywords': [],
        'category': article.get('category', 'social'),
        'type': 'local',
        'source': 'Colaborator KronPapir',
        'url': '',
        'image': article.get('image'),
        'date': article.get('date', datetime.now().isoformat()),
        'author': article.get('contributor_name', ''),
        'contributor_id': article.get('contributor_id', ''),
        'contributor_name': article.get('contributor_name', ''),
        'processed': True,
    }

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(DATA_DIR / f"{article['id']}.json", 'w', encoding='utf-8') as f:
        json.dump(published, f, ensure_ascii=False, indent=2)
    (DATA_DIR / f"{article['id']}.json.gz").unlink(missing_ok=True)

    update_contributor_article_count(article.get('contributor_id', ''))

    return jsonify({'success': True, 'message': 'Articol aprobat și publicat!'})


@app.route('/admin/colaborator/respinge/<article_id>', methods=['POST'])
@admin_required
def admin_reject_contributor_article(article_id):
    """Reject a contributor article with feedback."""
    all_arts = load_all_contributor_articles()
    article = None
    for a in all_arts:
        if a.get('id') == article_id:
            article = a
            break

    if not article:
        return jsonify({'success': False, 'message': 'Articol negăsit'}), 404

    article['status'] = 'rejected'
    article['admin_notes'] = request.form.get('notes', '').strip()
    save_contributor_article(article)

    return jsonify({'success': True, 'message': 'Articol respins.'})


@app.route('/admin/colaborator/status/<contributor_id>', methods=['POST'])
@admin_required
def admin_contributor_status(contributor_id):
    """Suspend or activate a contributor."""
    new_status = request.form.get('status', '').strip()
    if new_status not in ('active', 'suspended'):
        return jsonify({'success': False, 'message': 'Status invalid'}), 400

    contributors = load_contributors()
    found = False
    for c in contributors:
        if c.get('id') == contributor_id:
            c['status'] = new_status
            found = True
            break

    if not found:
        return jsonify({'success': False, 'message': 'Colaborator negăsit'}), 404

    save_contributors(contributors)
    return jsonify({'success': True, 'message': f'Status schimbat la {new_status}'})


_STYLE_CSS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'static', 'css', 'style.css')


@app.context_processor
def inject_season():
    """Decorul de iarnă (fulgul de pe banner): între 1 decembrie și sfârșitul lui februarie."""
    return {'winter_season': datetime.now(ZoneInfo('Europe/Bucharest')).month in (12, 1, 2)}


@app.context_processor
def inject_meteo():
    """Vremea și aerul în Brașov: caseta din bara laterală și bara de sus (web/vreme.py)."""
    return {'meteo': vreme_web.widget()}


@app.context_processor
def inject_ads():
    """AdSense și Analytics pe toate paginile, din .env (nu doar pe rutele care le trimit explicit)."""
    return {'adsense_enabled': ADSENSE_ENABLED, 'adsense_client_id': ADSENSE_CLIENT_ID,
            'adsense_slot_header': ADSENSE_SLOT_HEADER, 'adsense_slot_footer': ADSENSE_SLOT_FOOTER,
            'ga_measurement_id': GA_MEASUREMENT_ID if re.fullmatch(r'G-[A-Z0-9]{6,12}', GA_MEASUREMENT_ID) else ''}


@app.route('/ads.txt')
def ads_txt():
    """ads.txt: declară Google drept vânzător autorizat; 404 până există un ID AdSense real."""
    if not re.fullmatch(r'ca-pub-\d{16}', ADSENSE_CLIENT_ID):
        abort(404)
    pub = ADSENSE_CLIENT_ID.replace('ca-', '')
    return Response(f'google.com, {pub}, DIRECT, f08c47fec0942fa0\n', mimetype='text/plain')


@app.context_processor
def inject_static_version():
    """Cache-busting: style.css is cached 30 days by nginx, so the URL changes with the file."""
    try:
        return {'css_version': int(os.path.getmtime(_STYLE_CSS))}
    except OSError:
        return {'css_version': 0}


@app.context_processor
def inject_random_articles():
    """Inject random articles and AdSense config into all templates."""
    try:
        all_articles = load_articles()
        if len(all_articles) > 6:
            rand_articles = random.sample(all_articles, 6)
        else:
            rand_articles = all_articles
    except Exception:
        rand_articles = []

    # Contributor pending count for admin badge
    contributor_pending_count = 0
    if session.get('admin_logged_in'):
        try:
            contributor_pending_count = len(load_all_contributor_articles(status_filter='pending'))
        except Exception:
            pass

    return dict(
        random_articles=rand_articles,
        adsense_enabled=ADSENSE_ENABLED,
        adsense_client_id=ADSENSE_CLIENT_ID,
        google_search_console_token=GOOGLE_SEARCH_CONSOLE_TOKEN,
        ga4_enabled=GA4_ENABLED,
        ga4_measurement_id=GA4_MEASUREMENT_ID,
        contributor_pending_count=contributor_pending_count,
        contributor_logged_in=bool(session.get('contributor_id')),
        contributor_name=session.get('contributor_name', ''),
    )


@app.template_filter('article_url')
def article_url_filter(article):
    """Template filter to get the best URL for an article."""
    if article.get('slug'):
        return f"/stiri/{article['slug']}"
    return f"/articol/{article.get('id')}"


# Prezentare: imagine sigură, titlu, semnătură, noindex, JSON-LD (editorial/presentation.py)
app.add_template_filter(pres.safe_image, 'safe_image')
app.add_template_filter(pres.display_image, 'display_image')
app.add_template_filter(pres.img_srcset, 'img_srcset')
app.add_template_filter(pres.placeholder_image, 'placeholder')
app.add_template_filter(pres.ro_datetime, 'ro_datetime')
app.add_template_global(pres.stock_photo, 'stock_photo')
app.add_template_filter(pres.og_image, 'og_image')
app.add_template_filter(pres.page_title, 'page_title')
app.add_template_filter(pres.clean_content, 'clean_content')
app.add_template_global(pres.byline, 'byline')
app.add_template_global(pres.should_noindex, 'should_noindex')
app.add_template_global(pres.build_jsonld, 'build_jsonld')
app.add_template_global(pres.absolute_url, 'absolute_url')

# Locuri de muncă Brașov (AJOFM): hub, pagini de ofertă, JobPosting (web/jobs.py)
jobs_web.register(app, CATEGORIES)
# Agenda culturală Brașov (web/agenda.py, date din python -m sources.agenda)
agenda_web.register(app, CATEGORIES)

# Afaceri în Brașov: firme (ONRC), licitații, joburi, știri economice (web/business.py)
business_web.register(app, CATEGORIES, load_articles)
# Avarii apă, curent, gaz în județul Brașov (web/avarii.py, date din python -m sources.avarii)
avarii_web.register(app, CATEGORIES)
# Autorizații de construire (web/autorizatii.py) și concursuri pentru posturi la stat (web/posturi.py)
autorizatii_web.register(app, CATEGORIES)
posturi_web.register(app, CATEGORIES)
# Piața imobiliară ANCPI, hochei Corona Brașov, rezultate BAC / Evaluare Națională
imobiliare_web.register(app)
sport_web.register(app)
educatie_web.register(app)
# Iarna în Brașov: pârtii, avertizări ANM, drumuri (web/iarna.py)
iarna_web.register(app, CATEGORIES)
# Vremea în Brașov: pagina /vremea-brasov (web/vreme.py)
vreme_web.register(app)
# Autobuze Brașov: orarele tuturor liniilor RAT (web/ratbv.py)
ratbv_web.register(app, CATEGORIES)


# ============================================================
# Ciorne (editorial/store.py): tot ce nu se publică automat
# ============================================================

def _same_origin_post():
    """Protecție simplă CSRF pentru acțiunile noi: cererea POST trebuie să vină de pe același site."""
    origin = request.headers.get('Origin') or request.headers.get('Referer') or ''
    if not origin:
        return False
    host = urllib.parse.urlparse(origin).netloc
    return host == request.host


def _reviewer_name():
    return os.getenv('EDITOR_NAME', 'George')


@app.route('/admin/ciorne')
@admin_required
def admin_drafts():
    status = request.args.get('status', 'draft')
    if status not in ('draft', 'rejected'):
        status = 'draft'
    return render_template(
        'admin_drafts.html',
        drafts=editorial_store.list_drafts(status),
        status=status,
        categories=CATEGORIES,
    )


@app.route('/admin/ciorne/<article_id>')
@admin_required
def admin_draft_preview(article_id):
    try:
        draft = editorial_store.get_draft(article_id)
    except ValueError:
        abort(404)
    if not draft:
        abort(404)
    draft.setdefault('slug', generate_slug(draft.get('title', '')))
    return render_template(
        'article.html',
        article=draft,
        related=[],
        contributor_info=None,
        categories=CATEGORIES,
        adsense_enabled=False,
        adsense_client_id=ADSENSE_CLIENT_ID,
        draft_preview=True,
    )


@app.route('/admin/ciorne/<article_id>/publica', methods=['POST'])
@admin_required
def admin_draft_publish(article_id):
    if not _same_origin_post():
        abort(403)
    try:
        article = editorial_store.publish_draft(article_id, reviewed_by=_reviewer_name())
    except (FileNotFoundError, ValueError):
        abort(404)
    return redirect(url_for('admin_drafts', publicat=article.get('slug') or article['id']))


@app.route('/admin/ciorne/<article_id>/respinge', methods=['POST'])
@admin_required
def admin_draft_reject(article_id):
    if not _same_origin_post():
        abort(403)
    try:
        editorial_store.reject_draft(article_id, reason=request.form.get('motiv', '').strip())
    except (FileNotFoundError, ValueError):
        abort(404)
    return redirect(url_for('admin_drafts'))


@app.route('/admin/explicatii-hcl')
@admin_required
def admin_hcl_explanations():
    """Explicațiile HCL: ciornele (scor sub 8 sau erori) se publică sau se ascund de aici."""
    exps = business_web.load_explanations()
    store = business_web.load_brasovcity().get('items') or {}
    rows = sorted(exps.values(), key=lambda e: ({'draft': 0, 'published': 1}.get(e.get('status'), 2), e.get('created_at') or ''))
    for r in rows:
        r['_title'] = business_web.clean_doc_title((store.get(r['id']) or {}).get('title') or r['id'])
    return render_template('admin_hcl.html', rows=rows, categories=CATEGORIES)


@app.route('/admin/explicatii-hcl/<doc_id>/<action>', methods=['POST'])
@admin_required
def admin_hcl_explanation_action(doc_id, action):
    if not _same_origin_post() or action not in ('publica', 'ascunde') or not re.fullmatch(r'hcl-[\w-]+', doc_id):
        abort(403)
    path = business_web.explanations_dir() / f'{doc_id}.json'
    try:
        rec = json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        abort(404)
    if action == 'publica':
        rec.update(status='published', reviewed_by=_reviewer_name(), reviewed_at=datetime.now().isoformat(timespec='seconds'))
    else:
        rec['status'] = 'hidden'
    editorial_store._write_json_atomic(path, rec)
    return redirect(url_for('admin_hcl_explanations'))


@app.route('/admin/articol/verifica/<article_id>', methods=['POST'])
@admin_required
def admin_mark_reviewed(article_id):
    """George a verificat un articol deja publicat: eticheta devine „cu verificare umană”."""
    if not _same_origin_post():
        abort(403)
    path = find_article_file(article_id)
    if not path:
        abort(404)
    article = editorial_store.mark_reviewed(read_article_file(path), reviewed_by=_reviewer_name())
    stem = path.name.removesuffix('.gz').removesuffix('.json')
    editorial_store._write_json_atomic(DATA_DIR / f"{stem}.json", article)
    (DATA_DIR / f"{stem}.json.gz").unlink(missing_ok=True)
    return redirect(request.referrer or url_for('admin_articles'))


# SEO Routes

@app.route('/google633262e78845128b.html')
def google_verification():
    return 'google-site-verification: google633262e78845128b.html'


AI_CRAWLERS = [
    # OpenAI, Anthropic, Perplexity, Google, Apple, Microsoft, Meta, Amazon, Mistral, DuckDuckGo, Common Crawl
    'GPTBot', 'OAI-SearchBot', 'ChatGPT-User', 'ClaudeBot', 'Claude-SearchBot', 'Claude-User', 'anthropic-ai',
    'PerplexityBot', 'Perplexity-User', 'Google-Extended', 'Applebot', 'Applebot-Extended', 'Bingbot',
    'meta-externalagent', 'Amazonbot', 'MistralAI-User', 'DuckAssistBot', 'CCBot',
]
ROBOTS_DISALLOW = ['/admin', '/colaborator/panou', '/colaborator/scrie', '/colaborator/editeaza/',
                   '/colaborator/login', '/colaborator/inregistrare', '/api/']


@app.route('/robots.txt')
def robots_txt():
    """robots.txt: totul e deschis, inclusiv crawlerilor AI, mai puțin administrarea și API-ul intern."""
    rules = ['Allow: /'] + [f'Disallow: {p}' for p in ROBOTS_DISALLOW]
    lines = ['User-agent: *'] + rules + ['',
             '# Crawlerii AI sunt bine-veniți. Rezumatul site-ului: https://kronpapir.ro/llms.txt',
             '# Fiecare articol are și versiune Markdown: adresa articolului + .md']
    lines += [f'User-agent: {bot}' for bot in AI_CRAWLERS] + rules + ['']
    lines += ['User-agent: Googlebot'] + rules + ['', 'Sitemap: https://kronpapir.ro/sitemap.xml',
                                                   'Sitemap: https://kronpapir.ro/news-sitemap.xml', '']
    return Response('\n'.join(lines), mimetype='text/plain')


@app.route('/llms.txt')
def llms_txt():
    """Descrierea site-ului pentru modele de limbaj (https://llmstxt.org)."""
    return markdown_response(markdown_export.llms_txt(load_articles(limit=200)))


# ---------- Sitemap-uri: un index și câte un fișier pe secțiune ----------
# Google citește /sitemap.xml (index) și apoi fiecare sitemap din el. Împărțirea pe
# categorii arată în Search Console câte pagini din fiecare secțiune sunt indexate.

SITEMAP_BASE = 'https://kronpapir.ro'
# Grupuri de știri cu sitemap propriu: categoriile site-ului + editoriale + național.
SITEMAP_NEWS_GROUPS = list(CATEGORIES.keys()) + ['editoriale', 'national', 'altele']
_SITEMAP_ALIASES = {'culture': 'cultura', 'nacional': 'national', 'editorial': 'editoriale'}


def _sitemap_group(article):
    """În ce sitemap de știri intră articolul (categoriile rare merg în «altele»)."""
    if article.get('is_editorial'):
        return 'editoriale'
    cat = (article.get('category') or '').strip().lower()
    cat = _SITEMAP_ALIASES.get(cat, cat)
    if cat in SITEMAP_NEWS_GROUPS:
        return cat
    if article.get('type') == 'national':
        return 'national'
    return 'altele'


def _sitemap_lastmod(article):
    """Data ultimei modificări (YYYY-MM-DD): actualizare > verificare > publicare."""
    value = article.get('updated') or article.get('reviewed_at') or article.get('date') or ''
    return str(value)[:10] or datetime.now().strftime('%Y-%m-%d')


def _sitemap_page_entries():
    today = datetime.now().strftime('%Y-%m-%d')
    paths = ['/', '/local', '/national', '/editoriale', '/afaceri-brasov', '/afaceri-brasov/licitatii', '/afaceri-brasov/primaria-brasov', '/afaceri-brasov/imobiliare', '/sport-brasov', '/despre', '/politica-editoriala',
             '/surse', '/confidentialitate', '/termeni', '/contact']
    paths += [f'/categorie/{c}' for c in CATEGORIES]
    paths.append('/utile')
    from utils.localities import LOCALITIES
    paths += [f'/localitate/{slug}' for slug in LOCALITIES]
    entries = [{'loc': SITEMAP_BASE + p, 'lastmod': today} for p in paths]
    try:
        entries += business_web.locality_sitemap_entries()
    except Exception:
        pass
    try:
        entries += [{'loc': e['loc'], 'lastmod': e['lastmod']} for e in avarii_web.sitemap_entries()]
    except Exception:
        pass
    try:
        entries += [{'loc': e['loc'], 'lastmod': e['lastmod']} for e in autorizatii_web.sitemap_entries()]
    except Exception as e:
        app.logger.warning('Sitemap: autorizațiile nu s-au putut adăuga: %s', e)
    try:
        entries += [{'loc': e['loc'], 'lastmod': e['lastmod']} for e in educatie_web.sitemap_entries()]
    except Exception as e:
        app.logger.warning('Sitemap: educația nu s-a putut adăuga: %s', e)
    try:
        entries += [{'loc': e['loc'], 'lastmod': e['lastmod']} for e in agenda_web.sitemap_entries()]
    except Exception:
        pass
    try:
        entries += [{'loc': e['loc'], 'lastmod': e['lastmod']} for e in iarna_web.sitemap_entries()]
    except Exception:
        pass
    try:
        entries += [{'loc': e['loc'], 'lastmod': e['lastmod']} for e in vreme_web.sitemap_entries()]
    except Exception:
        pass
    try:
        entries += [{'loc': e['loc'], 'lastmod': e['lastmod']} for e in ratbv_web.sitemap_entries()]
    except Exception:
        pass
    try:
        for contributor in load_contributors():
            if contributor.get('status') == 'active' and contributor.get('article_count', 0) > 0:
                entries.append({'loc': f"{SITEMAP_BASE}/colaborator/{contributor['id']}", 'lastmod': today})
    except Exception:
        pass
    return entries


def _sitemap_job_entries():
    try:
        entries = [{'loc': e['loc'], 'lastmod': e['lastmod']} for e in jobs_web.sitemap_entries()]
    except Exception as e:
        app.logger.warning('Sitemap: joburile nu s-au putut adăuga: %s', e)
        entries = []
    try:
        entries += [{'loc': e['loc'], 'lastmod': e['lastmod']} for e in posturi_web.sitemap_entries()]
    except Exception as e:
        app.logger.warning('Sitemap: posturile la stat nu s-au putut adăuga: %s', e)
    return entries


def _sitemap_news_entries():
    """{grup: [intrări]} pentru articolele indexabile (fără cele cu noindex)."""
    try:
        all_articles = load_articles(all_types=True)
    except Exception:
        all_articles = []
    groups = {g: [] for g in SITEMAP_NEWS_GROUPS}
    seen = set()
    for article in all_articles:
        if pres.should_noindex(article):
            continue
        slug = article.get('slug') or generate_slug(article.get('title', ''))
        loc = f'{SITEMAP_BASE}/stiri/{slug}'
        if loc in seen:
            continue
        seen.add(loc)
        groups[_sitemap_group(article)].append({'loc': loc, 'lastmod': _sitemap_lastmod(article)})
    return groups


def _urlset(entries):
    xml = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for e in entries:
        xml.append(f'  <url><loc>{html_escape(e["loc"])}</loc><lastmod>{e["lastmod"]}</lastmod></url>')
    xml.append('</urlset>')
    return Response('\n'.join(xml) + '\n', mimetype='application/xml')


@app.route('/sitemap.xml')
def sitemap_xml():
    """Indexul de sitemap-uri: pagini, locuri de muncă, știri pe categorii, Google News."""
    today = datetime.now().strftime('%Y-%m-%d')
    parts = [('sitemap-pagini.xml', today)]
    jobs = _sitemap_job_entries()
    if jobs:
        parts.append(('sitemap-locuri-de-munca.xml', max(e['lastmod'] for e in jobs)))
    for group, entries in _sitemap_news_entries().items():
        if entries:
            parts.append((f'sitemap-stiri-{group}.xml', max(e['lastmod'] for e in entries)))
    parts.append(('news-sitemap.xml', today))

    xml = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for name, lastmod in parts:
        xml.append(f'  <sitemap><loc>{SITEMAP_BASE}/{name}</loc><lastmod>{lastmod}</lastmod></sitemap>')
    xml.append('</sitemapindex>')
    return Response('\n'.join(xml) + '\n', mimetype='application/xml')


@app.route('/sitemap-pagini.xml')
def sitemap_pages_xml():
    return _urlset(_sitemap_page_entries())


@app.route('/sitemap-locuri-de-munca.xml')
def sitemap_jobs_xml():
    return _urlset(_sitemap_job_entries())


@app.route('/sitemap-stiri-<group>.xml')
def sitemap_news_group_xml(group):
    if group not in SITEMAP_NEWS_GROUPS:
        abort(404)
    return _urlset(_sitemap_news_entries()[group])


@app.route('/news-sitemap.xml')
def news_sitemap_xml():
    """Google News Sitemap — doar articole din ultimele 48h."""
    try:
        all_articles = load_articles(all_types=True)
    except Exception:
        all_articles = []

    cutoff = datetime.now() - timedelta(hours=48)

    xml = '<?xml version="1.0" encoding="UTF-8"?>\n'
    xml += '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"\n'
    xml += '        xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">\n'

    for article in all_articles:
        article_date_str = article.get('date', '')
        try:
            if 'T' in article_date_str:
                article_date = datetime.fromisoformat(article_date_str.replace('Z', '+00:00').split('+')[0])
            else:
                article_date = datetime.strptime(article_date_str, '%Y-%m-%d')
        except (ValueError, TypeError):
            continue

        if article_date < cutoff or pres.should_noindex(article):
            continue

        slug = article.get('slug') or generate_slug(article.get('title', ''))
        title = html_escape(article.get('title', ''))
        # Ora locală a Brașovului, cu offset-ul corect vară/iarnă (+03:00 / +02:00)
        pub_date = article_date.replace(tzinfo=_BUCHAREST).isoformat(timespec='seconds')

        xml += '  <url>\n'
        xml += f'    <loc>https://kronpapir.ro/stiri/{slug}</loc>\n'
        xml += '    <news:news>\n'
        xml += '      <news:publication>\n'
        xml += '        <news:name>KronPapir</news:name>\n'
        xml += '        <news:language>ro</news:language>\n'
        xml += '      </news:publication>\n'
        xml += f'      <news:publication_date>{pub_date}</news:publication_date>\n'
        xml += f'      <news:title>{title}</news:title>\n'
        xml += '    </news:news>\n'
        xml += '  </url>\n'

    xml += '</urlset>'
    return Response(xml, mimetype='application/xml')


@app.route('/feed')
def rss_feed():
    """RSS 2.0 feed — ultimele 20 articole."""
    try:
        articles = load_articles(limit=20, all_types=True)
    except Exception:
        articles = []

    rss = '<?xml version="1.0" encoding="UTF-8"?>\n'
    rss += '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n'
    rss += '<channel>\n'
    rss += '  <title>KronPapir — Știri din Brașov</title>\n'
    rss += '  <link>https://kronpapir.ro</link>\n'
    rss += '  <description>Agregator de știri locale din județul Brașov, Transilvania</description>\n'
    rss += '  <language>ro</language>\n'
    rss += '  <atom:link href="https://kronpapir.ro/feed" rel="self" type="application/rss+xml"/>\n'
    rss += f'  <lastBuildDate>{datetime.now().strftime("%a, %d %b %Y %H:%M:%S +0300")}</lastBuildDate>\n'
    rss += '  <image>\n'
    rss += '    <url>https://kronpapir.ro/static/images/og-image.png</url>\n'
    rss += '    <title>KronPapir</title>\n'
    rss += '    <link>https://kronpapir.ro</link>\n'
    rss += '  </image>\n'

    for article in articles:
        slug = article.get('slug') or generate_slug(article.get('title', ''))
        title = html_escape(article.get('title', ''))
        link = f'https://kronpapir.ro/stiri/{slug}'
        desc = html_escape(article.get('excerpt') or article.get('meta_description') or '')
        guid = article.get('id', slug)

        # Format pubDate per RFC 822
        date_str = article.get('date', '')
        try:
            if 'T' in date_str:
                dt = datetime.fromisoformat(date_str.replace('Z', '+00:00').split('+')[0])
            else:
                dt = datetime.strptime(date_str, '%Y-%m-%d')
            pub_date = dt.strftime('%a, %d %b %Y %H:%M:%S +0300')
        except (ValueError, TypeError):
            pub_date = datetime.now().strftime('%a, %d %b %Y %H:%M:%S +0300')

        rss += '  <item>\n'
        rss += f'    <title>{title}</title>\n'
        rss += f'    <link>{link}</link>\n'
        rss += f'    <description>{desc}</description>\n'
        rss += f'    <pubDate>{pub_date}</pubDate>\n'
        rss += f'    <guid isPermaLink="false">{guid}</guid>\n'
        if article.get('image'):
            rss += f'    <enclosure url="{html_escape(article["image"])}" type="image/jpeg"/>\n'
        rss += '  </item>\n'

    rss += '</channel>\n'
    rss += '</rss>'
    return Response(rss, mimetype='application/rss+xml')


@app.route('/kronpapir2026seo.txt')
def indexnow_key():
    """IndexNow key verification file."""
    return Response('kronpapir2026seo', mimetype='text/plain')


# Error handlers
@app.errorhandler(404)
def not_found(error):
    """404 error page."""
    return render_template('404.html', categories=CATEGORIES), 404


@app.errorhandler(500)
def server_error(error):
    """500 error page."""
    return render_template('500.html', categories=CATEGORIES), 500


if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)
