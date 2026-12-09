"""Aplicație Flask minimă pentru testarea paginilor de date fără web/app.py.

base.html e înlocuit cu un schelet care are aceleași blocuri; restul template-urilor sunt cele reale.
"""
from pathlib import Path

from flask import Flask
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
BASE = """<!doctype html><html><head>{% block meta_description %}{% endblock %}{% block robots %}{% endblock %}
{% block canonical %}{% endblock %}{% block og_tags %}{% endblock %}{% block json_ld %}{% endblock %}
{% block extra_css %}{% endblock %}<title>{% block title %}{% endblock %}</title></head>
<body>{% block content %}{% endblock %}{% block extra_js %}{% endblock %}</body></html>"""


def make_app(*registers, **config):
    app = Flask("kp_test")
    app.jinja_loader = ChoiceLoader([DictLoader({"base.html": BASE}), FileSystemLoader(str(TEMPLATES))])
    app.config.update(TESTING=True, KP_CATEGORIES={}, **config)
    for register in registers:
        register(app)
    return app
