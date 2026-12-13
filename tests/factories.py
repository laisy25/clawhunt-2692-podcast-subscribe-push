"""测试数据工厂：全部虚构，UUID 由名称派生，便于断言时肉眼对齐。"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from app.models import PodcastEpisode, PodcastShow, PodcastSubscription

NS = uuid.UUID("0f0f0f0f-2692-4000-8000-000000000000")

ORG_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
OTHER_ORG_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")


def uid(name: str) -> uuid.UUID:
    return uuid.uuid5(NS, name)


def create_show(
    session: Session,
    *,
    slug: str = "show-industry",
    title: str = "产业会客厅",
    org_id: uuid.UUID = ORG_ID,
    site_id: uuid.UUID = SITE_ID,
    status: str = "active",
) -> PodcastShow:
    show = PodcastShow(
        id=uid(f"show:{org_id}:{slug}"),
        org_id=org_id,
        site_id=site_id,
        slug=slug,
        title=title,
        status=status,
        created_by="test",
    )
    session.add(show)
    session.commit()
    return show


def create_episode(
    session: Session,
    show: PodcastShow,
    *,
    slug: str = "ep-001",
    title: str = "第一期：会员空间的产业连接",
    guest_display_name: str = "张三",
    status: str = "draft",
    publish_seq: int = 0,
) -> PodcastEpisode:
    episode = PodcastEpisode(
        id=uid(f"episode:{show.org_id}:{slug}"),
        org_id=show.org_id,
        site_id=show.site_id,
        show_id=show.id,
        slug=slug,
        title=title,
        guest_display_name=guest_display_name,
        status=status,
        publish_seq=publish_seq,
        created_by="test",
    )
    session.add(episode)
    session.commit()
    return episode


def create_subscription(
    session: Session,
    *,
    user: str,
    scope: str = "all",
    show_id: uuid.UUID | None = None,
    quota: int = 3,
    status: str = "active",
    openid: str | None = None,
    org_id: uuid.UUID = ORG_ID,
    site_id: uuid.UUID = SITE_ID,
) -> PodcastSubscription:
    if scope == "show" and show_id is None:
        raise ValueError("scope=show 必须给 show_id")
    subscription = PodcastSubscription(
        id=uid(f"sub:{org_id}:{user}:{scope}:{show_id or 'none'}"),
        org_id=org_id,
        site_id=site_id,
        user_id=uid(f"user:{user}"),
        openid=openid or f"openid-{user}",
        scope=scope,
        show_id=show_id,
        status=status,
        remaining_quota=quota,
        created_by="test",
    )
    session.add(subscription)
    session.commit()
    return subscription


def quota_of(session: Session, subscription: PodcastSubscription) -> int:
    session.expire_all()
    return session.get(PodcastSubscription, subscription.id).remaining_quota
