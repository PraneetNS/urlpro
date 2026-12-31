"""Delete an account and, if asked, everything its links have collected."""

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.models import (
    ClickEvent,
    DailyStat,
    GateCode,
    IdempotencyKey,
    Job,
    Link,
    LinkEdit,
    NetChange,
    Report,
    RiskCheck,
    Rule,
    Snapshot,
    User,
    Variant,
)

# Jobs come first: the worker also locks a job before its link, and a check that is still
# running loses its claim and cannot store anything.
_COLLECTED = (
    Job,
    Rule,
    Variant,
    NetChange,
    Report,
    Snapshot,
    RiskCheck,
    LinkEdit,
    GateCode,
    ClickEvent,
    DailyStat,
)


def _erase_links(db: Session, link_ids: list[int]) -> None:
    """Keep only the code, so nobody else can take over an address that was shared before."""
    children = list(db.execute(select(Link.id).where(Link.parent_id.in_(link_ids))).scalars())
    for model in _COLLECTED:
        db.execute(delete(model).where(model.link_id.in_([*link_ids, *children])))
    db.execute(delete(Link).where(Link.id.in_(children)))
    db.execute(
        update(Link)
        .where(Link.id.in_(link_ids))
        .values(
            status="deleted",
            target_url="",
            owner_token_hash="",
            next_check_at=None,
            snapshot_skip_reason=None,
            redirect_type=302,
            starts_at=None,
            expires_at=None,
            max_clicks=None,
            gate_type=None,
            gate_hash=None,
            has_routing=False,
            card_title=None,
            card_description=None,
        )
        .execution_options(synchronize_session=False)
    )


def delete_account(db: Session, user: User, *, delete_links: bool) -> list[str]:
    """Delete an account in one transaction. Returns the cache keys of links to purge.

    Sessions, API tokens, webhooks, link pages and domains go with the account, and so do
    links on its custom domains: the names they live on stop being served. Other links are
    erased or keep working without an owner. Blocked links always stay blocked.
    """
    db.execute(select(User.id).where(User.id == user.id).with_for_update())
    links = db.execute(select(Link).where(Link.owner_id == user.id)).scalars().all()
    on_domains = [link for link in links if link.domain_id is not None]
    erased = [
        link
        for link in links
        if link.domain_id is None
        and (link.status == "deleted" or (delete_links and link.status != "blocked"))
    ]
    keys = [link.key for link in (*on_domains, *erased)]
    if erased:
        _erase_links(db, [link.id for link in erased])
    db.execute(delete(IdempotencyKey).where(IdempotencyKey.scope == f"user:{user.id}"))
    db.execute(delete(User).where(User.id == user.id))
    db.commit()
    return keys
