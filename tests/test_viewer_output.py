# -*- coding: utf-8 -*-
"""Tests for viewer rendering: self-containment, escaping, and loud failure
when the template and pipeline.py drift apart."""
import json

import numpy as np
import pytest

import pipeline

TEMPLATE_BODY = """<!doctype html>
<html><head><title>__TITLE__ — Vue 3D</title></head>
<body>
<script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/0.128.0/three.min.js"></script>
<script>
var PAYLOAD = /*__PAYLOAD__*/null;
var META = /*__META__*/null;
var EPOCHS = /*__EPOCHS__*/null;
</script>
</body></html>
"""


@pytest.fixture
def fake_template(tmp_path, monkeypatch):
    tpl = tmp_path / "viewer_template.html"
    tpl.write_text(TEMPLATE_BODY, encoding="utf-8")
    three = tmp_path / "three.min.js"
    three.write_text("/* three.js stub */ var THREE = {};", encoding="utf-8")
    monkeypatch.setattr(pipeline, "TEMPLATE", tpl)
    monkeypatch.setattr(pipeline, "THREE_JS", three)
    return tpl


@pytest.fixture
def payload_and_meta():
    payload = {"lo": [0.0, 0.0, 0.0], "span": [1.0, 1.0, 1.0],
               "center": [0.0, 0.0],
               "tin": {"pos": "AAAA", "nverts": 1, "idx": "AAAA", "ntris": 1},
               "classes": {}}
    meta = {"title": "Lac-Beauport", "lat": 46.9, "lon": -71.3, "radius": 180.0,
            "dates": "2019-05-01", "projet": "Test", "licence": "CC BY 4.0",
            "densite": "8", "tuiles": "x", "epsg": 2949,
            "npts": {}, "ntris": 1, "bat_detect": False, "sol_epoque": None}
    return payload, meta


def test_viewer_is_self_contained(fake_template, payload_and_meta, tmp_path):
    payload, meta = payload_and_meta
    out = pipeline.write_viewer(payload, meta, tmp_path / "v.html", log=lambda _m: None)
    html = out.read_text(encoding="utf-8")
    assert "cdnjs.cloudflare.com" not in html
    assert "three.js stub" in html
    assert "/*__PAYLOAD__*/null" not in html
    assert "/*__META__*/null" not in html
    assert "__TITLE__" not in html
    assert "Lac-Beauport" in html


def test_missing_three_tag_raises_instead_of_shipping_a_cdn_viewer(
        fake_template, payload_and_meta, tmp_path):
    """The original failure mode: the tag changes, replace() silently no-ops,
    and every generated viewer quietly depends on the network."""
    fake_template.write_text(TEMPLATE_BODY.replace(
        '<script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/0.128.0/three.min.js"></script>',
        '<script src="./three.min.js"></script>'), encoding="utf-8")
    payload, meta = payload_and_meta
    with pytest.raises(RuntimeError, match="Three.js"):
        pipeline.write_viewer(payload, meta, tmp_path / "v.html", log=lambda _m: None)


def test_three_tag_is_matched_across_versions(fake_template, payload_and_meta, tmp_path):
    fake_template.write_text(TEMPLATE_BODY.replace("0.128.0", "0.160.0"), encoding="utf-8")
    payload, meta = payload_and_meta
    out = pipeline.write_viewer(payload, meta, tmp_path / "v.html", log=lambda _m: None)
    assert "cdnjs.cloudflare.com" not in out.read_text(encoding="utf-8")


@pytest.mark.parametrize("placeholder,marker", [
    ("/*__PAYLOAD__*/null", "PAYLOAD"),
    ("/*__META__*/null", "META"),
    ("__TITLE__", "TITLE"),
])
def test_missing_placeholder_raises(fake_template, payload_and_meta, tmp_path,
                                    placeholder, marker):
    fake_template.write_text(TEMPLATE_BODY.replace(placeholder, "null"), encoding="utf-8")
    payload, meta = payload_and_meta
    with pytest.raises(RuntimeError, match=marker):
        pipeline.write_viewer(payload, meta, tmp_path / "v.html", log=lambda _m: None)


def test_script_close_tag_in_metadata_cannot_break_out_of_the_script_block(
        fake_template, payload_and_meta, tmp_path):
    payload, meta = payload_and_meta
    meta["projet"] = "Essai </script><script>alert(1)</script>"
    out = pipeline.write_viewer(payload, meta, tmp_path / "v.html", log=lambda _m: None)
    html = out.read_text(encoding="utf-8")
    assert "</script><script>alert(1)" not in html
    assert "<\\/script>" in html


def test_title_is_html_escaped(fake_template, payload_and_meta, tmp_path):
    payload, meta = payload_and_meta
    meta["title"] = 'Projet <b>"X"</b>'
    out = pipeline.write_viewer(payload, meta, tmp_path / "v.html", log=lambda _m: None)
    html = out.read_text(encoding="utf-8")
    assert "<b>" not in html.split("</head>")[0]
    assert "&lt;b&gt;" in html


def test_payload_survives_the_round_trip(fake_template, payload_and_meta, tmp_path):
    payload, meta = payload_and_meta
    out = pipeline.write_viewer(payload, meta, tmp_path / "v.html", log=lambda _m: None)
    html = out.read_text(encoding="utf-8")
    line = next(l for l in html.splitlines() if l.startswith("var PAYLOAD ="))
    blob = line[len("var PAYLOAD ="):].strip().rstrip(";")
    assert json.loads(blob.replace("<\\/", "</")) == payload


def test_js_escape_neutralises_line_separators():
    # U+2028 / U+2029 are valid JSON but terminate a line inside <script>
    for cp in (0x2028, 0x2029):
        raw = "a" + chr(cp) + "b"
        assert pipeline._js_escape(raw) == r"a\u%04xb" % cp


def test_real_template_still_carries_every_placeholder():
    """Guards the template shipped in the repo against silent drift."""
    html = pipeline.TEMPLATE.read_text(encoding="utf-8")
    assert "/*__PAYLOAD__*/null" in html
    assert "/*__META__*/null" in html
    assert "/*__EPOCHS__*/null" in html
    assert "__TITLE__" in html
    assert pipeline._THREE_TAG_RE.search(html) is not None
    assert pipeline.THREE_JS.is_file()
