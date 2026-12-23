import copy
import logging
from datetime import datetime, timezone
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlparse, urlunparse

from sqlalchemy import DateTime, Index, Integer, String, Text, create_engine, select, text, func, case, Float
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from config import Config

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


class AppDocument(Base):
    __tablename__ = "app_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    collection_name: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    __table_args__ = (
        # Most lookups are "all docs in a collection matching a key" — the
        # dominant patterns are by user_id (carts, wishlists, prefs, interactions)
        # and by product_id. These functional indexes let those filters use an
        # index instead of a full-collection scan.
        Index(
            "ix_app_documents_collection_user_id",
            "collection_name",
            text("(payload ->> 'user_id')"),
        ),
        Index(
            "ix_app_documents_collection_product_id",
            "collection_name",
            text("(payload ->> 'product_id')"),
        ),
    )
    # NOTE: the partial UNIQUE index on (payload ->> 'email') for the users
    # collection is created separately, best-effort, in
    # ``PostgresDatabase._ensure_constraints`` so that pre-existing duplicate
    # emails cannot fail create_all and disable the whole Postgres backend.


class PostgresDatabase:
    """
    Transition-friendly Postgres adapter.

    It preserves the existing document-style database API so the app can move
    off local JSON storage first, then normalize into relational tables next.
    """

    def __init__(self, database_url: str):
        self.database_url = self._normalize_database_url(database_url)
        self.engine = None
        self.SessionLocal = None
        self.init_error = None

        candidate_urls = [self.database_url] if self.database_url else []
        fallback_url = self._normalize_database_url(Config.DIRECT_URL)
        if fallback_url and fallback_url not in candidate_urls:
            candidate_urls.append(fallback_url)

        for candidate_url in candidate_urls:
            try:
                self.engine = create_engine(
                    candidate_url,
                    future=True,
                    pool_pre_ping=True,
                )
                self.SessionLocal = sessionmaker(bind=self.engine, future=True, expire_on_commit=False)
                Base.metadata.create_all(self.engine)
                self.database_url = candidate_url
                self.init_error = None
                self._ensure_constraints()
                break
            except Exception as exc:
                self.init_error = exc
                self.engine = None
                self.SessionLocal = None

    def _ensure_constraints(self):
        """Create indexes/constraints explicitly (idempotent).

        ``create_all`` only builds indexes when it first creates the table, so
        on an already-existing ``app_documents`` table new indexes would never
        appear. We therefore issue ``CREATE INDEX IF NOT EXISTS`` here so both
        fresh and existing deployments converge to the same schema. The unique
        email index is best-effort: pre-existing duplicate emails should surface
        as a warning rather than disable the whole Postgres backend.
        """
        # Non-unique functional indexes covering the dominant lookup patterns.
        index_ddls = [
            "CREATE INDEX IF NOT EXISTS ix_app_documents_collection_user_id "
            "ON app_documents (collection_name, (payload ->> 'user_id'))",
            "CREATE INDEX IF NOT EXISTS ix_app_documents_collection_product_id "
            "ON app_documents (collection_name, (payload ->> 'product_id'))",
        ]
        for ddl in index_ddls:
            try:
                with self.engine.begin() as conn:
                    conn.execute(text(ddl))
            except Exception as exc:  # pragma: no cover - depends on live DB
                logger.warning("Could not create index: %s (%s)", ddl, exc)

        # Partial UNIQUE index enforcing one account per email.
        unique_ddl = text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_app_documents_user_email "
            "ON app_documents ((payload ->> 'email')) "
            "WHERE collection_name = 'users'"
        )
        try:
            with self.engine.begin() as conn:
                conn.execute(unique_ddl)
        except Exception as exc:  # pragma: no cover - depends on live data
            logger.warning(
                "Could not create unique email index (likely duplicate emails "
                "already present); email uniqueness not enforced at DB level: %s",
                exc,
            )

    @staticmethod
    def _normalize_database_url(database_url: str) -> str:
        if not database_url:
            return database_url

        parsed = urlparse(database_url)
        scheme = parsed.scheme
        if scheme == "postgresql":
            scheme = "postgresql+psycopg"
        elif scheme == "postgres":
            scheme = "postgresql+psycopg"

        query_pairs = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key != "pgbouncer"]
        username = unquote(parsed.username or "")
        password = unquote(parsed.password or "")
        hostname = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""

        # Supabase pooler commonly needs "postgres.<project-ref>" instead of just "postgres".
        if hostname.endswith(".pooler.supabase.com") and username == "postgres":
            project_ref = PostgresDatabase._project_ref_from_direct_url(Config.DIRECT_URL)
            if project_ref:
                username = f"{username}.{project_ref}"

        netloc = ""
        if username:
            netloc += quote(username, safe="")
            if password:
                netloc += f":{quote(password, safe='')}"
            netloc += "@"
        netloc += f"{hostname}{port}"

        return urlunparse((scheme, netloc, parsed.path, parsed.params, urlencode(query_pairs), parsed.fragment))

    @staticmethod
    def _project_ref_from_direct_url(direct_url: str) -> str:
        if not direct_url:
            return ""
        parsed = urlparse(direct_url)
        hostname = parsed.hostname or ""
        if hostname.startswith("db.") and hostname.endswith(".supabase.co"):
            return hostname[len("db.") : -len(".supabase.co")]
        return ""

    def _session(self) -> Session:
        if self.SessionLocal is None:
            if self.init_error is not None:
                raise RuntimeError(
                    f"Postgres database initialization failed. Check DATABASE_URL. {self.init_error}"
                ) from self.init_error
            raise RuntimeError("Postgres database is not configured. Set DATABASE_URL.")
        return self.SessionLocal()

    @staticmethod
    def _matches(document: dict, query: dict | None = None) -> bool:
        if not query:
            return True
        return all(document.get(key) == value for key, value in query.items())

    @staticmethod
    def _clone(document: dict) -> dict:
        return copy.deepcopy(document)

    @staticmethod
    def _split_query(query: dict | None):
        """
        Partition a query into ``(sql_filters, residual)``.

        String-valued equality filters can be pushed into SQL via the JSONB
        ``->>`` text accessor (which is what the functional indexes cover).
        Non-string values (ints, lists, bools) fall back to in-Python matching
        against the already-narrowed row set.
        """
        query = query or {}
        sql_filters = {k: v for k, v in query.items() if isinstance(v, str)}
        residual = {k: v for k, v in query.items() if not isinstance(v, str)}
        return sql_filters, residual

    @classmethod
    def _build_select(cls, collection_name, query: dict | None):
        """Build an indexed SELECT that pushes string equality into SQL.

        Returns ``(stmt, residual_query)``. This is a pure builder (no session),
        which also makes the pushdown behaviour unit-testable without a database.
        """
        sql_filters, residual = cls._split_query(query)
        stmt = select(AppDocument).where(AppDocument.collection_name == collection_name)
        for key, value in sql_filters.items():
            stmt = stmt.where(AppDocument.payload[key].astext == value)
        stmt = stmt.order_by(AppDocument.id.asc())
        return stmt, residual

    def catalog_page(self, offset, limit, search, category, price=0, rating=0):
        stmt, _ = self._build_select("products", {})
        payload = AppDocument.payload
        if search:
            stmt = stmt.where(payload["product_name"].astext.icontains(search, autoescape=True))
        if category:
            stmt = stmt.where(func.trim(func.split_part(payload["category"].astext, "|", 1)) == category)
        def number(key):
            raw = func.replace(func.ltrim(payload[key].astext, "$"), ",", "")
            return case((raw.op("~")("^[0-9]{1,12}([.][0-9]+)?$"), raw.cast(Float)), else_=0)
        if price:
            stmt = stmt.where(number("discounted_price") > 0, number("discounted_price") <= price)
        if rating:
            stmt = stmt.where(number("rating") >= rating)
        with self._session() as session:
            total = session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
            if not total and (search or category or price or rating):
                # A filter miss must never cause a switch to the bundled catalog.
                if session.scalar(select(AppDocument.id).where(AppDocument.collection_name == "products").limit(1)):
                    return [], 0
            if not total:
                return None
            return [row.payload for row in session.scalars(stmt.offset(offset).limit(limit))], total

    def get_collection(self, collection_name):
        return self.find(collection_name)

    def insert_many(self, collection_name, documents):
        with self._session() as session:
            session.add_all(
                [AppDocument(collection_name=collection_name, payload=self._clone(document)) for document in documents]
            )
            session.commit()
        return len(documents)

    def insert_one(self, collection_name, document):
        with self._session() as session:
            record = AppDocument(collection_name=collection_name, payload=self._clone(document))
            session.add(record)
            session.commit()
        return document

    def delete_many(self, collection_name, query=None):
        stmt, residual = self._build_select(collection_name, query)
        with self._session() as session:
            rows = session.execute(stmt).scalars().all()
            matches = [row for row in rows if self._matches(row.payload, residual)]
            for row in matches:
                session.delete(row)
            session.commit()
        return len(matches)

    def find(self, collection_name, query=None, limit=0):
        stmt, residual = self._build_select(collection_name, query)
        # Only push LIMIT into SQL when there is no residual (non-string) filter;
        # otherwise we could under-fetch before Python-side matching runs.
        if limit and not residual:
            stmt = stmt.limit(limit)
        with self._session() as session:
            rows = session.execute(stmt).scalars().all()
            results = [self._clone(row.payload) for row in rows if self._matches(row.payload, residual)]
        return results[:limit] if limit else results

    def find_one(self, collection_name, query=None):
        results = self.find(collection_name, query=query or {}, limit=1)
        return results[0] if results else None

    def update_one(self, collection_name, query, update):
        stmt, residual = self._build_select(collection_name, query)
        with self._session() as session:
            rows = session.execute(stmt).scalars().all()
            target = next((row for row in rows if self._matches(row.payload, residual)), None)
            if target is None:
                return False

            payload = self._clone(target.payload)
            if "$set" in update and isinstance(update["$set"], dict):
                payload.update(update["$set"])
            else:
                payload.update(update)

            target.payload = payload
            target.updated_at = datetime.now(timezone.utc)
            session.commit()
        return True


db = PostgresDatabase(Config.DATABASE_URL)
