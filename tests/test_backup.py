import zipfile

from app.config import settings
from app.services import backup
from tests.conftest import upload


def test_backup_restore_roundtrip(client, project, qdrant):
    upload(client, project["id"], "facts.md", b"The capital of Atlantis is Poseidonia.")
    created = client.post("/api/v1/backups").json()
    path = settings.backup_dir / created["name"]
    names = zipfile.ZipFile(path).namelist()
    assert {"manifest.json", "docrag.db", "vectors.bin"} <= set(names)
    assert any(n.startswith("uploads/") for n in names)

    client.patch(f"/api/v1/projects/{project['id']}", json={"name": "Changed"})
    qdrant.collections.clear()
    res = client.post(f"/api/v1/backups/{created['name']}/restore").json()
    assert res["vectors"] == "restored" and res["safety_copy"].startswith("docrag-prerestore-")
    from tests.conftest import _login

    _login(client)
    assert client.get(f"/api/v1/projects/{project['id']}").json()["name"] == "Test project"
    s = client.get(f"/api/v1/projects/{project['id']}/search", params={"q": "capital Atlantis"}).json()
    assert s["mode"] == "hybrid" and s["results"]


def test_backup_retention_and_validation(client, monkeypatch):
    client.patch("/api/v1/settings", json={"backup_keep": 2})
    for _ in range(3):
        backup.create_backup("backup")
    assert len([b for b in backup.list_backups() if b["kind"] == "backup"]) == 2
    assert client.get("/api/v1/backups/..%2Fdocrag.db").status_code == 404
    bad = client.post("/api/v1/backups/import", files={"file": ("x.zip", b"not a zip")})
    assert bad.status_code == 422
    good = backup.list_backups()[0]["name"]
    data = (settings.backup_dir / good).read_bytes()
    imp = client.post("/api/v1/backups/import", files={"file": ("mine.zip", data)})
    assert imp.status_code == 201 and imp.json()["name"].startswith("docrag-import-")


def test_backup_due(client):
    from app.services import settings_store

    settings_store.set_state("backup.last_auto", None)
    assert backup.backup_due()
    backup.run_scheduled_backup()
    assert not backup.backup_due()
