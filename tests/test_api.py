"""API : sessions, droits, conversation en flux, validation humaine, documents et journal."""

import base64
import io
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from maintidoc.api.main import create_app

from .conftest import MANUAL, PASSWORD, FakeModels


class Session:
    def __init__(self, client, username):
        self.client, self.thread = client, f"fil-{username}"
        reply = client.post("/api/login", json={"username": username, "password": PASSWORD})
        self.headers = {"Authorization": f"Bearer {reply.json()['token']}"}

    def __getattr__(self, method):
        return lambda path, **k: getattr(self.client, method)(path, headers=self.headers, **k)

    def ask(self, question, thread="", **extra):
        body = {"question": question, "thread_id": thread or self.thread, **extra}
        text = self.post("/api/chat", json=body).text
        return [json.loads(line[6:]) for line in text.split("\n") if line.startswith("data: ")]


@pytest.fixture
def client(settings, store, mcp, scripted):
    app = create_app(settings, mcp=mcp, llm=scripted(*["Le tapis protège contre un choc accidentel [1]."] * 5), models=FakeModels())
    with TestClient(app) as client:
        yield client


@pytest.fixture
def login(client):
    return lambda name: Session(client, name)


@pytest.fixture
def manual(login):
    with MANUAL.open("rb") as handle:
        reply = login("admin").post(
            "/api/documents", files={"file": ("tapis.pdf", handle, "application/pdf")},
            data={"title": "Tapis isolants haute tension", "classification": "interne"},
        )  # fmt: skip
    assert reply.status_code == 201, reply.text
    return reply.json()["doc_id"]


def test_connexion(client, login):
    assert client.post("/api/login", json={"username": "admin", "password": "non"}).status_code == 401
    assert client.post("/api/login", json={"username": "personne", "password": "non"}).status_code == 401
    assert client.get("/api/me").status_code == 401
    assert login("technicien").get("/api/me").json()["role"] == "technicien"
    for _ in range(10):
        last = client.post("/api/login", json={"username": "admin", "password": "non"}).status_code
    assert last == 429


def test_compte_desactive_immediatement(login):
    reader, admin = login("lecteur"), login("admin")
    assert reader.get("/api/me").status_code == 200
    assert admin.patch("/api/users/lecteur", json={"active": False}).status_code == 200
    assert reader.get("/api/me").status_code == 401
    assert admin.patch("/api/users/admin", json={"role": "lecteur"}).status_code == 409


@pytest.mark.parametrize(
    ("path", "minimum"),
    [("/api/audit", "superviseur"), ("/api/users", "admin"), ("/api/approvals", "technicien"), ("/api/equipment", "lecteur")],
)
def test_droits_par_role(login, path, minimum):
    order = ["lecteur", "technicien", "superviseur", "admin"]
    for role in order:
        expected = 200 if order.index(role) >= order.index(minimum) else 403
        assert login(role).get(path).status_code == expected


def test_conversation_en_flux(login, manual):
    events = login("technicien").ask("Insulating matting shall be replaced, high voltage protection")
    kinds = [e["type"] for e in events]
    assert "etape" in kinds and "preuves" in kinds and kinds[-1] == "reponse"
    final = events[-1]
    assert final["statut"] == "ok" and final["preuves"][0]["doc_id"] == manual
    assert final["verification"]["cited"] == [1]


def test_documents_invisibles_sans_droit(login, manual):
    reader, technician, admin = login("lecteur"), login("technicien"), login("admin")
    page = f"/api/documents/{manual}/pages/1"
    assert technician.get(page).headers["content-type"] == "image/jpeg"
    assert reader.get(page).status_code == 404 and reader.get("/api/documents").json() == []
    assert reader.ask("Insulating matting high voltage")[-1]["statut"] == "abstention"
    assert admin.patch(f"/api/documents/{manual}", json={"classification": "restreint"}).status_code == 200
    assert technician.get(page).status_code == 404
    assert technician.ask("Insulating matting high voltage protection")[-1]["statut"] == "abstention"
    assert "path" not in admin.get("/api/documents").json()[0]
    assert technician.get(f"/api/documents/{manual}/pages/99").status_code == 404
    assert admin.get(f"/api/figures/{manual}/..%2F..%2Fapp.db").status_code == 404
    assert admin.delete(f"/api/documents/{manual}").status_code == 204
    assert admin.get(page).status_code == 404


def test_depot_refuse(login):
    files = {"file": ("faux.pdf", b"pas un pdf", "application/pdf")}
    assert login("admin").post("/api/documents", files=files, data={"title": "Faux"}).status_code == 422
    assert login("superviseur").post("/api/documents", files=files, data={"title": "Faux"}).status_code == 403


def test_ticket_valide_une_seule_fois(login):
    technician = login("technicien")
    final = technician.ask("Crée un ticket pour N611SK : fuite hydraulique au train avant")[-1]
    assert final["statut"] == "validation_requise"
    path = f"/api/approvals/{final['validation']['id']}"
    result = technician.post(path, json={"decision": "valider", "title": "Fuite au train avant"}).json()
    assert result["statut"] == "ticket_cree" and result["ticket"]["title"] == "Fuite au train avant"
    assert technician.post(path, json={"decision": "valider"}).status_code == 409
    ticket = technician.get(f"/api/tickets/{result['ticket']['id']}").json()
    assert ticket["approved_by"] == "technicien"
    assert technician.get("/api/approvals").json() == []


def test_ticket_critique_reserve_au_superviseur(login):
    technician, supervisor = login("technicien"), login("superviseur")
    final = technician.ask("Crée un ticket critique pour N611SK : fumée en cabine")[-1]
    path = f"/api/approvals/{final['validation']['id']}"
    assert technician.post(path, json={"decision": "valider"}).status_code == 403
    # Baisser soi-même la priorité ne contourne pas la règle.
    assert technician.post(path, json={"decision": "valider", "priority": "basse"}).status_code == 403
    result = supervisor.post(path, json={"decision": "valider"}).json()
    assert result["ticket"]["approved_by"] == "superviseur" and result["ticket"]["created_by"] == "technicien"


def test_validation_apres_une_autre_question(login):
    """La conversation continue avant la décision : c'est bien le bon brouillon qui est repris."""
    technician = login("technicien")
    first = technician.ask("Crée un ticket pour N611SK : fuite hydraulique")[-1]["validation"]
    assert "rapports" in technician.ask("Historique de N323CM")[-1]["texte"]
    second = technician.ask("Crée un ticket pour N323CM : porte bloquée")[-1]["validation"]
    done = technician.post(f"/api/approvals/{first['id']}", json={"decision": "valider"}).json()
    assert done["statut"] == "ticket_cree" and done["ticket"]["equipment_id"] == "N611SK"
    done = technician.post(f"/api/approvals/{second['id']}", json={"decision": "valider"}).json()
    assert done["statut"] == "ticket_cree" and done["ticket"]["equipment_id"] == "N323CM"


def test_demande_d_autrui(login, store):
    store.add_user("bob", PASSWORD, "technicien", "Bob")
    final = login("technicien").ask("Crée un ticket pour N611SK : fuite")[-1]
    bob = login("bob")
    assert bob.post(f"/api/approvals/{final['validation']['id']}", json={"decision": "rejeter"}).status_code == 403
    assert bob.ask("Bonjour", thread="fil-technicien")[-1]["type"] == "erreur"  # la conversation d'une autre personne


def test_photo(login, manual, monkeypatch):
    monkeypatch.setattr("maintidoc.agent.graph.ocr_image", lambda image: "INSULATING MATTING HIGH VOLTAGE")
    buffer = io.BytesIO()
    Image.new("RGB", (80, 60), "white").save(buffer, "PNG")
    image = base64.b64encode(buffer.getvalue()).decode()
    assert login("technicien").ask("Que montre la photo ?", image_b64=image)[-1]["statut"] == "ok"
    bad = login("technicien").ask("Que montre la photo ?", image_b64=base64.b64encode(b"non").decode())
    assert bad[-1]["type"] == "erreur"


def test_journal_minimal_et_infalsifiable(login, settings):
    login("technicien").ask("Historique de N611SK, question confidentielle")
    supervisor = login("superviseur")
    audit = supervisor.get("/api/audit").json()
    assert audit["intact"] and "confidentielle" not in json.dumps(audit)
    db = sqlite3.connect(settings.app_db)
    db.execute("UPDATE audit SET outcome = 'autre' WHERE id = 1")
    db.commit()
    assert supervisor.get("/api/audit").json()["intact"] is False


def test_limite_de_debit(login, settings):
    settings.rate_limit_per_minute = 2
    technician = login("technicien")
    codes = [technician.post("/api/chat", json={"question": "Bonjour"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_exploitation(client):
    home = client.get("/")
    assert "MaintiDoc" in home.text and "script-src 'self'" in home.headers["content-security-policy"]
    assert client.get("/health").json()["status"] == "ok"
    assert "maintidoc_tours_total" in client.get("/metrics").text
