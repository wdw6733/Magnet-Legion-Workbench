"""视频额度状态面板：归一、未配置、失败标记、密钥不回显。"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import create_app, normalize_video_accounts, quota_exhausted_text, video_quota_url


@pytest.fixture()
def client(tmp_path):
    with TestClient(create_app(str(tmp_path))) as c:
        yield c


@pytest.fixture()
def auth(client):
    client.post("/api/auth/setup", json={"password": "leader-pass"})
    r = client.post("/api/auth/login", json={"password": "leader-pass"})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_normalize_accounts():
    future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    rows = normalize_video_accounts({"accounts": [
        {"id": 1, "label": "acct-a", "health": "ok", "video_24h_count": 3,
         "video_cooldown_until": future, "video_cooldown_reason": "timeout",
         "quota": {"weekly_pct": 14, "reset_date": "Dec 27"}, "api_key": "sk-secret"},
        {"id": 2, "label": "acct-b", "video_24h_count": 0, "quota": {"weekly_pct": 100}},
    ]})
    assert rows[0]["cooling"] is True and rows[0]["weekly_pct"] == 14
    assert rows[0]["weekly_reset"] == "Dec 27" and rows[1]["cooling"] is False
    assert "sk-secret" not in str(rows)


def test_url_and_marker_text():
    assert video_quota_url("http://host:1234/v1") == "http://host:1234/admin/accounts"
    assert video_quota_url("http://host/admin/accounts") == "http://host/admin/accounts"
    assert quota_exhausted_text("近 7 天视频生成额度已达上限")
    assert not quota_exhausted_text("等待生成超时")


def test_unconfigured_and_settings_no_echo(client, auth):
    r = client.get("/api/video-quota", headers=auth).json()
    assert r["configured"] is False and r["accounts"] == [] and "上游不提供" in r["note"]
    r = client.put("/api/settings/video-quota", headers=auth, json={
        "quota_url": "http://127.0.0.1:9", "admin_key": "admin-secret-xyz"})
    assert r.status_code == 200 and "admin-secret-xyz" not in r.text
    assert r.json()["has_admin_key"] is True
    r = client.get("/api/video-quota", headers=auth).json()
    assert r["configured"] is True and r["error"] and "admin-secret-xyz" not in str(r)
