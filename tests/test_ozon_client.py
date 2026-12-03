"""Task #245: ozon_client.call survives Ozon connection resets of about 2 minutes (offline)."""
import pytest
import requests

import ozon_client

DUMMY_ID = "client-id-123456"
DUMMY_KEY = "api-key-secret-abcdef"


class FakeResp:
    def __init__(self, status_code, data=None, text=""):
        self.status_code = status_code
        self._data = data if data is not None else {}
        self.text = text

    def json(self):
        return self._data


def reset_error():
    return requests.exceptions.ConnectionError(
        ("Connection aborted.", ConnectionResetError(
            10054, "An existing connection was forcibly closed by the remote host")))


@pytest.fixture
def fake(monkeypatch):
    """Scripted requests.post + recorded sleeps; no network, no real sleeping."""
    state = {"script": [], "posts": [], "sleeps": [], "default": None}

    def post(url, json=None, headers=None, timeout=None):
        state["posts"].append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        step = state["script"].pop(0) if state["script"] else state["default"]
        if callable(step):
            step = step()
        if isinstance(step, BaseException):
            raise step
        return step

    monkeypatch.setattr(ozon_client, "CLIENT_ID", DUMMY_ID)
    monkeypatch.setattr(ozon_client, "API_KEY", DUMMY_KEY)
    monkeypatch.setattr(ozon_client.requests, "post", post)
    monkeypatch.setattr(ozon_client, "_sleep", lambda s: state["sleeps"].append(s))
    return state


def test_retry_delays_constant():
    assert ozon_client.RETRY_DELAYS_S == (2, 5, 10, 20, 30, 60)


def test_six_resets_then_ok(fake):
    fake["script"] = [reset_error() for _ in range(6)] + [FakeResp(200, {"result": {"items": [1]}})]
    out = ozon_client.call("/v3/product/list", {"limit": 1000})
    assert out == {"result": {"items": [1]}}
    assert len(fake["posts"]) == 7
    assert fake["sleeps"] == [2, 5, 10, 20, 30, 60]
    p = fake["posts"][0]
    assert p["url"] == "https://api-seller.ozon.ru/v3/product/list"
    assert p["json"] == {"limit": 1000}
    assert p["timeout"] == 30
    assert p["headers"]["Client-Id"] == DUMMY_ID and p["headers"]["Api-Key"] == DUMMY_KEY


def test_always_failing_gives_up_after_7(fake):
    sleeps_at_post = []

    def failing():
        sleeps_at_post.append(len(fake["sleeps"]))
        return reset_error()
    fake["default"] = failing
    with pytest.raises(RuntimeError) as exc:
        ozon_client.call("/v3/product/list", {})
    msg = str(exc.value)
    assert msg.startswith("Failed after 7 attempts calling /v3/product/list: ")
    assert "Connection aborted" in msg
    assert len(fake["posts"]) == 7
    assert len(fake["sleeps"]) == 6
    assert sum(fake["sleeps"]) >= 120
    # the last post came after all 6 sleeps: no sleep after the final attempt
    assert sleeps_at_post[-1] == 6


def test_http_400_raises_at_once(fake):
    fake["default"] = FakeResp(400, text='{"code":3,"message":"bad request"}')
    with pytest.raises(RuntimeError) as exc:
        ozon_client.call("/v3/product/list", {})
    assert "Ozon API error 400" in str(exc.value)
    assert len(fake["posts"]) == 1
    assert fake["sleeps"] == []


@pytest.mark.parametrize("status", [401, 403, 404, 409])
def test_other_4xx_raise_at_once(fake, status):
    fake["default"] = FakeResp(status, text="nope")
    with pytest.raises(RuntimeError) as exc:
        ozon_client.call("/v1/product/import/prices", {})
    assert f"Ozon API error {status}" in str(exc.value)
    assert len(fake["posts"]) == 1
    assert fake["sleeps"] == []


def test_503_then_429_then_ok(fake):
    fake["script"] = [FakeResp(503, text="unavailable"), FakeResp(429, text="slow down"),
                      FakeResp(200, {"ok": True})]
    assert ozon_client.call("/v2/warehouse/list") == {"ok": True}
    assert len(fake["posts"]) == 3
    assert fake["sleeps"] == [2, 5]


def test_http_5xx_always_failing_message(fake):
    fake["default"] = FakeResp(502, text="bad gateway")
    with pytest.raises(RuntimeError) as exc:
        ozon_client.call("/v3/product/list", {})
    assert str(exc.value) == "Failed after 7 attempts calling /v3/product/list: HTTP 502: bad gateway"


def test_explicit_retries_2(fake):
    fake["default"] = reset_error
    with pytest.raises(RuntimeError) as exc:
        ozon_client.call("/v3/product/list", {}, retries=2)
    assert str(exc.value).startswith("Failed after 2 attempts calling /v3/product/list: ")
    assert len(fake["posts"]) == 2
    assert fake["sleeps"] == [2]


def test_explicit_retries_above_schedule_repeats_last_delay(fake):
    fake["default"] = reset_error
    with pytest.raises(RuntimeError):
        ozon_client.call("/v3/product/list", {}, retries=9)
    assert len(fake["posts"]) == 9
    assert fake["sleeps"] == [2, 5, 10, 20, 30, 60, 60, 60]


def test_missing_client_id_raises_before_post(fake, monkeypatch):
    monkeypatch.setattr(ozon_client, "CLIENT_ID", None)
    with pytest.raises(RuntimeError) as exc:
        ozon_client.call("/v3/product/list", {})
    assert "OZON_CLIENT_ID" in str(exc.value)
    assert fake["posts"] == []
    assert fake["sleeps"] == []


def test_retry_notice_on_stderr_without_credentials(fake, capsys):
    fake["script"] = [reset_error(), FakeResp(500, text="oops"), FakeResp(200, {"x": 1})]
    assert ozon_client.call("/v3/product/list", {}) == {"x": 1}
    out, err = capsys.readouterr()
    assert out == ""
    lines = [ln for ln in err.splitlines() if ln.strip()]
    assert len(lines) == 2
    assert "/v3/product/list attempt 1/7 failed" in lines[0] and "retrying in 2s" in lines[0]
    assert "Connection aborted" in lines[0]
    assert "attempt 2/7 failed" in lines[1] and "HTTP 500" in lines[1] and "retrying in 5s" in lines[1]
    for ln in lines:
        assert DUMMY_KEY not in ln and DUMMY_ID not in ln
        assert not ln.lstrip().startswith("Done.")
        assert "Traceback" not in ln


def test_no_notice_when_first_attempt_succeeds(fake, capsys):
    fake["default"] = FakeResp(200, {"x": 1})
    ozon_client.call("/v3/product/list", {})
    out, err = capsys.readouterr()
    assert out == "" and err == ""
    assert fake["sleeps"] == []
