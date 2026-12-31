"""An isolated API with an in-memory database, shared by the feature test suites."""

from collections.abc import Generator

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db import get_db
from app.main import create_app
from app.models import Base, Link

URL = "https://example.com/original"
PASSWORD = "correct horse battery"


class Env:
    def __init__(self, **settings) -> None:
        engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        self.sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        # What DNS would answer, by record name.
        self.txt: dict[str, list[str]] = {}
        self.app = create_app(
            txt_lookup=lambda name: self.txt.get(name, []),
            settings=Settings(
                base_url="https://rcpt.example",
                web_base_url="https://app.rcpt.example",
                cors_origins="https://app.rcpt.example",
                rate_limit_create_requests=1000,
                admin_token="admin-secret",
                **settings,
            ),
        )

        def _db() -> Generator[Session, None, None]:
            with self.sf() as db:
                yield db

        self.app.dependency_overrides[get_db] = _db
        self.client = self.browser()

    def browser(self, base_url: str = "https://rcpt.example") -> TestClient:
        return TestClient(self.app, base_url=base_url, follow_redirects=False)

    def create(self, client: TestClient | None = None, **controls) -> tuple[str, dict[str, str]]:
        body = (client or self.client).post("/api/links", json={"url": URL}).json()
        headers = {"X-Owner-Token": body["owner_token"]}
        if controls:
            resp = self.client.patch(f"/api/links/{body['code']}", json=controls, headers=headers)
            assert resp.status_code == 200, resp.text
        return body["code"], headers

    def signed_in(self, email: str) -> TestClient:
        client = self.browser()
        resp = client.post("/api/auth/register", json={"email": email, "password": PASSWORD})
        assert resp.status_code == 201, resp.text
        return client

    def link(self, code: str) -> Link:
        with self.sf() as db:
            return db.execute(select(Link).where(Link.code == code)).scalar_one()

    def rewrite(self, code: str, **values) -> None:
        with self.sf() as db:
            link = db.execute(select(Link).where(Link.code == code)).scalar_one()
            for key, value in values.items():
                setattr(link, key, value)
            db.commit()
