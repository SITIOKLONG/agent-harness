import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./test_swarm.db")
os.environ.setdefault("RUNS_DIR", "./runs_test")
os.environ.setdefault("AUTO_APPROVE", "true")
os.environ.setdefault("BUILDER_BACKEND", "mock")
os.environ.setdefault("BUILDER_BACKENDS", "")
os.environ.setdefault("CHECKPOINTER", "memory")
os.environ.setdefault("STRATEGIST_BACKEND", "deepseek")
os.environ.setdefault("RED_TEAM_BACKENDS", "deepseek")
os.environ.setdefault("REPORT_ENABLED", "false")
os.environ.setdefault("RSI_AUTO_EVIDENCE", "false")
os.environ.setdefault("RSI_POLICY_EVOLUTION", "false")

Path("test_swarm.db").unlink(missing_ok=True)
