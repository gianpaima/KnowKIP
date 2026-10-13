"""La mesa de revisión: seguridad de las páginas, accesibilidad básica y htmx.

Complementa a las pruebas de contenido (test_ingest_api, test_person_dossier_http,
test_artifact_preview): aquí se comprueba la forma en que se sirve la UI.

- CSP estricta en las páginas propias; la captura cruda conserva su `sandbox`.
- Un POST que el navegador declara de otro sitio no registra decisiones.
- Nada en línea (ni `<script>`, ni `<style>`, ni `style=`, ni manejadores `on*`):
  es lo que permite la CSP sin `'unsafe-inline'`.
- Todo control de formulario tiene nombre accesible.
- Los fragmentos htmx no traen el layout; sin htmx la página es completa.
- Un envío rechazado (422) devuelve lo que el revisor escribió.
"""

from __future__ import annotations

import pytest
from lxml import html as lxml_html
from sqlalchemy import select

from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.domain import enums as e
from kipu_knowledge.interfaces.review_ui.security import CONTENT_SECURITY_POLICY


def _pages(session) -> list[str]:
    """Una muestra de cada vista de la mesa, sobre los fixtures A–H."""
    tasks = session.execute(select(m.ReviewTask.id).limit(12)).scalars().all()
    persons = session.execute(select(m.Person.id).limit(8)).scalars().all()
    return [
        "/review",
        "/review?status=RESOLVED",
        "/review/dispatch",
        "/review/crawls",
        "/review/history",
        "/review/persons",
        "/review/persons?q=cuba",
        *(f"/review/tasks/{task_id}" for task_id in tasks),
        *(f"/review/persons/{person_id}" for person_id in persons),
    ]


def test_review_pages_carry_a_strict_csp(api_client, ingested_session):
    for url in _pages(ingested_session):
        response = api_client.get(url)
        assert response.status_code == 200, url
        assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY, url
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "same-origin"
    assert "'unsafe-inline'" not in CONTENT_SECURITY_POLICY
    assert "'unsafe-eval'" not in CONTENT_SECURITY_POLICY


def test_the_raw_capture_keeps_its_own_sandbox_csp(api_client, ingested_session):
    version = ingested_session.execute(select(m.ArtifactVersion)).scalars().first()
    response = api_client.get(f"/review/artifacts/{version.id}/raw")
    assert response.status_code == 200
    csp = response.headers["content-security-policy"]
    assert csp.startswith("sandbox"), "la captura de terceros nunca ejecuta en nuestro origin"
    # Debe poder enmarcarse en la página de tarea: no recibe frame-ancestors 'none'.
    assert "frame-ancestors" not in csp
    assert "x-frame-options" not in response.headers


def test_no_inline_script_style_or_handlers(api_client, ingested_session):
    for url in _pages(ingested_session):
        tree = lxml_html.fromstring(api_client.get(url).text)
        assert not tree.xpath("//style"), f"{url}: <style> en línea"
        assert not tree.xpath("//*[@style]"), f"{url}: atributo style= en línea"
        assert not tree.xpath("//script[not(@src)]"), f"{url}: <script> en línea"
        handlers = [
            (el.tag, attr)
            for el in tree.iter()
            if isinstance(el.tag, str)
            for attr in el.attrib
            if attr.lower().startswith("on")
        ]
        assert not handlers, f"{url}: manejadores en línea {handlers}"


def test_every_form_control_has_an_accessible_name(api_client, ingested_session):
    for url in _pages(ingested_session):
        tree = lxml_html.fromstring(api_client.get(url).text)
        labelled = set(tree.xpath("//label/@for"))
        for control in tree.xpath("//input | //select | //textarea"):
            if control.get("type") in ("hidden", "submit", "button"):
                continue
            named = (
                control.get("id") in labelled
                or control.get("aria-label")
                or control.get("aria-labelledby")
                or control.xpath("ancestor::label")
            )
            assert named, f"{url}: control sin nombre accesible: {lxml_html.tostring(control)!r}"


def test_navigation_marks_the_current_section(api_client):
    tree = lxml_html.fromstring(api_client.get("/review/persons").text)
    current = tree.xpath('//nav[@aria-label="Secciones"]//a[@aria-current="page"]')
    assert [a.get("href") for a in current] == ["/review/persons"]
    assert tree.xpath('//a[@class="skip-link"][@href="#contenido"]')
    assert tree.xpath('//main[@id="contenido"]')


def test_static_assets_are_served_and_fingerprinted(api_client):
    page = api_client.get("/review").text
    tree = lxml_html.fromstring(page)
    assets = tree.xpath("//link[@rel='stylesheet']/@href | //script/@src")
    assert any(a.startswith("/review/static/css/app.css?v=") for a in assets)
    assert any(a.startswith("/review/static/vendor/htmx.min.js?v=") for a in assets)
    for asset in assets:
        response = api_client.get(asset)
        assert response.status_code == 200, asset
        expected = "text/css" if ".css" in asset else "javascript"
        assert expected in response.headers["content-type"], asset


def test_cross_site_posts_are_refused(api_client, ingested_session):
    task = (
        ingested_session.execute(
            select(m.ReviewTask).where(m.ReviewTask.status == e.ReviewTaskStatus.PENDING)
        )
        .scalars()
        .first()
    )
    url = f"/review/tasks/{task.id}/decide"
    data = {"action": "DISMISS", "reviewer": "atacante"}

    by_fetch_metadata = api_client.post(url, data=data, headers={"Sec-Fetch-Site": "cross-site"})
    assert by_fetch_metadata.status_code == 403
    by_origin = api_client.post(url, data=data, headers={"Origin": "https://malicioso.example"})
    assert by_origin.status_code == 403
    dispatch = api_client.post(
        "/review/dispatch", data={"reviewer": "x"}, headers={"Sec-Fetch-Site": "same-site"}
    )
    assert dispatch.status_code == 403

    ingested_session.refresh(task)
    assert task.status == e.ReviewTaskStatus.PENDING, "ninguna decisión entre sitios se registró"


def test_same_origin_posts_still_work(api_client, ingested_session):
    task = (
        ingested_session.execute(
            select(m.ReviewTask).where(m.ReviewTask.status == e.ReviewTaskStatus.PENDING)
        )
        .scalars()
        .first()
    )
    response = api_client.post(
        f"/review/tasks/{task.id}/decide",
        data={"action": "DISMISS", "reviewer": "revisora"},
        headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/review?decided={task.id}"
    queue = api_client.get(response.headers["location"])
    assert "Decisión registrada" in queue.text


def test_a_rejected_decision_keeps_what_the_reviewer_wrote(api_client, ingested_session):
    task = (
        ingested_session.execute(
            select(m.ReviewTask).where(
                m.ReviewTask.status == e.ReviewTaskStatus.PENDING,
                m.ReviewTask.target_type == e.EntityKind.PERSON_MENTION,
            )
        )
        .scalars()
        .first()
    )
    response = api_client.post(
        f"/review/tasks/{task.id}/decide",
        data={
            "action": "RESOLVE_POSITION",  # no aplica a una mención: 422
            "reviewer": "Revisora <Pérez>",
            "notes": "Comparé con el CAP y con la resolución anterior",
        },
        follow_redirects=False,
    )
    assert response.status_code == 422
    tree = lxml_html.fromstring(response.text)
    assert tree.xpath('//input[@name="reviewer"]/@value') == ["Revisora <Pérez>"]
    assert tree.xpath('//textarea[@name="notes"]/text()') == [
        "Comparé con el CAP y con la resolución anterior"
    ]
    assert tree.xpath('//*[@role="alert"]'), "el motivo del rechazo se anuncia"
    # Escapado: lo escrito vuelve como texto, nunca como marcado.
    assert "Revisora &lt;Pérez&gt;" in response.text


@pytest.mark.parametrize("query", ["cuba", "zzzz-nadie"])
def test_person_search_returns_a_fragment_to_htmx(api_client, query):
    full = api_client.get(f"/review/persons?q={query}")
    fragment = api_client.get(f"/review/persons?q={query}", headers={"HX-Request": "true"})
    assert full.status_code == fragment.status_code == 200
    assert "<html" in full.text and 'id="person-results"' in full.text
    assert "<html" not in fragment.text
    assert fragment.text.lstrip().startswith('<section id="person-results"')
    assert fragment.headers["vary"] == "HX-Request"


def test_dispatch_returns_its_region_to_htmx_even_when_rejected(api_client):
    response = api_client.post(
        "/review/dispatch", data={"reviewer": ""}, headers={"HX-Request": "true"}
    )
    assert response.status_code == 422
    assert "<html" not in response.text
    assert 'id="dispatch-region"' in response.text
    assert "Indica quién revisa" in response.text


def test_task_list_paginates_and_filters(api_client, ingested_session):
    pending = (
        ingested_session.execute(
            select(m.ReviewTask).where(m.ReviewTask.status == e.ReviewTaskStatus.PENDING)
        )
        .scalars()
        .all()
    )
    some_type = pending[0].task_type
    page = api_client.get(f"/review?status=PENDING&task_type={some_type.value}").text
    tree = lxml_html.fromstring(page)
    rows = tree.xpath("//table//tbody/tr")
    assert len(rows) == sum(1 for t in pending if t.task_type == some_type)
    selected = tree.xpath('//select[@name="task_type"]/option[@selected]/@value')
    assert selected == [some_type.value]
    # Una página fuera de rango no rompe: muestra la última.
    assert api_client.get("/review?page=999").status_code == 200


def test_vendored_htmx_matches_its_recorded_hash():
    """La copia versionada de htmx es la anotada: nadie la editó a mano."""
    import hashlib
    import re
    from pathlib import Path

    from kipu_knowledge.interfaces.review_ui.rendering import STATIC_DIR

    vendor = Path(STATIC_DIR) / "vendor"
    readme = (vendor / "README.md").read_text(encoding="utf-8")
    recorded = re.search(r"`htmx\.min\.js`.*?`([0-9a-f]{64})`", readme)
    assert recorded, "el README de vendor debe anotar el sha256 de htmx"
    actual = hashlib.sha256((vendor / "htmx.min.js").read_bytes()).hexdigest()
    assert actual == recorded.group(1)
