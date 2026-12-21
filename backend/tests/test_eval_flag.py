"""The eval hooks are the graders' contract: exist only behind the flag, with exact schemas."""

URLS = ["/api/eval/conversations", "/api/eval/conversations/abc/messages"]


def test_eval_routes_absent_when_flag_off(make_client):
    client = make_client(enable_eval_hooks=False)
    for url in URLS:
        assert client.post(url, json={}).status_code == 404
    assert not any(p.startswith("/api/eval") for p in client.get("/openapi.json").json()["paths"])


def test_eval_routes_exist_when_flag_on(make_client):
    client = make_client(enable_eval_hooks=True)
    r = client.post(URLS[0], json={"awb": "DLV1", "tms_api_key": "k"})
    assert r.status_code == 501
    r = client.post(URLS[1], json={"text": "hi"})
    assert r.status_code == 501
    assert client.get("/healthz").json()["eval_hooks_enabled"] is True


def test_eval_validates_request_body(make_client):
    client = make_client(enable_eval_hooks=True)
    assert client.post(URLS[0], json={"awb": "DLV1"}).status_code == 422


def _schema(spec: dict, ref: dict) -> dict:
    return spec["components"]["schemas"][ref["$ref"].split("/")[-1]]


def _shape(spec: dict, schema: dict) -> dict:
    """Reduce an OpenAPI schema to {field: type} (recursing into arrays of objects)."""
    out = {}
    for name, prop in schema["properties"].items():
        if prop.get("type") == "array":
            out[name] = [_shape(spec, _schema(spec, prop["items"]))]
        else:
            out[name] = prop["type"]
    return out


def test_eval_schemas_match_contract(make_client):
    spec = make_client(enable_eval_hooks=True).get("/openapi.json").json()

    start = spec["paths"]["/api/eval/conversations"]["post"]
    req = _schema(spec, start["requestBody"]["content"]["application/json"]["schema"])
    res = _schema(spec, start["responses"]["200"]["content"]["application/json"]["schema"])
    assert _shape(spec, req) == {"awb": "string", "tms_api_key": "string"}
    assert set(req["required"]) == {"awb", "tms_api_key"}
    assert _shape(spec, res) == {"conversation_id": "string", "messages": [{"text": "string"}]}

    msg = spec["paths"]["/api/eval/conversations/{conversation_id}/messages"]["post"]
    req = _schema(spec, msg["requestBody"]["content"]["application/json"]["schema"])
    res = _schema(spec, msg["responses"]["200"]["content"]["application/json"]["schema"])
    assert _shape(spec, req) == {"text": "string"}
    assert _shape(spec, res) == {"messages": [{"text": "string"}]}
