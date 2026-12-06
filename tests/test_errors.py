"""Every error, whatever raised it, has the shape {"error": {"code", "message", "details"}}."""

from fastapi.testclient import TestClient

from app.db import get_session
from app.domain.errors import HTTP_STATUS, ErrorCode
from app.main import app

client = TestClient(app)


def test_every_error_code_has_an_http_status():
    # A code missing from HTTP_STATUS would turn its clean 4xx into a 500.
    assert set(HTTP_STATUS) == set(ErrorCode)


def test_unexpected_error_uses_the_error_shape_without_leaking_details():
    def broken_session():
        raise RuntimeError("database password is hunter2")
        yield

    app.dependency_overrides[get_session] = broken_session
    try:
        response = TestClient(app, raise_server_exceptions=False).get("/products")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "INTERNAL_ERROR", "message": "Internal server error.", "details": {}}
    }


def test_unknown_route_uses_the_error_shape():
    response = client.get("/no-such-route")

    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "NOT_FOUND", "message": "Not Found", "details": {}}
    }


def test_wrong_method_uses_the_error_shape_and_keeps_allow_header():
    response = client.delete("/health")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
    assert response.headers["allow"] == "GET"


def test_validation_error_names_each_bad_field():
    # Validation runs before any database access, so no database is needed here.
    response = client.put("/carts/not-a-uuid/items/0", json={"quantity": "two"})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert {e["field"] for e in error["details"]["errors"]} == {
        "path.cart_id",
        "path.product_id",
        "body.quantity",
    }
