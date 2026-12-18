import os
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.orm import declarative_base, sessionmaker

Base = declarative_base()
engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
Session = sessionmaker(bind=engine, expire_on_commit=False)


def now():
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "user"
    id = Column(String, primary_key=True)
    name = Column(String, unique=True, nullable=False)
    api_key_hash = Column(String, unique=True, nullable=False)
    role = Column(String, nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    expires_at = Column(DateTime(timezone=True))


class Verifier(Base):
    __tablename__ = "verifier"
    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    version = Column(String, nullable=False)
    image = Column(String, nullable=False)
    platforms = Column(JSON, nullable=False)
    max_cpu = Column(Integer, nullable=False)
    max_memory_mb = Column(Integer, nullable=False)
    max_timeout_seconds = Column(Integer, nullable=False)
    enabled = Column(Boolean, default=True)
    tests = Column(JSON, default=list)
    flags_cache = Column(JSON)
    flags_checked_at = Column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("name", "version"),)


class Runner(Base):
    __tablename__ = "runner"
    id = Column(String, primary_key=True)
    url = Column(String, nullable=False)
    platform = Column(String, nullable=False)
    host_os = Column(String, nullable=False, default="linux")
    images = Column(JSON)
    cpu_total = Column(Integer, nullable=False)
    memory_total_mb = Column(Integer, nullable=False)
    drained = Column(Boolean, default=False)
    updating = Column(Boolean, default=False, nullable=False)
    last_seen = Column(DateTime(timezone=True), nullable=False)


class Job(Base):
    __tablename__ = "job"
    id = Column(String, primary_key=True)
    owner_id = Column(String, ForeignKey("user.id"), nullable=False)
    status = Column(String, nullable=False)
    priority = Column(Integer, default=0)
    source = Column(JSON, nullable=False)
    verification = Column(JSON, nullable=False)
    verifier_name = Column(String, nullable=False)
    verifier_version = Column(String, nullable=False)
    cpu_min = Column(Integer, nullable=False)
    cpu_max = Column(Integer, nullable=False)
    memory_min_mb = Column(Integer, nullable=False)
    memory_max_mb = Column(Integer, nullable=False)
    assigned_cpu = Column(Integer)
    assigned_memory_mb = Column(Integer)
    timeout_seconds = Column(Integer, nullable=False)
    runner_id = Column(String, ForeignKey("runner.id"))
    result = Column(JSON)
    created_at = Column(DateTime(timezone=True), default=now)
    started_at = Column(DateTime(timezone=True))
    finished_at = Column(DateTime(timezone=True))


class JobRun(Base):
    __tablename__ = "job_run"
    id = Column(String, primary_key=True)
    job_id = Column(String, ForeignKey("job.id"), nullable=False, index=True)
    config = Column(String)
    entrypoint = Column(String)
    case_name = Column(String)
    parameters = Column(JSON, nullable=False)
    status = Column(String, nullable=False, default="QUEUED")
    attempt = Column(Integer, nullable=False, default=0)
    memory_requested_mb = Column(Integer, nullable=False)
    assigned_cpu = Column(Integer)
    assigned_memory_mb = Column(Integer)
    runner_id = Column(String, ForeignKey("runner.id"))
    progress = Column(JSON)
    result = Column(JSON)
    attempts = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime(timezone=True), default=now)
    started_at = Column(DateTime(timezone=True))
    finished_at = Column(DateTime(timezone=True))


class VerifierPolicy(Base):
    __tablename__ = "verifier_policy"
    name = Column(String, primary_key=True)
    mode = Column(String, nullable=False)
    version = Column(String)
    active_version = Column(String, nullable=False)
    revision = Column(String, nullable=False)
    status = Column(String, nullable=False)
    message = Column(String, nullable=False)
    checked_at = Column(DateTime(timezone=True))
