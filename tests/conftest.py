import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./test_swarm.db")
os.environ.setdefault("RUNS_DIR", "./runs_test")
os.environ.setdefault("AUTO_APPROVE", "true")
os.environ.setdefault("BUILDER_BACKEND", "mock")
os.environ.setdefault("CHECKPOINTER", "memory")

Path("test_swarm.db").unlink(missing_ok=True)
