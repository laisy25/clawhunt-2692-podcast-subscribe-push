"""HTTP 接口：发布/下架、批次与明细查询、事件排空、统一错误信封。"""

from __future__ import annotations

import uuid

from tests.factories import create_episode, create_show, create_subscription


def publish(api, episode_id) -> dict:
    response = api.post(f"/api/podcast/episodes/{episode_id}/publish", json={"actor": "editor-1"})
    assert response.status_code == 200, response.text
    return response.json()


def test_healthz(api) -> None:
    response = api.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_publish_endpoint_creates_batch_and_sends(api, session, client_stub) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="member-1", scope="all", quota=2)
    create_subscription(session, user="member-2", scope="all", quota=2)

    body = publish(api, episode.id)

    assert body["episode"]["status"] == "published"
    assert body["publish_seq"] == 1
    assert len(body["batches"]) == 1
    batch = body["batches"][0]
    assert batch["total"] == 2
    assert batch["sent"] == 2
    assert batch["status"] == "completed"
    assert len(client_stub.calls) == 2


def test_publish_twice_returns_409(api, session) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    publish(api, episode.id)
    response = api.post(f"/api/podcast/episodes/{episode.id}/publish", json={})
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "episode_already_published"


def test_unpublish_endpoint(api, session) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    publish(api, episode.id)
    response = api.post(
        f"/api/podcast/episodes/{episode.id}/unpublish",
        json={"actor": "editor-1", "reason": "内容返工"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "unpublished"


def test_unpublish_draft_returns_409(api, session) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    response = api.post(f"/api/podcast/episodes/{episode.id}/unpublish", json={})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "episode_not_published"


def test_unknown_episode_returns_404(api) -> None:
    response = api.post(f"/api/podcast/episodes/{uuid.uuid4()}/publish", json={})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "episode_not_found"


def test_malformed_uuid_returns_422(api) -> None:
    response = api.post("/api/podcast/episodes/not-a-uuid/publish", json={})
    assert response.status_code == 422


def test_batches_endpoint_lists_batches(api, session) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="member-1", scope="all", quota=2)
    publish(api, episode.id)

    response = api.get(f"/api/podcast/episodes/{episode.id}/push-batches")
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    assert items[0]["accounted"] == items[0]["total"] == 1


def test_logs_endpoint_shows_statuses(api, session) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="member-1", scope="all", quota=2)
    create_subscription(session, user="member-2", scope="all", quota=0)
    publish(api, episode.id)

    response = api.get(f"/api/podcast/episodes/{episode.id}/push-logs")
    assert response.status_code == 200
    statuses = {item["status"] for item in response.json()["items"]}
    assert statuses == {"sent", "skipped"}


def test_drain_endpoint_reports_no_pending_after_publish(api, session) -> None:
    show = create_show(session)
    episode = create_episode(session, show)
    create_subscription(session, user="member-1", scope="all", quota=2)
    publish(api, episode.id)

    response = api.post("/api/podcast/push/drain", params={"limit": 5})
    assert response.status_code == 200
    body = response.json()
    assert body["handled"] == 0
    assert body["pending_remaining"] == 0


def test_batches_endpoint_unknown_episode_404(api) -> None:
    response = api.get(f"/api/podcast/episodes/{uuid.uuid4()}/push-batches")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "episode_not_found"


def test_page_path_uses_slug_and_subscribe_source(api, session, client_stub) -> None:
    show = create_show(session)
    episode = create_episode(session, show, slug="ep-pilot")
    create_subscription(session, user="member-1", scope="all", quota=2)
    publish(api, episode.id)
    assert client_stub.calls[0].page_path == "pages/podcast/episode?slug=ep-pilot&from=subscribe"
