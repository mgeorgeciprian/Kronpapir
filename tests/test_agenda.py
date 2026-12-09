"""Agenda Brașov: parserele surselor, depozitul (dubluri, arhivă), weekendul, paginile și JSON-LD.

Run: python -m pytest tests/test_agenda.py -q
Fără rețea: HTML-ul surselor e copiat în miniatură aici; clientul HTTP e unul fals.
"""
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('FLASK_SECRET_KEY', 'fake-test-secret')
os.environ.setdefault('ADMIN_PASSWORD', 'fake-test-password')

from sources import agenda as src  # noqa: E402
from sources.http import FetchError  # noqa: E402
from web import agenda as web  # noqa: E402

TZ = ZoneInfo('Europe/Bucharest')
TODAY = date(2026, 12, 9)          # miercuri
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=TZ)


# ---------- date în română ----------

def test_parse_ro_dates_variants():
    p = src.parse_ro_dates
    assert p('28 decembrie 2026, ora 19.00') == [('2026-12-28T19:00', None, False)]
    assert p('20 decembrie 2026, orele 10.00 și 12.00') == [
        ('2026-12-20T10:00', None, False), ('2026-12-20T12:00', None, False)]
    assert len(p('14 decembrie 2026, orele 18.00 și 20.00 / 15 decembrie 2026, orele 18.00 și 20.00')) == 4
    assert p('5 decembrie 2026, orele 13.00 - 16.00') == [('2026-12-05T13:00', '2026-12-05T16:00', False)]
    assert p('1 - 8 decembrie 2026') == [('2026-12-01', '2026-12-08', False)]
    assert p('9 decembrie 2026 - 9 ianuarie 2027') == [('2026-12-09', '2027-01-09', False)]
    assert p('19 noiembrie - 6 decembrie 2026 (ora 22.00)') == [('2026-11-19', '2026-12-06', False)]
    assert p('decembrie 2026 - februarie 2027') == [('2026-12-01', '2027-02-28', True)]
    assert p('sâmbătă, 12 decembrie 2026, ora 12:00') == [('2026-12-12T12:00', None, False)]
    # ce nu putem citi sigur nu devine o dată inventată
    assert p('expoziția de bază, actualizată în noiembrie 2026') == []
    assert p('în curând') == []


def test_classify_and_cancelled_title():
    ev = src.make_event('reduta', 'Teatru de păpuși pentru copii &#8211; Capra cu 3 iezi &#8211; ANULAT',
                        '2026-12-12T09:30')
    assert ev['cancelled'] is True
    assert ev['title'] == 'Teatru de păpuși pentru copii – Capra cu 3 iezi'
    assert 'copii' in ev['categories'] and 'teatru' in ev['categories']
    assert src.make_event('reduta', 'Acorduri de sărbătoare', '2026-12-28T19:00')['categories'] == ['altele']
    assert 'concerte' in src.classify('Bucuria Crăciunului cu Cvintetul Anatoly')


# ---------- parsere ----------

SICA_CARD = '''
<div class="event__item event__item--program event__item-- "><div class="event__item__content__text">
<a href="https://teatrulsicaalexandrescu.ro/spectacol/{slug}/" target="_blank"><h5 class="h5a">{title}</h5><h4>{author}</h4></a></div>
<div class="date"><svg></svg><span class="_thin">{wd}</span><span class="_bold _uppercase">{dm}</span><span class="_thin">{hour}</span></div>
<div class="date sala"><span class="_thin sala_in">{hall}</span></div>
<div class="date buyti"><a href="https://www.mystage.ro/spectacole/{slug}-1/" target="_blank" class="">Cumpără bilete</a></div>
'''


def test_parse_sica_infers_year_from_weekday():
    page = (SICA_CARD.format(slug='crize', title='Crize', author='de Mihai Ignat', wd='Joi', dm='10 DEC',
                             hour='19:00', hall='Sala Studio')
            + SICA_CARD.format(slug='take', title='Take, Ianke și Cadîr', author='de Victor Ion Popa',
                               wd='Sâmbătă', dm='9 IAN', hour='18:00', hall='Sala Mare'))
    evs = src.parse_sica(page, TODAY)
    assert [e['start'] for e in evs] == ['2026-12-10T19:00', '2027-01-09T18:00']
    assert evs[0]['venue'] == 'Teatrul „Sică Alexandrescu”, Sala Studio'
    assert evs[0]['note'] == 'de Mihai Ignat'
    assert evs[0]['url'] == 'https://teatrulsicaalexandrescu.ro/spectacol/crize/'
    assert evs[0]['ticket_url'] == 'https://www.mystage.ro/spectacole/crize-1/'
    assert evs[0]['categories'] == ['teatru']


def test_parse_opera_reads_embedded_list_and_skips_past():
    rows = [
        {'title': 'VĂDUVA VESELĂ', 'displayInfo': 'Operetă de Franz Lehár', 'artisticInfo': 'Dirijor: X',
         'permalink': 'https://www.opera-brasov.ro/vaduva-vesela-4/', 'ticket': 'https://www.bilet.ro/e/1',
         'dateYmd': '2026-12-05', 'time': '18:30', 'location': 'Sala Operei', 'type': 'opereta', 'image': 'x.jpg'},
        {'title': 'Recital de flaut', 'displayInfo': 'de flaut', 'artisticInfo': '',
         'permalink': 'https://www.opera-brasov.ro/recital-de-flaut/', 'ticket': '/recital/#bilete',
         'dateYmd': '2026-12-10', 'time': '17:00', 'location': 'Foaierul Operei', 'type': 'recitaluri'},
    ]
    page = '<script>document.addEventListener("x", function () { const events = ' + json.dumps(rows) + ';\n});</script>'
    evs = src.parse_opera(page, TODAY)
    assert len(evs) == 1
    ev = evs[0]
    assert ev['start'] == '2026-12-10T17:00' and ev['venue'] == 'Opera Brașov, Foaierul Operei'
    assert ev['note'] is None  # „de flaut” e deja în titlu
    assert ev['ticket_url'] == 'https://www.opera-brasov.ro/recital/#bilete'
    assert ev['categories'] == ['concerte']
    assert 'image' not in ev
    with pytest.raises(FetchError):
        src.parse_opera('<html>fără listă</html>', TODAY)


REDUTA_CARD = '''<div class="event-content-box"><div class="event-item-image"><a href="{url}"><img src="x.webp"></a></div>
<div class="event-item-data"><div class="event-item-title"><h5><a href="{url}">{title}</a></h5></div>
<div class="event-date"><span> {when}</span></div><div class="event-desc"><span>{desc}</span></div>
<div class="event-btn useful-links">{ticket}</div></div></div>'''


def test_parse_reduta_showings_ranges_and_venue_lines():
    page = (REDUTA_CARD.format(url='https://www.centrulculturalreduta.ro/stand-up', title='Stand-up Comedy',
                               when='14 decembrie 2026, orele 18.00 și 20.00 / 15 decembrie 2026, ora 18.00',
                               desc='Centrul Cultural Reduta', ticket='<a href="https://iabilet.ro/x">Bilet</a>')
            + REDUTA_CARD.format(url='https://www.centrulculturalreduta.ro/expo', title='Tradiție, credință și măiestrie',
                                 when='9 decembrie 2026 - 9 ianuarie 2027',
                                 desc='Centrul Cultural Reduta<br />\nVernisaj 9 decembrie 2026, ora 14.00', ticket='')
            + REDUTA_CARD.format(url='https://www.centrulculturalreduta.ro/colinde', title='Concert de colinde',
                                 when='10 decembrie 2026, ora 17.00',
                                 desc='Parohia Ortodoxă Cetate 1 (Biserica „Adormirea Maicii Domnului”), Piața Sfatului',
                                 ticket='')
            + REDUTA_CARD.format(url='https://www.centrulculturalreduta.ro/vechi', title='Două surori mortale',
                                 when='4 decembrie 2026, ora 19.00', desc='Centrul Cultural Reduta', ticket=''))
    evs = src.parse_reduta(page, TODAY)
    standup = [e for e in evs if e['title'] == 'Stand-up Comedy']
    assert [e['start'] for e in standup] == ['2026-12-14T18:00', '2026-12-14T20:00', '2026-12-15T18:00']
    assert len({e['id'] for e in standup}) == 3 and standup[0]['ticket_url'] == 'https://iabilet.ro/x'
    expo = next(e for e in evs if e['title'].startswith('Tradiție'))
    assert (expo['start'], expo['end']) == ('2026-12-09', '2027-01-09')
    assert expo['venue'] == 'Centrul Cultural Reduta' and expo['note'] == 'Vernisaj 9 decembrie 2026, ora 14.00'
    colinde = next(e for e in evs if e['title'] == 'Concert de colinde')
    assert colinde['venue'].startswith('Parohia Ortodoxă Cetate 1')
    assert not any(e['title'] == 'Două surori mortale' for e in evs)  # trecut


def test_parse_muzeul_arta_exhibitions_and_events():
    card = ('<div class="col-sm-6 caseta"><a href="ro/activitati-muzeu/{p}.html"><h4 class="">{t}</h4></a>'
            '<p class="text-warning" style="line-height: 100%"><small><small>{w}</small></small></p></div>')
    page = (card.format(p='orizont', t='Orizont concret | Ștefan Sevastre', w='13 noiembrie - 13 decembrie 2026')
            + card.format(p='lia', t='Subjective Art History', w='martie 2024 - septembrie 2025')
            + card.format(p='baza', t='Galeria de Artă Românească', w='expoziția de bază, actualizată în noiembrie 2026')
            + card.format(p='her', t='Her Art Story 2026', w='decembrie 2026 - februarie 2027'))
    evs = src.parse_muzeul_arta(page, TODAY, exhibitions=True)
    assert [e['title'] for e in evs] == ['Orizont concret | Ștefan Sevastre', 'Her Art Story 2026']
    assert evs[0]['url'] == 'https://www.muzeulartabv.ro/ro/activitati-muzeu/orizont.html'
    assert evs[1]['dates_approx'] is True and evs[1]['date_text'] == 'decembrie 2026 - februarie 2027'
    assert all('expozitii' in e['categories'] for e in evs)


def test_parse_tribe_unescapes_ticket_and_venue():
    data = {'events': [
        {'title': 'Scufița Roșie', 'start_date': '2026-12-12 10:30:00', 'end_date': '2026-12-12 10:30:00',
         'all_day': False, 'url': 'https://teatrularlechino.ro/event/scufita-rosie-5/',
         'website': 'https://eventbook.ro/theater/bilete?hall=teatrul-arlechino&amp;lang=ro', 'venue': [],
         'categories': []},
        {'title': 'Păcală în satul lui', 'start_date': '2026-12-13 10:30:00', 'end_date': '2026-12-13 11:15:00',
         'all_day': False, 'url': 'https://teatrularlechino.ro/event/pacala/', 'website': '',
         'venue': {'venue': 'Teatrul Arlechino'}, 'categories': [{'name': 'Spectacole copii'}]},
    ]}
    a, b = src.parse_tribe('arlechino', data)
    assert a['start'] == '2026-12-12T10:30' and a['end'] is None
    assert a['ticket_url'] == 'https://eventbook.ro/theater/bilete?hall=teatrul-arlechino&lang=ro'
    assert a['venue'] == 'Teatrul „Arlechino”' == b['venue']
    assert b['end'] == '2026-12-13T11:15' and b['ticket_url'] is None
    assert a['categories'] == ['teatru', 'copii']


PRIMARIA_ROW = ("<div class='row px-3 py-2 text-2' style='text-align:left;'><div class='col-xs-12 col-md-2'>{s}</div>"
                "<div class='col-xs-12 col-md-3'>{v}</div><div class='col-xs-12 col-md-5'>{t}</div>"
                "<div class='col-xs-12 col-md-2'>{e}</div></div>")


def test_parse_primaria_dedupes_days_and_fixes_known_places():
    fair = PRIMARIA_ROW.format(s='27.11.2026 - ', v='Piata Sfatului', t=' Targ de Craciun ', e='03.01.2027 - ')
    page = fair * 3 + PRIMARIA_ROW.format(s='13.12.2026 - 16,00', v='B-dul Eroilor', t='Caravana cu Moș Crăciun',
                                          e='13.12.2026 - 21,00') \
        + PRIMARIA_ROW.format(s='04.12.2026 - 10,00', v='Piata Sfatului', t='Un ceai cald', e='04.12.2026 - 15,00')
    evs = src.parse_primaria(page, TODAY)
    assert len(evs) == 2
    fair_ev = evs[0]
    assert (fair_ev['title'], fair_ev['venue'], fair_ev['start'], fair_ev['end']) == (
        'Targ de Craciun', 'Piața Sfatului', '2026-11-27', '2027-01-03')
    assert 'targuri-si-festivaluri' in fair_ev['categories'] and fair_ev['url'] is None
    assert evs[1]['venue'] == 'Bulevardul Eroilor' and evs[1]['end'] == '2026-12-13T21:00'


# ---------- depozit ----------

def _ev(source, title, start, **kw):
    return src.make_event(source, title, start, **kw)


def test_merge_updates_archives_missing_and_restores():
    store, archive = {}, {}
    a = _ev('opera', 'Liliacul', '2026-12-12T18:30')
    b = _ev('opera', 'Crăciun la Operă', '2026-12-18T18:30')
    assert src.merge(store, [a, b], 'opera', NOW, archive) == 2
    # a doua rulare: b lipsește o dată → rămâne; a schimbă biletul → se actualizează
    a2 = dict(a, ticket_url='https://bilet/nou')
    assert src.merge(store, [a2], 'opera', NOW + timedelta(days=1), archive) == 0
    assert store['events'][a['id']]['ticket_url'] == 'https://bilet/nou'
    assert store['events'][a['id']]['first_seen'] == '2026-12-09'
    assert b['id'] in store['events']
    src.merge(store, [a2], 'opera', NOW + timedelta(days=2), archive)
    assert b['id'] not in store['events']
    assert archive['events'][b['id']]['archive_reason'] == 'scos de pe site-ul sursei'
    # reapare pe site: revine în agendă, nu ca „nou”
    assert src.merge(store, [a2, b], 'opera', NOW + timedelta(days=2), archive) == 0
    assert b['id'] in store['events'] and b['id'] not in archive['events']
    # alte surse nu ating evenimentele Operei
    src.merge(store, [], 'sica', NOW + timedelta(days=2), archive)
    src.merge(store, [], 'sica', NOW + timedelta(days=3), archive)
    assert a['id'] in store['events']


def test_sweep_archives_finished_events():
    store = {'events': {}}
    timed = _ev('sica', 'Crize', '2026-12-10T19:00')
    expo = _ev('muzeul_arta', 'Orizont', '2026-11-13', end='2026-12-13')
    for e in (timed, expo):
        store['events'][e['id']] = e
    archive = {}
    src.sweep(store, archive, datetime(2026, 12, 10, 21, 0, tzinfo=TZ))
    assert timed['id'] in store['events']  # a început acum 2 ore, încă se joacă
    src.sweep(store, archive, datetime(2026, 12, 10, 22, 30, tzinfo=TZ))
    assert timed['id'] not in store['events'] and archive['events'][timed['id']]['archive_reason'] == 'încheiat'
    src.sweep(store, archive, datetime(2026, 12, 13, 23, 0, tzinfo=TZ))
    assert expo['id'] in store['events']  # ultima zi a expoziției
    src.sweep(store, archive, datetime(2026, 12, 14, 0, 30, tzinfo=TZ))
    assert expo['id'] not in store['events']


def test_dedupe_prefers_the_institution_over_the_city_calendar():
    city = _ev('primaria', 'Liliacul', '2026-12-12T18:30', venue='Opera')
    opera = _ev('opera', 'Liliacul', '2026-12-12T18:30', url='https://www.opera-brasov.ro/liliacul/')
    out = src.dedupe([city, opera])
    assert [e['source'] for e in out] == ['opera']


class FakeClient:
    """Răspunsuri fixe pe URL; numără cererile; o sursă poate pica."""

    def __init__(self, pages, fail=()):
        self.pages, self.fail, self.calls = pages, fail, []

    def request_bytes(self, url, accept='*/*', **kw):
        self.calls.append(url)
        if any(f in url for f in self.fail):
            raise FetchError(f'HTTP 503 pentru {url}')
        for key, body in self.pages.items():
            if key in url:
                return body.encode()
        return b'<html></html>'

    def request_json(self, url, **kw):
        self.calls.append(url)
        if any(f in url for f in self.fail):
            raise FetchError('HTTP 503')
        return {'events': []}

    def post_form(self, url, fields, **kw):
        self.calls.append(url + '#' + fields['whm'])
        return b'<html></html>'


def test_run_writes_store_and_failed_source_keeps_its_events(tmp_path):
    sica = SICA_CARD.format(slug='crize', title='Crize', author='de Mihai Ignat', wd='Joi', dm='10 DEC',
                            hour='19:00', hall='Sala Studio')
    client = FakeClient({'teatrulsicaalexandrescu.ro/program': sica})
    report = src.run(data_dir=tmp_path, now=NOW, client=client)
    assert report['sica'] == {'ok': True, 'found': 1, 'new': 1, 'at': NOW.isoformat(timespec='seconds')}
    assert report['opera']['ok'] is False  # pagina fără listă = eroare vizibilă, nu zero tăcut
    store = json.loads((tmp_path / 'agenda' / 'events.json').read_text(encoding='utf-8'))
    assert len(store['events']) == 1 and store['sources']['sica']['ok']
    assert (tmp_path / 'agenda' / 'arhiva.json').exists()
    # Sică pică de două ori la rând: evenimentul nu se arhivează (n-am aflat nimic nou)
    for _ in range(2):
        src.run(data_dir=tmp_path, now=NOW, client=FakeClient({}, fail=('teatrulsica',)))
    store = json.loads((tmp_path / 'agenda' / 'events.json').read_text(encoding='utf-8'))
    assert len(store['events']) == 1 and store['sources']['sica']['ok'] is False
    # luna următoare la primărie se cere doar când agenda trece în ea
    late = FakeClient({})
    src.run(data_dir=tmp_path, now=datetime(2026, 12, 20, 9, 0, tzinfo=TZ), client=late, only=('primaria',))
    assert any(c.endswith('#01') for c in late.calls)
    early = FakeClient({})
    src.run(data_dir=tmp_path, now=datetime(2026, 12, 2, 9, 0, tzinfo=TZ), client=early, only=('primaria',))
    assert not any('#' in c for c in early.calls)


def test_post_form_respects_robots():
    client = src.AgendaClient(sleep=lambda s: None)
    client._robots['https://evenimente.brasovcity.ro'] = type('R', (), {'can_fetch': lambda self, ua, url: False})()
    with pytest.raises(FetchError):
        client.post_form('https://evenimente.brasovcity.ro/calendar-evenimente/', {'whm': '01'})


# ---------- weekend și pagini ----------

def test_weekend_window():
    wed = datetime(2026, 12, 9, 12, 0, tzinfo=TZ)
    s, e = web.weekend_window(wed)
    assert (s.isoformat(), e.date().isoformat()) == ('2026-12-11T17:00:00+02:00', '2026-12-13')
    fri_morning = datetime(2026, 12, 11, 10, 0, tzinfo=TZ)
    assert web.weekend_window(fri_morning)[0].hour == 17
    sat = datetime(2026, 12, 12, 15, 0, tzinfo=TZ)
    assert web.weekend_window(sat) == (sat, e)
    sun_late = datetime(2026, 12, 13, 21, 0, tzinfo=TZ)
    assert web.weekend_window(sun_late)[0].date() == date(2026, 12, 18)
    assert web.weekend_label(*web.weekend_window(datetime(2027, 1, 28, 9, 0, tzinfo=TZ))) == '29–31 ianuarie'
    assert web.weekend_label(*web.weekend_window(datetime(2026, 12, 30, 9, 0, tzinfo=TZ))) == '1–3 ianuarie'


def _sample_events():
    return [
        _ev('sica', 'Matineu de vineri', '2026-12-11T11:00'),            # vineri dimineață: nu e weekend
        _ev('sica', 'Bădăranii', '2026-12-11T19:00', note='de Carlo Goldoni'),
        _ev('arlechino', 'Scufița Roșie', '2026-12-12T10:30', ticket_url='https://eventbook.ro/x'),
        _ev('arlechino', 'Scufița Roșie', '2026-12-12T12:00', ticket_url='https://eventbook.ro/x'),
        _ev('reduta', 'Capra cu 3 iezi – ANULAT', '2026-12-12T09:30'),
        _ev('opera', 'Crăciun la Operă', '2026-12-18T18:30', venue='Opera Brașov, Sala Operei',
            url='https://www.opera-brasov.ro/craciun/'),
        _ev('primaria', 'Targ de Craciun', '2026-11-27', end='2027-01-03', venue='Piața Sfatului'),
        _ev('muzeul_arta', 'Her Art Story 2026', '2026-12-01', end='2027-02-28', dates_approx=True,
            date_text='decembrie 2026 - februarie 2027'),
        _ev('opera', 'Concert de Anul Nou', '2027-01-10T18:30'),          # după orizontul de 14 zile
    ]


def test_build_agenda_weekend_first_days_after_long_events_once():
    events = sorted(_sample_events(), key=lambda e: e['start'])
    ag = web.build_agenda(events, NOW)
    wk_titles = [g['ev']['title'] for d in ag['weekend']['days'] for g in d['groups']]
    assert wk_titles == ['Bădăranii', 'Capra cu 3 iezi', 'Scufița Roșie']
    scufita = ag['weekend']['days'][1]['groups'][1]
    assert scufita['times'] == 'orele 10:30 și 12:00' and len(scufita['events']) == 2
    day_titles = [g['ev']['title'] for d in ag['days'] for g in d['groups']]
    assert day_titles == ['Matineu de vineri', 'Crăciun la Operă']
    assert [g['ev']['title'] for g in ag['ongoing']] == ['Targ de Craciun', 'Her Art Story 2026']
    assert ag['ongoing'][1]['when'] == 'decembrie 2026 - februarie 2027'
    assert ag['days'][0]['label'] == 'Vineri, 11 decembrie'


def test_event_jsonld_only_known_fields():
    ev = _ev('opera', 'Liliacul', '2026-12-12T18:30', venue='Opera Brașov, Sala Operei',
             url='https://www.opera-brasov.ro/liliacul-4/', ticket_url='https://www.bilet.ro/x')
    ld = web.event_jsonld(ev)
    assert ld['@type'] == 'Event' and ld['startDate'] == '2026-12-12T18:30:00+02:00'
    assert ld['location']['name'] == 'Opera Brașov, Sala Operei'
    assert ld['organizer'] == {'@type': 'Organization', 'name': 'Opera Brașov', 'url': 'https://www.opera-brasov.ro/'}
    assert ld['offers'] == {'@type': 'Offer', 'url': 'https://www.bilet.ro/x'}
    for missing in ('image', 'description', 'endDate', 'performer', 'eventStatus'):
        assert missing not in ld
    expo = _ev('primaria', 'Targ de Craciun', '2026-11-27', end='2027-01-03', venue='Piața Sfatului')
    ld = web.event_jsonld(expo)
    assert ld['startDate'] == '2026-11-27' and ld['endDate'] == '2027-01-03'
    assert ld['url'] == src.SOURCES['primaria']['list'] and 'offers' not in ld
    assert web.event_jsonld(_ev('reduta', 'X – ANULAT', '2026-12-12T09:30'))['eventStatus'] == \
        'https://schema.org/EventCancelled'
    assert web.event_jsonld(_ev('muzeul_arta', 'Her', '2026-12-01', end='2027-02-28', dates_approx=True)) is None


def test_weekend_summary_for_facebook_is_data_only():
    store = {'events': {e['id']: e for e in _sample_events()}}
    s = web.weekend_summary(now=NOW, store=store)
    assert s['label'] == '11–13 decembrie' and s['url'] == 'https://kronpapir.ro/agenda-brasov'
    assert [e['title'] for e in s['events']] == ['Bădăranii', 'Scufița Roșie']  # fără cel anulat
    assert s['events'][1]['when'] == 'sâmbătă, orele 10:30 și 12:00'
    assert s['text'].startswith('Ce faci în weekend în Brașov (11–13 decembrie)')
    assert 'Targ de Craciun' in s['text']
    assert web.weekend_summary(now=NOW, store={'events': {}})['text'] is None


# ---------- Flask ----------

@pytest.fixture
def client(tmp_path):
    from flask import Flask
    from web import app as webapp
    root = Path(__file__).resolve().parent.parent
    app = Flask('agenda_test', template_folder=str(root / 'templates'), static_folder=str(root / 'static'))
    app.jinja_env.filters.update(webapp.app.jinja_env.filters)
    app.jinja_env.globals.update(webapp.app.jinja_env.globals)
    web.register(app, {})
    now = datetime.now(TZ).replace(second=0, microsecond=0)
    day = (now + timedelta(days=1)).date()
    events = [_ev('reduta', f'Concert de colinde {i}', f'{day.isoformat()}T{10 + i:02d}:00',
                  url=f'https://www.centrulculturalreduta.ro/c{i}', ticket_url='https://iabilet.ro/c')
              for i in range(5)]
    events += [_ev('sica', 'Crize', f'{day.isoformat()}T19:00', venue='Teatrul „Sică Alexandrescu”, Sala Studio', categories=['teatru'],
                   url='https://teatrulsicaalexandrescu.ro/spectacol/crize/'),
               _ev('muzeul_arta', 'Orizont concret', (now.date() - timedelta(days=5)).isoformat(),
                   end=(now.date() + timedelta(days=5)).isoformat())]
    path = tmp_path / 'events.json'
    path.write_text(json.dumps({'events': {e['id']: e for e in events}, 'updated': now.isoformat(),
                                'sources': {'reduta': {'ok': True}, 'sica': {'ok': True}}}, ensure_ascii=False),
                    encoding='utf-8')
    app.config['AGENDA_STORE'] = str(path)
    with app.test_request_context():
        yield app.test_client()


def _jsonld(html):
    return [json.loads(m) for m in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]


def test_hub_page_renders_with_event_jsonld(client):
    r = client.get('/agenda-brasov')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Ce faci în weekend în Brașov' in html
    assert 'https://teatrulsicaalexandrescu.ro/spectacol/crize/' in html and 'Bilete' in html
    assert '<link rel="canonical" href="https://kronpapir.ro/agenda-brasov">' in html
    assert 'index, follow' in html
    events = [d for d in _jsonld(html) if d.get('@type') == 'Event']
    assert len(events) == 7 and all('image' not in d for d in events)
    assert any(d.get('@type') == 'BreadcrumbList' for d in _jsonld(html))
    assert '/agenda-brasov/concerte' in html          # 5 concerte: categoria apare
    assert '/agenda-brasov/teatru' not in html         # un singur spectacol de teatru: nu
    assert 'Orizont concret' in html


def test_category_pages(client):
    r = client.get('/agenda-brasov/concerte')
    assert r.status_code == 200 and 'Concerte în Brașov' in r.get_data(as_text=True)
    assert 'Crize' not in r.get_data(as_text=True)
    small = client.get('/agenda-brasov/teatru')
    assert small.status_code == 200 and 'noindex, follow' in small.get_data(as_text=True)
    assert client.get('/agenda-brasov/opera-si-balet').status_code == 404   # nicio intrare
    assert client.get('/agenda-brasov/nu-exista').status_code == 404


def test_sitemap_entries_only_big_categories(client):
    locs = [e['loc'] for e in web.sitemap_entries()]
    assert locs == ['https://kronpapir.ro/agenda-brasov', 'https://kronpapir.ro/agenda-brasov/concerte']
