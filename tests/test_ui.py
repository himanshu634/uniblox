"""The reviewer UI in frontend/ is served by the API itself, at /ui/."""

from fastapi.testclient import TestClient

from app.main import app


def test_ui_is_served_with_its_scripts():
    client = TestClient(app)

    page = client.get("/ui/")
    assert page.status_code == 200
    assert "Check the submission" in page.text
    for script in ("app.js", "api.js", "checks.js"):
        response = client.get(f"/ui/{script}")
        assert response.status_code == 200
        assert "javascript" in response.headers["content-type"]


def test_a_missing_ui_file_uses_the_error_shape():
    response = TestClient(app).get("/ui/missing.js")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
